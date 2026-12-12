import React, { act, useEffect, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider, useQuery } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { createHash, webcrypto } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import { useBioXpImmediateRun } from '../../src/lib/bioxpImmediateRun';
import { deckRecordBody, tipSize } from '../../src/lib/bioxpDeckRecord';
import {
    confirmBioXpTipRemoval,
    reinitializeBioXpPipettes,
    useBioXpOperatorControlCatalog,
    useBioXpOperatorUpdates,
    useBioXpWorkflowJobObservation,
    useBioXpWorkflowJobs,
    type BioXpOperatorUpdates,
} from '../../src/lib/bioxpClient';
import {
    cacheHolderTargets,
    projectDeckPoint,
    readCachedHolderTargets,
} from '../../src/lib/bioxpWorkflowDeck';
import { BioXpWorkflowDeck } from '../../src/components/BioXpWorkflowDeck';
import {
    BioXpMethodApplicationFields,
    BioXpMethodPreview,
    BioXpMethodProgress,
} from '../../src/components/BioXpMethodPreview';
import { BioXpThermalControls } from '../../src/components/BioXpThermalControls';
import { BioXpServiceRestart } from '../../src/components/BioXpServiceRestart';
import { BioXpWorkflowJobMonitor } from '../../src/components/BioXpWorkflowJobMonitor';
import { BioXpRecoveryDecision } from '../../src/components/BioXpRecoveryDecision';
import { BioXpPipetteCalibration } from '../../src/components/BioXpPipetteCalibration';
import { BioXpPipetteControlPanel, formatReportAge } from '../../src/components/BioXpPipetteControlPanel';
import { BioXpMethodStartingDeck } from '../../src/components/BioXpMethodStartingDeck';
import { BioXpPlatesPanel } from '../../src/components/BioXpPlatesPanel';
import { BioXpWellPipettingPanel } from '../../src/components/BioXpWellPipettingPanel';
import { BioXpOperatorControlTabs } from '../../src/components/BioXpOperatorControlTabs';
import { BioXpWorkflowMaterials } from '../../src/components/BioXpWorkflowMaterials';
import { BioXpSampleSheetImport } from '../../src/components/BioXpSampleSheetImport';
import { Layout } from '../../src/components/Layout';
import { BioXpMethodsWorkspace } from '../../src/components/BioXpMethodsWorkspace';
import { BioXpWorkflowMutationProvider } from '../../src/components/BioXpWorkflowMutationOwner';
import { BioXpCockpit } from '../../src/components/BioXpCockpit';
import { BioXpBetaTipsStep, BioXpBetaTipRackPanel } from '../../src/components/BioXpBetaTipsStep';
import { BioXpBetaRunsSplit } from '../../src/components/BioXpBetaRunsSplit';
import { BIOXP_UI_LAYOUT_KEY } from '../../src/lib/bioxpUiLayout';
import { ThemeProvider } from '../../src/components/ThemeProvider';
import type { WorkflowDeckPlan } from '../../src/lib/bioxpWorkflowPlan';
import type { MethodCompile } from '../../src/lib/bioxpMethods';
import holderCatalog from '../fixtures/bioxp_bulk_holder_destinations.json';
import { catalogWireFixture } from '../fixtures/bioxpCatalogWire';

const originalAdapter = api.defaults.adapter;
let host: HTMLDivElement;
let root: Root;
let client: QueryClient;

const tick = async (ms = 25) => {
    await act(async () => { await new Promise(resolve => setTimeout(resolve, ms)); });
};

const setFieldValue = async (el: HTMLInputElement | HTMLSelectElement, value: string) => {
    await act(async () => {
        const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(el, value);
        el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
    });
};

beforeEach(() => {
    vi.stubGlobal('crypto', webcrypto);
    localStorage.clear();
    Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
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
});

describe('1. useBioXpImmediateRun polling and submission ordering', () => {
    it('does not GET before POST settles, polls compact observations until terminal, then fetches full detail', async () => {
        vi.useFakeTimers();
        const calls: Array<{ method: string; url: string; observation?: boolean }> = [];
        let releaseSubmit!: () => void;
        let pollStep = 0;
        let submittedId = '';
        let submittedKey = '';

        api.defaults.adapter = async config => {
            calls.push({ method: config.method!, url: config.url!, observation: config.params?.observation });
            const ok = (data: unknown, status = 200) => ({ data, status, statusText: 'OK', headers: {}, config });
            if (config.url === '/api/bioxp/protocols/submit') {
                const body = JSON.parse(config.data);
                submittedKey = body.idempotency_key;
                submittedId = `protocol-live-${createHash('sha256').update(submittedKey).digest('hex')}`;
                await new Promise<void>(resolve => { releaseSubmit = resolve; });
                return ok({
                    job_id: submittedId,
                    status: 'dispatched',
                    protocol: { document: body.document },
                    command: { command_id: submittedId, idempotency_key: submittedKey, status: 'dispatched', terminal: false },
                    execution: { dry_run: false, runtime_state: { workflow: { command_id: submittedId, phase: 'executing', child_command_ids: [] }, action_results: [] } },
                }, 202);
            }
            if (config.url === `/api/bioxp/protocols/jobs/${submittedId}` && config.params?.observation === true) {
                pollStep += 1;
                if (pollStep === 1) {
                    // Compact observation omits idempotency_key and action_results.
                    return ok({
                        schema_version: 'bioxp.protocol_job_observation.v1',
                        job_id: submittedId,
                        status: 'dispatched',
                        command: { command_id: submittedId, status: 'dispatched', terminal: false },
                        execution: { dry_run: false, runtime_state: { workflow: { command_id: submittedId, phase: 'executing', child_command_ids: [] } } },
                        operator: { pending_review: null },
                    });
                }
                return ok({
                    schema_version: 'bioxp.protocol_job_observation.v1',
                    job_id: submittedId,
                    status: 'completed',
                    command: { command_id: submittedId, status: 'completed', terminal: true },
                    execution: { dry_run: false, runtime_state: { workflow: { command_id: submittedId, phase: 'terminal', child_command_ids: [] } } },
                    operator: { pending_review: null },
                });
            }
            if (config.url === `/api/bioxp/protocols/jobs/${submittedId}`) {
                return ok({
                    job_id: submittedId,
                    status: 'completed',
                    command: { command_id: submittedId, idempotency_key: submittedKey, status: 'completed', terminal: true },
                    execution: {
                        dry_run: false,
                        runtime_state: {
                            workflow: { command_id: submittedId, phase: 'terminal', child_command_ids: [] },
                            action_results: [{ kind: 'thermal_off', ok: true }],
                        },
                    },
                });
            }
            throw new Error(`Unexpected ${config.method} ${config.url}`);
        };

        let latest!: ReturnType<typeof useBioXpImmediateRun>;
        function Harness() {
            const cur = useBioXpImmediateRun(7, true, true);
            useEffect(() => { latest = cur; });
            return <button type="button" onClick={() => void cur.run(() => ({ protocol_id: 'immediate', stages: [] }))}>Go</button>;
        }
        await act(async () => root.render(<QueryClientProvider client={client}><Harness /></QueryClientProvider>));
        await act(async () => { (host.querySelector('button') as HTMLButtonElement).click(); });
        await act(async () => { await vi.advanceTimersByTimeAsync(100); });

        // No premature GET while submit POST is still in flight.
        expect(calls.filter(c => c.method === 'get')).toHaveLength(0);
        expect(calls.filter(c => c.method === 'post')).toHaveLength(1);

        // Settle submit POST -> observation starts polling.
        await act(async () => { releaseSubmit(); await vi.advanceTimersByTimeAsync(50); });
        expect(calls.filter(c => c.method === 'get' && c.observation === true)).toHaveLength(1);
        expect(latest.mismatch).toBe(false);
        expect(latest.job?.command?.status).toBe('dispatched');

        // Advance 2s -> second observation sees terminal -> detail GET fetches full action_results.
        await act(async () => { await vi.advanceTimersByTimeAsync(2100); });
        expect(latest.mismatch).toBe(false);
        expect(latest.job?.command?.status).toBe('completed');
        expect(latest.job?.execution?.runtime_state.action_results).toEqual([{ kind: 'thermal_off', ok: true }]);

        // Polling stops once terminal.
        const countAfterSettled = calls.length;
        await act(async () => { await vi.advanceTimersByTimeAsync(10_000); });
        expect(calls).toHaveLength(countAfterSettled);
    });
});

describe('2. T201 unknown tip speed hazard', () => {
    it('treats T201 as unknown (null) and allows saving T201 -> 200 uL in deckRecordBody', () => {
        expect(tipSize({ tray: 1, tip_type: 'T10' } as never)).toBe(10);
        expect(tipSize({ tray: 1, tip_type: 'T50' } as never)).toBe(50);
        expect(tipSize({ tray: 1, tip_type: 'T200' } as never)).toBe(200);
        expect(tipSize({ tray: 1, tip_type: 'T201' } as never)).toBeNull();
        expect(tipSize(undefined)).toBeNull();

        const trays = {
            schema_version: 'bioxp.operator_tip_trays.v1',
            trays: [
                { tray: 1, tray_id: 0, tip_type: 'T201', occupancy: Array(96).fill(true) },
                { tray: 2, tray_id: 1, tip_type: 'T200', occupancy: Array(96).fill(true) },
            ],
        } as never;
        const body = deckRecordBody(5, { covers: {}, tips: {}, tipTypes: { 1: 200, 2: 200 }, note: '' }, undefined, trays);
        expect(body).toEqual({
            expected_connection_generation: 5,
            tip_trays: [{ tray: 1, tip_type: 200 }],
        });
    });
});

describe('3. bioxpClient cache, idempotency, updates invalidation, and catalog recovery', () => {
    it('separates observation cache keys by facade so methods and protocols routes never collide', async () => {
        const urls: string[] = [];
        api.defaults.adapter = async config => {
            urls.push(config.url!);
            return {
                data: {
                    job_id: 'job-shared',
                    status: config.url!.includes('/methods/') ? 'completed' : 'dispatched',
                    command: { command_id: 'job-shared', status: 'completed', terminal: true },
                    execution: { dry_run: false, runtime_state: { workflow: { command_id: 'job-shared', phase: 'terminal' } } },
                },
                status: 200, statusText: 'OK', headers: {}, config,
            };
        };
        function DualObserver() {
            const proto = useBioXpWorkflowJobObservation('job-shared', 3, true, false);
            const method = useBioXpWorkflowJobObservation('job-shared', 3, true, true);
            return <div>{proto.data?.status}|{method.data?.status}</div>;
        }
        await act(async () => root.render(<QueryClientProvider client={client}><DualObserver /></QueryClientProvider>));
        await tick();
        expect(urls).toEqual(expect.arrayContaining([
            '/api/bioxp/protocols/jobs/job-shared',
            '/api/bioxp/methods/runs/job-shared',
        ]));
        expect(host.textContent).toBe('dispatched|completed');
    });

    it('sends Idempotency-Key headers on confirmBioXpTipRemoval and reinitializeBioXpPipettes', async () => {
        const captured: Array<{ url: string; key: unknown }> = [];
        api.defaults.adapter = async config => {
            captured.push({ url: config.url!, key: config.headers?.['Idempotency-Key'] });
            return { data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config };
        };
        await confirmBioXpTipRemoval({ expected_connection_generation: 4, channels: [0, 1] });
        await reinitializeBioXpPipettes({ expected_connection_generation: 4 });
        expect(captured).toHaveLength(2);
        expect(captured[0].url).toBe('/api/bioxp/confirm-tip-removal');
        expect(typeof captured[0].key).toBe('string');
        expect(String(captured[0].key).length).toBeGreaterThan(8);
        expect(captured[1].url).toBe('/api/bioxp/pipette/reinitialize');
        expect(typeof captured[1].key).toBe('string');
        expect(captured[1].key).not.toBe(captured[0].key);
    });

    it('invalidates protocols/jobs and methods/active-runs when updates report changed_command_ids', async () => {
        vi.useFakeTimers();
        let sendUpdate!: (wire: BioXpOperatorUpdates) => void;
        let jobsReads = 0;
        let activeRunsReads = 0;
        let betaActiveRunsReads = 0;
        const baseWire: BioXpOperatorUpdates = {
            schema_version: 'bioxp.operator_updates.v1',
            source_instance_id: 'inst-1',
            ownership_generation: 2,
            next_after_sequence: 1,
            pose_sequence: 0,
            changed_command_ids: [],
            active_command_ids: [],
            has_more: false,
            reset: false,
            pose: null,
        };
        api.defaults.adapter = async config => {
            const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
            if (config.url === '/api/bioxp/operator-controls/updates') {
                if (config.params?.after_sequence === undefined) return ok(baseWire);
                return new Promise((resolve, reject) => {
                    sendUpdate = next => resolve(ok(next));
                    config.signal?.addEventListener?.('abort', () => reject(new Error('aborted')));
                });
            }
            if (config.url === '/api/bioxp/protocols/jobs') { jobsReads += 1; return ok({ rows: [] }); }
            if (config.url === '/api/bioxp/methods/runs') { if (config.params?.limit === 5) betaActiveRunsReads += 1; else activeRunsReads += 1; return ok({ rows: [] }); }
            throw new Error(`Unexpected ${config.url}`);
        };
        function Observer() {
            useBioXpOperatorUpdates(7, true);
            useBioXpWorkflowJobs(7, true);
            useQuery({
                queryKey: ['bioxp', 'methods', 'active-runs', 7],
                queryFn: async () => (await api.get('/api/bioxp/methods/runs')).data,
            });
            useQuery({
                queryKey: ['bioxp', 'beta-active-runs', 7],
                queryFn: async () => (await api.get('/api/bioxp/methods/runs', { params: { limit: 5 } })).data,
            });
            return null;
        }
        await act(async () => root.render(<QueryClientProvider client={client}><Observer /></QueryClientProvider>));
        await act(async () => { await vi.advanceTimersByTimeAsync(20); });
        expect(jobsReads).toBe(1);
        expect(activeRunsReads).toBe(1);
        expect(betaActiveRunsReads).toBe(1);

        await act(async () => {
            sendUpdate({ ...baseWire, next_after_sequence: 2, changed_command_ids: ['cmd-99'] });
            await vi.advanceTimersByTimeAsync(20);
        });
        expect(jobsReads).toBe(2);
        expect(activeRunsReads).toBe(2);
        expect(betaActiveRunsReads).toBe(2);
    });

    it('keeps cached catalog across enabled toggles and resets corrupted baseline on baseline-missing error', async () => {
        vi.useFakeTimers();
        const basesSeen: string[] = [];
        let injectMismatch = false;
        const sample = {
            actions: [],
            ownership_generation: 3,
            machine_serial: '206',
            dashboard: { pipettes: { channels: [] } },
            canonical: { actions: [], ownership_generation: 3, dashboard: { generated_at: 1, active_commands: [], latest_receipts: [] } },
        };
        api.defaults.adapter = async config => {
            if (config.url === '/api/bioxp/operator-controls/catalog' && config.params?.view === 'assessment') {
                basesSeen.push(String(config.params.assessment_base ?? ''));
                if (injectMismatch) {
                    injectMismatch = false;
                    return {
                        data: {
                            catalog_view: 'assessment',
                            assessment_revision: 'rev-wrong',
                            assessment_source_revision: 'rev-stale-mismatch',
                            assessment_changes: [],
                            canonical: {
                                catalog_view: 'assessment',
                                assessment_revision: 'rev-wrong',
                                assessment_source_revision: 'rev-stale-mismatch',
                                assessment_changes: [],
                            },
                        },
                        status: 200, statusText: 'OK', headers: {}, config,
                    };
                }
                return { data: catalogWireFixture(sample, 'assessment'), status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/bioxp/operator-controls/catalog' && config.params?.view === 'metadata') {
                return { data: catalogWireFixture(sample, 'metadata'), status: 200, statusText: 'OK', headers: {}, config };
            }
            throw new Error(`Unexpected ${config.url}`);
        };

        let enabledProp = true;
        let obs!: ReturnType<typeof useBioXpOperatorControlCatalog>;
        function Viewer({ enabled }: { enabled: boolean }) {
            const cur = useBioXpOperatorControlCatalog(9, enabled);
            useEffect(() => { obs = cur; });
            return <div>{cur.data?.machine_serial ?? 'none'}</div>;
        }
        const render = async () => {
            await act(async () => root.render(<QueryClientProvider client={client}><Viewer enabled={enabledProp} /></QueryClientProvider>));
            await act(async () => { await vi.advanceTimersByTimeAsync(20); });
        };

        await render();
        expect(host.textContent).toBe('206');

        // Tab blur (enabled=false) must NOT wipe cached catalog state.
        enabledProp = false;
        await render();
        expect(host.textContent).toBe('206');

        // Re-enable with a baseline-missing mismatch -> resets baselineKey -> next poll sends '' and recovers automatically.
        enabledProp = true;
        injectMismatch = true;
        await render();
        expect(basesSeen).toEqual(['', 'fixture-v1']);
        expect(obs.error?.message).toBe('Robot catalog update baseline missing');
        await act(async () => { await vi.advanceTimersByTimeAsync(5100); });
        expect(basesSeen).toEqual(['', 'fixture-v1', '']);
        expect(obs.error).toBeNull();
        expect(host.textContent).toBe('206');
    });
});

describe('4. Unified deck canvas, cached Bulk Reagent Holder coordinates, execution fields, and running progress', () => {
    it('caches valid holder targets and renders calibrated M1/M2/P1/P2 markers in Preview and Run deck without old headers', async () => {
        const realTargets = holderCatalog.destination_options.filter(o => o.xy != null);
        cacheHolderTargets([
            ...realTargets,
            { target: 'bad', label: 'Bad', xy: { x: Number.NaN, y: 1 } } as never,
            { target: '', label: 'Empty', xy: { x: 1, y: 2 } },
        ]);
        const cached = readCachedHolderTargets();
        expect(cached).toHaveLength(realTargets.length);

        const compileResult: MethodCompile = {
            document: { stages: [{ actions: [{ action_id: 'a1', kind: 'pipette_position', params: { location_id: 2, well: 'A1' } }] }] },
            issues: [],
            provenance: [{ occurrence_id: 'occ-1', step_id: 's1', loop_path: [], native_action_ids: ['a1'] }],
            simulation: {},
        } as unknown as MethodCompile;

        await act(async () => root.render(<BioXpMethodPreview result={compileResult} />));
        expect(host.textContent).not.toContain('Native action location');
        expect(host.textContent).not.toContain('2D deck');
        expect(host.querySelectorAll('[data-holder-target]')).toHaveLength(18);
        const p2w2 = realTargets.find(o => o.target === 'LOC_TROUGH_PCR_ROW_2_WELL_2')!;
        const [ex, ey] = projectDeckPoint(p2w2.xy!.x, p2w2.xy!.y);
        const ring = host.querySelector('[data-holder-target="LOC_TROUGH_PCR_ROW_2_WELL_2"] .bwd-holder-well')!;
        expect(Number(ring.getAttribute('cx'))).toBeCloseTo(ex);
        expect(Number(ring.getAttribute('cy'))).toBeCloseTo(ey);

        // Also test direct BioXpWorkflowDeck caching and Run deck canvas presentation.
        localStorage.clear();
        await act(async () => root.render(<BioXpWorkflowDeck selection={{ station: '', wells: [] }} onChange={() => {}} holderTargets={realTargets} />));
        expect(readCachedHolderTargets()).toHaveLength(realTargets.length);

        await act(async () => root.render(<BioXpMethodProgress report={{ workflow: { phase: 'executing', native_action_id: 'a1' } }} context={{ provenance: [{ occurrence_id: 'occ-1', step_id: 's1', native_action_ids: ['a1'] }], action_targets: {} }} />));
        expect(host.textContent).not.toContain('Native action location');
        expect(host.textContent).not.toContain('2D deck');
        expect(host.querySelectorAll('[data-holder-target]')).toHaveLength(18);
    });

    it('renders execution-time reported_applied.fields for thermal and Cavro events', async () => {
        const report = {
            reported_applied: {
                status: 'reported',
                fields: [
                    { action_id: 'th-1', field: 'setpoint_accepted', operation: 'thermal_hold', status: 'reported', reported_applied: { value: true } },
                    { action_id: 'th-1', field: 'temperature_reached', operation: 'thermal_hold', status: 'reported', reported_applied: { value: true } },
                    { action_id: 'th-1', field: 'dwell_complete', operation: 'thermal_hold', status: 'reported', reported_applied: { value: true } },
                    {
                        action_id: 'cav-1',
                        field: 'aspirate_speed',
                        operation: 'aspirate',
                        operation_index: 0,
                        status: 'completed',
                        reported_applied: { completion_verified: true },
                        channels: [{ channel: 0, ok: true }],
                        physical_effect_verified: false,
                    },
                ],
            },
        };
        await act(async () => root.render(<BioXpMethodApplicationFields value={report} />));
        const table = host.querySelector('[aria-label="Execution reported application fields"]')!;
        expect(table).not.toBeNull();
        expect(table.querySelectorAll('tbody tr')).toHaveLength(4);
        expect(table.textContent).toContain('setpoint_accepted');
        expect(table.textContent).toContain('temperature_reached');
        expect(table.textContent).toContain('dwell_complete');
        expect(table.textContent).toContain('physical_effect_verified=false');
    });

    it('shows Waiting for step outcomes while running and preserves terminal empty warning', async () => {
        for (const phase of ['executing', 'running', 'active', 'queued', 'dispatched']) {
            await act(async () => root.render(<BioXpMethodProgress report={{ workflow: { phase }, action_results: [] }} />));
            expect(host.textContent).toContain('Waiting for step outcomes…');
            expect(host.textContent).not.toContain('No occurrence outcomes reported.');
        }
        await act(async () => root.render(<BioXpMethodProgress report={{ workflow: { phase: 'terminal' }, action_results: [] }} />));
        expect(host.textContent).toContain('No occurrence outcomes reported.');
        expect(host.textContent).not.toContain('Waiting for step outcomes…');
    });
});

describe('5. Heated lid readout (axis: null) and workflow thermal_off', () => {
    it('displays thermal_blocks_c.lid without claiming nonexistent axis 1 and uses workflow thermal_off for Heaters off', async () => {
        const posts: Array<{ url: string; body: unknown }> = [];
        api.defaults.adapter = async config => {
            if (config.url === '/api/bioxp/operator-controls/thermal/readings') {
                return {
                    data: {
                        services: [{ board: 6, axis: 1, current_c: 999.0, target_c: 88.0, fan_speed: 255 }],
                        chiller_blocks_c: { rc: 4.1, oc: 8.2 },
                        thermal_blocks_c: { lid: 105.3, nest: 72.4, pedestal: 39.8 },
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            posts.push({ url: config.url!, body: config.data ? JSON.parse(config.data) : undefined });
            if (config.url === '/api/bioxp/methods/compile') {
                return { data: { document: { protocol_id: 'heaters-off', stages: [] }, issues: [] }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/bioxp/protocols/submit') {
                const body = JSON.parse(config.data);
                const id = `protocol-live-${createHash('sha256').update(body.idempotency_key).digest('hex')}`;
                return {
                    data: {
                        job_id: id,
                        status: 'completed',
                        command: { command_id: id, idempotency_key: body.idempotency_key, status: 'completed', terminal: true },
                        execution: { dry_run: false, runtime_state: { workflow: { command_id: id, phase: 'terminal', child_command_ids: [] }, action_results: [] } },
                    },
                    status: 202, statusText: 'Accepted', headers: {}, config,
                };
            }
            return { data: { status: 'completed', command_id: 'c-1', action_id: 'thermal.off' }, status: 200, statusText: 'OK', headers: {}, config };
        };
        const actions = [{
            action_id: 'route.thermal_heaters_off',
            kind: 'primitive',
            informational_path: '/thermal/heaters_off',
            enabled: true,
            inputs: [],
        }] as never;
        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <BioXpThermalControls variant="full" generation={5} ownershipGeneration={2} connected visible actions={actions} />
            </QueryClientProvider>,
        ));
        await tick();
        expect(host.querySelector('[data-bank="lid"] .bx-th-now')?.textContent).toContain('105.3 °C');
        expect(host.querySelector('[data-bank="lid"] .bx-th-now')?.textContent).not.toContain('999.0');
        expect(host.querySelector('[data-bank="lid"] [data-target="lid"]')?.textContent).toBe('—');
        expect(host.querySelector('[data-bank="nest"] .bx-th-now')?.textContent).toContain('72.4 °C');
        expect(host.querySelector('[data-bank="pedestal"] .bx-th-now')?.textContent).toContain('39.8 °C');

        const heatersOff = host.querySelector('button[aria-label="Heaters off"]') as HTMLButtonElement;
        await act(async () => heatersOff.click());
        await tick(40);
        expect(posts.some(p => p.url === '/api/bioxp/operator-controls/actions/route.thermal_heaters_off')).toBe(false);
        expect(posts.some(p => p.url === '/api/bioxp/methods/compile')).toBe(true);
        expect(posts.some(p => p.url === '/api/bioxp/protocols/submit')).toBe(true);
    });
});

describe('6. BioXpServiceRestart 2-click confirmation and visibility-gated polling', () => {
    it('requires confirmation before posting restart and stops polling when document is hidden', async () => {
        vi.useFakeTimers();
        let serviceGets = 0;
        let restartPosts = 0;
        api.defaults.adapter = async config => {
            if (config.url === '/api/bioxp/service') {
                serviceGets += 1;
                return { data: { available: true, detail: null, unit: 'bioxp-api.service', restart_in_progress: false }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/bioxp/service/restart') {
                restartPosts += 1;
                return { data: { restarted: true, unit: 'bioxp-api.service', active_state: 'active', sub_state: 'running', invocation_id: '1', pid: 10 }, status: 200, statusText: 'OK', headers: {}, config };
            }
            throw new Error(`Unexpected ${config.url}`);
        };
        await act(async () => root.render(<QueryClientProvider client={client}><BioXpServiceRestart generation={2} /></QueryClientProvider>));
        await act(async () => { await vi.advanceTimersByTimeAsync(20); });
        expect(serviceGets).toBe(1);

        // 1st click opens dialog without POSTing; Cancel dismisses without POSTing.
        const restartBtn = [...host.querySelectorAll('button')].find(b => b.textContent === 'Restart service')!;
        await act(async () => restartBtn.click());
        expect(restartPosts).toBe(0);
        expect(host.querySelector('[role="dialog"][aria-label="Restart the robot service"]')).not.toBeNull();
        const cancelBtn = [...host.querySelectorAll('button')].find(b => b.textContent === 'Cancel')!;
        await act(async () => cancelBtn.click());
        expect(restartPosts).toBe(0);

        // 2-click flow sends POST once.
        await act(async () => restartBtn.click());
        const confirmBtn = [...host.querySelectorAll('button')].find(b => b.textContent === 'Restart now')!;
        await act(async () => confirmBtn.click());
        await act(async () => { await vi.advanceTimersByTimeAsync(20); });
        expect(restartPosts).toBe(1);

        // Document hidden stops the 5s poll.
        const getsBeforeHide = serviceGets;
        await act(async () => {
            Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'hidden' });
            document.dispatchEvent(new Event('visibilitychange'));
        });
        await act(async () => { await vi.advanceTimersByTimeAsync(20_000); });
        expect(serviceGets).toBe(getsBeforeHide);

        // Visible resumes polling.
        await act(async () => {
            Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' });
            document.dispatchEvent(new Event('visibilitychange'));
        });
        await act(async () => { await vi.advanceTimersByTimeAsync(5_100); });
        expect(serviceGets).toBeGreaterThan(getsBeforeHide);
    });
});

describe('7. Recovery, Job Monitor, Pipettes, Calibration, Starting Deck, Plates, Well Pipetting, Operator Tabs, Materials, Sample Sheet, Layout', () => {
    it('JobMonitor clears wedged recovery key after failed /control POST and disables Pause/Abort when terminal, disconnected, or submitting', async () => {
        const jobId = 'job-hold-1';
        const controls: Array<Record<string, unknown>> = [];
        let failFirst = true;
        let terminal = false;
        const wf = { command_id: jobId, phase: 'waiting', gate: 'error_hold', gate_id: 'g-1', native_action_id: 'a-eject', source_occurrence_id: 'occ-1', attempt: 1 };
        const row = { action_id: 'a-eject', source_occurrence_id: 'occ-1', attempt: 1, hold_id: 'g-1', kind: 'tip_eject', ok: false, unresolved_attempt: true };
        const report = { job_id: jobId, workflow: wf, action_results: [row] };

        api.defaults.adapter = async config => {
            const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
            if (config.url === `/api/bioxp/methods/runs/${jobId}`) {
                return ok({
                    job_id: jobId,
                    status: terminal ? 'completed' : 'dispatched',
                    command: { command_id: jobId, ownership_generation: 3, status: terminal ? 'completed' : 'dispatched', terminal, state_version: 1 },
                    execution: { dry_run: false, runtime_state: { workflow: terminal ? { ...wf, phase: 'terminal', gate: null, gate_id: null } : wf } },
                });
            }
            if (config.url === `/api/bioxp/methods/runs/${jobId}/report`) return ok(report);
            if (config.url === `/api/bioxp/methods/runs/${jobId}/recovery-preview`) {
                const body = JSON.parse(config.data);
                return ok({ ...body, job_id: jobId, submitted: false, editable_settings: [], attempt_results: [row], sibling_results: [] });
            }
            if (config.url === `/api/bioxp/methods/runs/${jobId}/control`) {
                const body = JSON.parse(config.data);
                controls.push(body);
                if (failFirst) {
                    failFirst = false;
                    throw { response: { status: 409, data: { detail: 'Temporary hold rejection' } } };
                }
                return ok({ accepted: true, reached: true, command_id: jobId, idempotency_key: body.idempotency_key, ownership_generation: 3 });
            }
            throw new Error(`Unexpected ${config.url}`);
        };

        const renderMonitor = async (opts: { connected?: boolean; submitting?: boolean } = {}) => {
            await act(async () => root.render(
                <QueryClientProvider client={client}>
                    <BioXpWorkflowJobMonitor
                        methodsFacade
                        jobId={jobId}
                        generation={4}
                        connected={opts.connected ?? true}
                        controlsEnabled
                        submitting={opts.submitting ?? false}
                        recoveryReport={report}
                        busyRef={{ current: false }}
                        onBusyChange={() => {}}
                    />
                </QueryClientProvider>,
            ));
            await tick(40);
        };

        await renderMonitor();
        // tip_eject hold is matched automatically by BioXpRecoveryDecision!
        expect(host.textContent).toContain('Adjust failed step');
        expect(host.textContent).not.toContain('No matching failed pipetting attempt reported');

        // Submit retry -> fails with 409 -> switch to skip -> succeeds without wedging!
        const submitBtn = () => [...host.querySelectorAll('button')].find(b => b.textContent === 'Submit recovery decision') as HTMLButtonElement;
        await act(async () => submitBtn().click());
        await tick(40);
        expect(controls).toHaveLength(1);
        expect(controls[0].decision).toBe('retry');

        await setFieldValue(host.querySelector('select[aria-label="Recovery decision"]') as HTMLSelectElement, 'skip');
        const previewBtn = [...host.querySelectorAll('button')].find(b => b.textContent === 'Preview decision') as HTMLButtonElement;
        await act(async () => previewBtn.click());
        await tick(40);
        await act(async () => submitBtn().click());
        await tick(40);
        expect(controls).toHaveLength(2);
        expect(controls[1].decision).toBe('skip');
        expect(host.textContent).not.toContain('already pending reconciliation');

        // Pause/Abort disabled checks: submitting, disconnected, terminal.
        const pauseBtn = () => [...host.querySelectorAll('button')].find(b => b.textContent === 'Pause workflow') as HTMLButtonElement;
        const abortBtn = () => [...host.querySelectorAll('button')].find(b => b.textContent === 'Abort workflow') as HTMLButtonElement;
        const abortCheck = () => host.querySelector('input[type="checkbox"]') as HTMLInputElement;
        await act(async () => abortCheck().click());
        expect(pauseBtn().disabled).toBe(false);
        expect(abortBtn().disabled).toBe(false);

        await renderMonitor({ submitting: true });
        expect(pauseBtn().disabled).toBe(true);
        expect(abortBtn().disabled).toBe(true);

        await renderMonitor({ connected: false });
        expect(pauseBtn().disabled).toBe(true);
        expect(abortBtn().disabled).toBe(true);

        terminal = true;
        await renderMonitor({ connected: true, submitting: false });
        await act(async () => { await client.invalidateQueries(); });
        await tick(40);
        expect(pauseBtn().disabled).toBe(true);
        expect(abortBtn().disabled).toBe(true);
    });

    it('BioXpRecoveryDecision matches tip_eject holds directly', async () => {
        const row = { action_id: 'ej', attempt: 1, source_occurrence_id: 'occ', hold_id: 'gate', kind: 'tip_eject', ok: false, unresolved_attempt: true };
        const report = { job_id: 'j1', workflow: { gate_id: 'gate' }, action_results: [row] };
        api.defaults.adapter = async config => {
            if (config.url?.endsWith('/report')) return { data: report, status: 200, statusText: 'OK', headers: {}, config };
            if (config.url?.endsWith('/recovery-preview')) {
                return { data: { ...JSON.parse(config.data), job_id: 'j1', submitted: false, editable_settings: [], attempt_results: [row], sibling_results: [] }, status: 200, statusText: 'OK', headers: {}, config };
            }
            throw new Error(`Unexpected ${config.url}`);
        };
        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <BioXpRecoveryDecision jobId="j1" generation={1} gateId="gate" report={report} held={{ actionId: 'ej', occurrence: 'occ', attempt: 1 }} disabled={false} send={vi.fn()} />
            </QueryClientProvider>,
        ));
        await tick(40);
        expect(host.textContent).toContain('Adjust failed step');
    });

    it('BioXpPipetteCalibration skips cleared/whitespace known volumes instead of recording 0 uL', async () => {
        api.defaults.adapter = async config => {
            const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
            if (config.url === '/api/bioxp/tip-offsets') return ok({ tips: [] });
            if (config.url === '/api/bioxp/lld-profiles') return ok({ filtered_tips: true, profiles: {} });
            if (config.url === '/api/bioxp/methods/plates') return ok({ profiles: [{ id: 'thermo-4483485-enduraplate-fast', name: 'Fast' }] });
            if (config.url === '/api/bioxp/methods/compile') return ok({ document: { stages: [] }, issues: [] });
            if (config.url === '/api/bioxp/protocols/submit' || config.url?.includes('/jobs/')) {
                const body = config.data ? JSON.parse(config.data) : null;
                const id = body ? `protocol-live-${createHash('sha256').update(body.idempotency_key).digest('hex')}` : config.url!.split('/').at(-1)!;
                return ok({
                    job_id: id,
                    status: 'completed',
                    command: { command_id: id, idempotency_key: body?.idempotency_key, terminal: true, status: 'completed' },
                    execution: {
                        dry_run: false,
                        runtime_state: {
                            workflow: { command_id: id, phase: 'terminal' },
                            action_results: [{
                                pipette_result: {
                                    liquid_levels: [{
                                        channels: {
                                            '0': { found: true, height_above_floor_mm: '3.0', method: 'pLLD' },
                                            '1': { found: true, height_above_floor_mm: '2.0', method: 'pLLD' },
                                        },
                                    }],
                                },
                            }],
                        },
                    },
                });
            }
            throw new Error(`Unexpected ${config.url}`);
        };
        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <BioXpPipetteCalibration generation={3} connected destinations={[{ target: 'rc', label: 'RC', location_id: 3 } as never]} />
            </QueryClientProvider>,
        ));
        await tick(40);
        await setFieldValue(host.querySelector('[aria-label="Calibration station"]') as HTMLSelectElement, '3');
        const findBtn = [...host.querySelectorAll('button')].find(b => b.textContent === 'Find liquid')!;
        await act(async () => findBtn.click());
        await tick(60);

        await setFieldValue(host.querySelector('[aria-label="Known volume pipette 1"]') as HTMLInputElement, '25');
        // Type then clear pipette 2 input so knownUl[1] === '' (whitespace/empty).
        await setFieldValue(host.querySelector('[aria-label="Known volume pipette 2"]') as HTMLInputElement, '10');
        await setFieldValue(host.querySelector('[aria-label="Known volume pipette 2"]') as HTMLInputElement, '');
        const addBtn = [...host.querySelectorAll('button')].find(b => b.textContent === 'Add points from last search')!;
        await act(async () => addBtn.click());
        const items = [...host.querySelectorAll('[aria-label="Plate points"] li')];
        expect(items).toHaveLength(1);
        expect(items[0].textContent).toContain('25 µL');
        expect(host.querySelector('[aria-label="Plate points"]')?.textContent).not.toContain('0 µL');
    });

    it('BioXpPipetteControlPanel formats raw floating-point report ages cleanly', async () => {
        expect(formatReportAge(487.4258994799661)).toBe('8m 7s ago');
        expect(formatReportAge(14.4)).toBe('14s ago');
        expect(formatReportAge(59.6)).toBe('1m 0s ago');
        expect(formatReportAge(null)).toBe('not read since connect');

        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <BioXpPipetteControlPanel generation={1} connected pipettes={{ channels: [] } as never} freshness={{ state: 'stale', age_s: 487.4258994799661, fresh_for_s: 30 }} />
            </QueryClientProvider>,
        ));
        expect(host.textContent).toContain('last report 8m 7s ago');
        expect(host.textContent).not.toContain('487.4258');
    });

    it('BioXpMethodStartingDeck scopes BioXpTipGrid Undo history per rack via key={tray}', async () => {
        let latestPlan: WorkflowDeckPlan = {
            labware: [],
            materials: [],
            assignments: [],
            tip_racks: [
                { tray: 1, tips: 'full' },
                { tray: 2, tips: 'full' },
            ],
        };
        let setStationExternal!: (s: string) => void;
        function Harness() {
            const [plan, setPlan] = useState<WorkflowDeckPlan>(latestPlan);
            const [station, setStation] = useState('TECANRACK1');
            useEffect(() => { latestPlan = plan; setStationExternal = setStation; });
            return <BioXpMethodStartingDeck plan={plan} station={station} wells={[]} onChange={setPlan} />;
        }
        await act(async () => root.render(<Harness />));
        // Toggle well A1 off on Tip rack 1 -> pushes onto rack 1's Undo stack.
        await act(async () => (host.querySelector('button[aria-label="Tip A1"]') as HTMLButtonElement).click());
        const undo1 = [...host.querySelectorAll('button')].find(b => b.textContent === 'Undo') as HTMLButtonElement;
        expect(undo1.disabled).toBe(false);

        // Switch to Tip rack 2 -> fresh Undo stack, Undo is disabled!
        await act(async () => setStationExternal('TECANRACK2'));
        const undo2 = [...host.querySelectorAll('button')].find(b => b.textContent === 'Undo') as HTMLButtonElement;
        expect(undo2.disabled).toBe(true);
    });

    it('BioXpPlatesPanel and BioXpWellPipettingPanel use Bulk reagent holder wording', async () => {
        api.defaults.adapter = async config => {
            const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
            if (config.url?.startsWith('/api/bioxp/plate-profiles')) return ok({ plates: {}, loaded: {}, stations: {}, station_depth_offsets: [] });
            if (config.url === '/api/bioxp/methods/plates') return ok({ profiles: [] });
            if (config.url === '/api/bioxp/calibration-settings') return ok({ active_positions: [] });
            if (config.url?.startsWith('/api/bioxp/depth-offsets')) return ok({ max_mm: 15, standard: [] });
            throw new Error(`Unexpected ${config.url}`);
        };
        await act(async () => root.render(<QueryClientProvider client={client}><BioXpPlatesPanel generation={1} connected /></QueryClientProvider>));
        await tick(30);
        expect(host.querySelector('[data-station-default="LOC_TROUGH"]')?.textContent).toContain('Bulk reagent holder');

        await act(async () => root.render(<QueryClientProvider client={client}><BioXpWellPipettingPanel generation={1} connected section="Calibration" /></QueryClientProvider>));
        expect(host.textContent).toContain('Prefill from bulk reagent holder (OEM)');
        expect(host.textContent).not.toContain('Prefill from trough (OEM)');
    });

    it('BioXpOperatorControlTabs shows invoke receipt without opening Logs and renders Stop receipt once', async () => {
        const actionSpec = {
            action_id: 'route.ping', label: 'Ping', subsystem: 'diag', category: 'route', kind: 'primitive',
            safety_class: 'read_only', description: 'Ping', source_anchor: 'src', informational_method: 'POST',
            informational_path: '/diag/ping', provider_available: true, provider_unavailable_reason: null,
            available: true, unavailable_reason: null, enabled: true, disabled_reason: null, dependencies: [],
            requires_confirmation: false, timeout_seconds: 5, inputs: [], stages: [],
        };
        const stopSpec = {
            ...actionSpec,
            action_id: 'oem.x.stop', label: 'Stop X', safety_class: 'stop', informational_path: '/motion/oem/x/stop',
        };
        const catalogData = {
            machine_serial: '206', ownership_generation: 2, source_authority_verified: true,
            actions: [actionSpec, stopSpec],
            dashboard: { x_axis: { provider: { state: 'ready', lifecycle: { state: 'ready', awaiting_observation_receipt_id: null } } } },
            canonical: { actions: [], ownership_generation: 2, dashboard: { generated_at: 1, active_commands: [], latest_receipts: [] } },
        };
        api.defaults.adapter = async config => {
            if (config.url === '/api/bioxp/operator-controls/catalog') return { data: catalogWireFixture(catalogData, config.params?.view), status: 200, statusText: 'OK', headers: {}, config };
            if (config.url?.includes('/admission')) return { data: { enabled: true, disabled_reason: null, dependencies: [] }, status: 200, statusText: 'OK', headers: {}, config };
            if (config.url === '/api/bioxp/operator-controls/actions/route.ping') {
                return { data: { action_id: 'route.ping', command_id: 'cmd-ping-1', status: 'completed', machine_assessment: 'pass', operator_assessment: null, remote_acknowledged: true, physical_effect_verified: false, duration_ms: 5 }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/bioxp/operator-controls/actions/oem.x.stop') {
                return { data: { action_id: 'oem.x.stop', command_id: 'cmd-stop-1', status: 'completed', machine_assessment: 'pass', operator_assessment: null, remote_acknowledged: true, physical_effect_verified: false, duration_ms: 4 }, status: 200, statusText: 'OK', headers: {}, config };
            }
            throw new Error(`Unexpected ${config.url}`);
        };
        await act(async () => root.render(<QueryClientProvider client={client}><BioXpOperatorControlTabs generation={2} connected /></QueryClientProvider>));
        await tick(50);

        const runBtn = () => [...host.querySelectorAll('button')].find(b => b.textContent === 'Run exactly this action') as HTMLButtonElement;
        await act(async () => runBtn().click());
        await tick(40);
        // Receipt appears immediately even though Logs tab was never opened!
        expect(host.textContent).toContain('cmd-ping-1');

        // Run stop action -> only ONE [data-testid="advanced-stop-receipt"] node rendered.
        await act(async () => (host.querySelector('[data-action-id="oem.x.stop"]') as HTMLButtonElement).click());
        await tick(30);
        await act(async () => runBtn().click());
        await tick(40);
        expect(host.querySelectorAll('[data-testid="advanced-stop-receipt"]')).toHaveLength(1);
        expect(host.querySelector('[data-testid="advanced-stop-receipt"]')?.textContent).toContain('cmd-stop-1');
    });

    it('BioXpWorkflowMaterials clears materialId when selected material is deleted', async () => {
        function Harness() {
            const [plan, setPlan] = useState<WorkflowDeckPlan>({
                labware: [{ id: 'l1', station: 'LOC_RC', profile_id: '', name: 'Plate' }],
                materials: [],
                assignments: [],
            });
            return <BioXpWorkflowMaterials plan={plan} onChange={setPlan} selection={{ station: 'LOC_RC', wells: ['A1'] }} />;
        }
        await act(async () => root.render(<Harness />));
        const btn = (text: string) => [...host.querySelectorAll('button')].find(b => b.textContent === text) as HTMLButtonElement;
        await act(async () => btn('Add sample').click());
        expect(btn('Assign material to selected wells').disabled).toBe(false);
        await act(async () => btn('Remove material 1 and its assignments').click());
        expect(btn('Assign material to selected wells').disabled).toBe(true);
    });

    it('BioXpSampleSheetImport clears file input value so re-importing the same file fires change again', async () => {
        const csv = 'Sample,Volume (uL)\nS1,5\n';
        await act(async () => root.render(
            <BioXpSampleSheetImport plan={{ labware: [], materials: [], assignments: [] }} onChange={vi.fn()} selection={{ station: 'LOC_STRIP1', wells: [] }} />,
        ));
        const input = host.querySelector('input[type="file"]') as HTMLInputElement;
        let lastAssignedValue = 'C:\\fakepath\\samples.csv';
        const file = new File([csv], 'samples.csv', { type: 'text/csv' });
        Object.defineProperty(file, 'text', { value: async () => csv });
        Object.defineProperty(input, 'files', { configurable: true, value: [file] });
        Object.defineProperty(input, 'value', {
            configurable: true,
            get: () => lastAssignedValue,
            set: (v: string) => { lastAssignedValue = v; },
        });
        await act(async () => input.dispatchEvent(new Event('change', { bubbles: true })));
        await tick(20);
        expect(lastAssignedValue).toBe('');
        expect(host.textContent).toContain('samples.csv: 1 rows');
    });

    it('Layout cold-cache setBmsFeature preserves devFeatures and never throws TypeError', async () => {
        Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
        const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
            const url = String(input);
            if (url === '/api/system/features' && init?.method === 'PUT') {
                return { ok: true, json: async () => ({ features: { bioxp: true, ngs_ont: true, stats: true, protein_compute: true } }) } as Response;
            }
            // Keep GET /api/system/features failing so cache stays cold before PUT!
            if (url === '/api/system/features') {
                return { ok: false, status: 503, json: async () => ({}) } as Response;
            }
            return { ok: true, json: async () => ({}) } as Response;
        });
        vi.stubGlobal('fetch', fetchMock);
        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <ThemeProvider>
                    <MemoryRouter initialEntries={['/']}>
                        <Layout><div>Body</div></Layout>
                    </MemoryRouter>
                </ThemeProvider>
            </QueryClientProvider>,
        ));
        await tick(40);
        // Open System dropdown and click Add on a feature while ['bms-install-features'] cache is cold.
        const systemBtn = [...host.querySelectorAll('button')].find(b => b.textContent?.includes('System')) as HTMLButtonElement;
        await act(async () => systemBtn.click());
        const addBtn = [...host.querySelectorAll('button')].find(b => b.textContent === 'Add BioXP' || b.textContent === 'Remove BioXP') as HTMLButtonElement;
        expect(addBtn).toBeDefined();
        await act(async () => addBtn.click());
        await tick(40);
        const cached = client.getQueryData(['bms-install-features']) as Record<string, unknown>;
        expect(cached).toBeDefined();
        expect(cached.devFeatures).toBeTruthy();
        expect(typeof (cached.devFeatures as Record<string, unknown>).bioxp).toBe('boolean');
        expect(host.textContent).toContain('restart required');
    });
});

describe('8. Second-pass audit regressions (delivery truth, trough cold-start/preview, abort fallback, T201, Beta poller & recoveryKeys)', () => {
    it('Item 2: plain-string HTTP 503 does not mark run refused and keeps monitor polling, while structured not_submitted 404 suppresses polling', async () => {
        let submitMode: 'plain503' | 'structured404' = 'plain503';
        const jobPolls: string[] = [];
        const savedMethod = {
            id: 'm-delivery',
            revision: 1,
            name: 'Delivery Check',
            method: {
                schema: 'bms.bioxp-method.v1',
                name: 'Delivery Check',
                parameters: [],
                procedures: [],
                steps: [{ step_id: 's1', type: 'action', action: 'move', label: 'Move', inputs: { location_id: 2, well: 'A1' } }],
            },
        };
        api.defaults.adapter = async config => {
            const url = config.url ?? '';
            const method = (config.method ?? 'get').toLowerCase();
            const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
            if (url === '/api/bioxp/operator-controls/updates') return new Promise(() => {});
            if (url === '/api/bioxp/operator-controls/catalog') return ok({ canonical: { actions: [], dashboard: { deck: { head_alignment: { tip_location: -1 } } } } });
            if (url.endsWith('/catalog')) return ok({ actions: [] });
            if (url.endsWith('/schema')) return ok({ method: { type: 'object', properties: {} } });
            if (url.endsWith('/plates')) return ok({ profiles: [] });
            if (url.endsWith('/examples') || url.endsWith('/starters') || url.endsWith('/presets')) return ok([]);
            if (url.endsWith('/library') && method === 'get') return ok([savedMethod]);
            if (url.endsWith('/liquid-classes') && method === 'get') return ok([]);
            if (url.endsWith('/library/m-delivery') || url.endsWith('/library/m-delivery/revisions/1')) return ok(savedMethod);
            if (url.endsWith('/revisions')) return ok([savedMethod]);
            if (url.endsWith('/check')) return ok({ document: { stages: [] }, digest: 'd1', issues: [] });
            if (url.endsWith('/runs') && method === 'get') return ok({ rows: [] });
            if (url.includes('/methods/runs/protocol-live-') && url.endsWith('/context')) return ok({ job_id: url.split('/').at(-2), method: savedMethod.method, provenance: [] });
            if (url.includes('/methods/runs/protocol-live-') && method === 'get') {
                const jobId = url.split('/').at(-1)!;
                jobPolls.push(jobId);
                return ok({
                    job_id: jobId,
                    status: 'running',
                    command: { command_id: jobId, ownership_generation: 1, status: 'dispatched', terminal: false, state_version: 1 },
                    execution: { dry_run: false, runtime_state: { workflow: { command_id: jobId, phase: 'executing', requested_control: null } } },
                });
            }
            if ((url.endsWith('/quick-runs') || url.endsWith('/library/m-delivery/runs')) && method === 'post') {
                if (submitMode === 'plain503') {
                    throw { response: { status: 503, data: { detail: 'Service Unavailable' } } };
                }
                throw { response: { status: 404, data: { detail: { delivery: 'not_submitted', dispatch_state: 'not_dispatched', message: 'Saved method not found' } } } };
            }
            throw new Error(`Unexpected ${method} ${url}`);
        };

        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <BioXpWorkflowMutationProvider>
                    <BioXpMethodsWorkspace generation={7} connected controlsEnabled />
                </BioXpWorkflowMutationProvider>
            </QueryClientProvider>,
        ));
        await tick(40);

        // Open saved method so it can be submitted.
        await act(async () => host.querySelector<HTMLButtonElement>('[data-menu-button="open"]')!.click());
        await act(async () => host.querySelector<HTMLElement>('[aria-label="Library entry"] [data-value="m-delivery"]')!.click());
        const openBtn = [...host.querySelectorAll<HTMLButtonElement>('[data-menu="open"] button')].find(b => b.textContent === 'Open')!;
        await act(async () => openBtn.click());
        await tick(40);

        // Case A: plain-string HTTP 503 -> must NOT set refused:true, monitor MUST poll /runs/<jobId>.
        const ackBox = host.querySelector<HTMLInputElement>('.bxw-ack input[type="checkbox"]')!;
        await act(async () => ackBox.click());
        await act(async () => host.querySelector<HTMLButtonElement>('button.bxw-run')!.click());
        await tick(60);

        expect(host.textContent).not.toContain('Definite pre-admission refusal');
        expect(jobPolls.length).toBeGreaterThanOrEqual(1);
        const polled503Job = jobPolls[0];
        const storedAfter503 = JSON.parse(localStorage.getItem('bms.bioxp.method-runs.v2') ?? '[]');
        expect(storedAfter503.find((r: { jobId: string }) => r.jobId === polled503Job)?.refused).not.toBe(true);

        // Case B: structured delivery='not_submitted' 404 -> MUST set refused:true and suppress nonexistent-job polling.
        submitMode = 'structured404';
        await act(async () => host.querySelector<HTMLButtonElement>('#method-tab-0')!.click());
        await tick(20);
        const pollsBefore404 = jobPolls.length;
        await act(async () => ackBox.click());
        await act(async () => host.querySelector<HTMLButtonElement>('button.bxw-run')!.click());
        await tick(60);

        expect(host.textContent).toContain('Definite pre-admission refusal');
        const storedAfter404 = JSON.parse(localStorage.getItem('bms.bioxp.method-runs.v2') ?? '[]');
        const refusedJobId = storedAfter404[0]?.jobId;
        expect(storedAfter404[0]?.refused).toBe(true);
        expect(jobPolls.slice(pollsBefore404).includes(refusedJobId)).toBe(false);
    });

    it('Item 3: Preview and Run deck render passed holderTargets with empty localStorage, and cold-start deck suppresses legacy LOC_TROUGH opening cutout', async () => {
        const realTargets = holderCatalog.destination_options.filter(o => o.xy != null);
        const compileResult: MethodCompile = {
            document: { stages: [{ actions: [{ action_id: 'a1', kind: 'pipette_position', params: { location_id: 2, well: 'A1' } }] }] },
            issues: [],
            provenance: [{ occurrence_id: 'occ-1', step_id: 's1', loop_path: [], native_action_ids: ['a1'] }],
            simulation: {},
        } as unknown as MethodCompile;

        // Cold-start disconnected deck (empty localStorage, no holderTargets): keeps outer outline + label, suppresses legacy opening polygon, invents zero markers.
        localStorage.clear();
        await act(async () => root.render(<BioXpWorkflowDeck selection={{ station: '', wells: [] }} onChange={() => {}} />));
        expect(host.querySelector('[data-station="LOC_TROUGH"] .bwd-region-outer')).not.toBeNull();
        expect(host.querySelector('[data-station="LOC_TROUGH"]')?.textContent).toContain('Bulk reagent holder');
        expect(host.querySelector('[data-station="LOC_TROUGH"] .bwd-region-opening')).toBeNull();
        expect(host.querySelectorAll('[data-holder-target]')).toHaveLength(0);
        expect(host.querySelector('[data-station="WASTE_BIN"] .bwd-region-opening')).not.toBeNull();

        // BioXpMethodPreview with empty localStorage renders robot-published M1/M2/P1/P2 markers directly from holderTargets prop.
        localStorage.clear();
        await act(async () => root.render(<BioXpMethodPreview result={compileResult} holderTargets={realTargets} />));
        expect(host.querySelectorAll('[data-holder-target]')).toHaveLength(18);
        expect(host.querySelector('[data-station="LOC_TROUGH"] .bwd-region-opening')).toBeNull();

        // BioXpMethodProgress with empty localStorage renders robot-published M1/M2/P1/P2 markers directly from holderTargets prop.
        localStorage.clear();
        await act(async () => root.render(
            <BioXpMethodProgress
                report={{ workflow: { phase: 'executing', native_action_id: 'a1' } }}
                context={{ provenance: [{ occurrence_id: 'occ-1', step_id: 's1', native_action_ids: ['a1'] }], action_targets: {} }}
                holderTargets={realTargets}
            />,
        ));
        expect(host.querySelectorAll('[data-holder-target]')).toHaveLength(18);
        expect(host.querySelector('[data-station="LOC_TROUGH"] .bwd-region-opening')).toBeNull();
    });

    it('Item 3 & 4 & 6a: BioXpCockpit disables Software Abort before catalog admission, retains across transient failure, passes holderTargets on /bioxp/workflows, and stops Beta active-run polling on Workflows tab', async () => {
        vi.useFakeTimers();
        const realTargets = holderCatalog.destination_options.filter(o => o.xy != null);
        let catalogMode: 'fail' | 'admit' = 'fail';
        let betaRunsCalls = 0;
        localStorage.setItem(BIOXP_UI_LAYOUT_KEY, 'beta');

        const fullCatalog = {
            actions: [{
                action_id: 'route.stop_gripper',
                kind: 'primitive',
                informational_path: '/motion/diagnostics/stop',
                enabled: true,
                safety_class: 'stop',
            }],
            ownership_generation: 3,
            machine_serial: '206',
            dashboard: { pipettes: { channels: [] } },
            canonical: {
                ownership_generation: 3,
                actions: [
                    {
                        action_id: 'oem.abort_all',
                        enabled: true,
                        interrupt: true,
                        request_schema_version: 'bioxp.operator_interrupt_request.v1',
                        response_schema_version: 'bioxp.operator_action_receipt.v2',
                    },
                    {
                        action_id: 'oem.deck.move_to_location',
                        enabled: true,
                        interrupt: false,
                        request_schema_version: 'bioxp.operator_action_request.v2',
                        response_schema_version: 'bioxp.operator_action_receipt.v2',
                        destination_options: realTargets,
                    },
                ],
                dashboard: {
                    generated_at: Date.now() / 1000,
                    ownership_generation: 3,
                    active_commands: [],
                    latest_receipts: [],
                    deck: { head_alignment: { tip_location: -1 } },
                    telemetry: {
                        snapshot: { freshness: { state: 'fresh', age_s: 1 } },
                        temperatures: [],
                        motion: { enabled: true },
                        operation: { state: 'idle' },
                        enclosure: { door_closed: true, latch_closed: true },
                        axes: [{ axis: 'z', reference: 'homed', position_steps: 0 }],
                        x_axis: { status: { reference: 'homed', position_steps: 60 } },
                        y_axis: { reference_state: 'homed', observed_position_steps: 0 },
                        pipettes: { channels: [] },
                    },
                },
            },
        };

        api.defaults.adapter = async config => {
            const url = config.url ?? '';
            const ok = (data: unknown) => ({ data: structuredClone(data), status: 200, statusText: 'OK', headers: {}, config });
            if (url === '/api/bioxp/status') {
                return ok({
                    connection: { configured: true, active: true, reachable: true, generation: 5, hardware_fresh: true },
                    mutation_access: { enabled: true },
                });
            }
            if (url === '/api/bioxp/operator-controls/catalog') {
                if (catalogMode === 'fail') throw { response: { status: 503, data: { detail: 'Catalog unavailable' } } };
                const view = config.params?.view === 'metadata' ? 'metadata' : 'assessment';
                return ok(catalogWireFixture(fullCatalog, view));
            }
            if (url === '/api/bioxp/operator-controls/updates') return new Promise(() => {});
            if (url === '/api/bioxp/operator-controls/history') return ok({ rows: [] });
            if (url === '/api/bioxp/operator-controls/audit-health') return ok({ ok: true });
            if (url === '/api/bioxp/operator-controls/thermal/readings') return ok({ services: [], chiller_blocks_c: {}, thermal_blocks_c: {} });
            if (url === '/api/bioxp/service') return ok({ available: false });
            if (url === '/api/bioxp/camera/status') return ok({ available: false });
            if (url === '/api/bioxp/camera/stream/state') return ok({ active: false });
            if (url === '/api/bioxp/methods/runs') {
                if (config.params?.limit === 5) betaRunsCalls += 1;
                return ok({ rows: [] });
            }
            if (url.endsWith('/methods/catalog')) return ok({ actions: [] });
            if (url.endsWith('/methods/schema')) return ok({ method: { type: 'object', properties: {} } });
            if (url.endsWith('/methods/plates')) return ok({ profiles: [] });
            if (url.endsWith('/methods/examples') || url.endsWith('/methods/liquid-classes/starters') || url.endsWith('/methods/presets') || url.endsWith('/methods/library') || url.endsWith('/methods/liquid-classes')) return ok([]);
            return ok({});
        };

        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <MemoryRouter initialEntries={['/bioxp?ui=beta']}>
                    <BioXpCockpit />
                </MemoryRouter>
            </QueryClientProvider>,
        ));
        await act(async () => { await vi.advanceTimersByTimeAsync(50); });

        // Before any catalog admission on generation 5, Software Abort MUST be disabled (not fallback true)!
        const abortBtn = () => [...host.querySelectorAll<HTMLButtonElement>('button')].find(b => b.textContent?.includes('Software Abort'))!;
        expect(abortBtn().disabled).toBe(true);
        expect(betaRunsCalls).toBeGreaterThanOrEqual(1);

        // Once catalog admits oem.abort_all, Software Abort enables.
        catalogMode = 'admit';
        await act(async () => { await vi.advanceTimersByTimeAsync(5_100); });
        expect(abortBtn().disabled).toBe(false);

        // Transient catalog failure on the SAME generation keeps Software Abort enabled via retainedInterruptsRef.
        catalogMode = 'fail';
        await act(async () => { await vi.advanceTimersByTimeAsync(5_100); });
        expect(abortBtn().disabled).toBe(false);

        // Switch to Workflows tab: betaActiveRunsQuery (limit=5) stops polling, and holderTargets render with empty localStorage!
        localStorage.removeItem('bms.bioxp.holder-targets.v1');
        await act(async () => host.querySelector<HTMLButtonElement>('#control-tab-workflows')!.click());
        await act(async () => { await vi.advanceTimersByTimeAsync(50); });
        expect(host.querySelectorAll('#control-panel-workflows [data-holder-target]')).toHaveLength(18);
        const betaCallsOnWorkflows = betaRunsCalls;
        await act(async () => { await vi.advanceTimersByTimeAsync(25_000); });
        expect(betaRunsCalls).toBe(betaCallsOnWorkflows);

        // Direct landing on /bioxp/workflows with empty localStorage also loads catalog and passes holderTargets immediately.
        await act(async () => root.unmount());
        client.clear();
        localStorage.clear();
        catalogMode = 'admit';
        root = createRoot(host);
        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <MemoryRouter initialEntries={['/bioxp/workflows']}>
                    <BioXpCockpit />
                </MemoryRouter>
            </QueryClientProvider>,
        ));
        await act(async () => { await vi.advanceTimersByTimeAsync(50); });
        expect(host.querySelectorAll('#control-panel-workflows [data-holder-target]')).toHaveLength(18);
    });

    it('Item 5: T201 Unknown is displayed as disabled option on both Beta left/right selects and StartingDeck only when already T201, and absent otherwise', async () => {
        const planWithT201: WorkflowDeckPlan = {
            tip_racks: [
                { tray: 1, tip_type: 'T201', tips: 'full' },
                { tray: 2, tip_type: 'T200', tips: 'full' },
            ],
        };
        const onPlanChange = vi.fn();
        await act(async () => root.render(
            <div>
                <BioXpBetaTipsStep
                    method={{ schema: 'bms.bioxp-method.v1', name: 'M', steps: [] }}
                    plan={planWithT201}
                    selectedTray={1}
                    onSelectTray={() => {}}
                    onPlanChange={onPlanChange}
                    onMethodChange={() => {}}
                    generation={0}
                />
                <BioXpBetaTipRackPanel plan={planWithT201} tray={1} onPlanChange={onPlanChange} generation={0} />
            </div>,
        ));

        const left1 = host.querySelector<HTMLSelectElement>('select[aria-label="Tip rack 1 tip size"]')!;
        const right1 = host.querySelector<HTMLSelectElement>('select[aria-label="Tip rack 1 tip type"]')!;
        expect(left1.value).toBe('T201');
        expect(right1.value).toBe('T201');
        const left1Opt = left1.querySelector<HTMLOptionElement>('option[value="T201"]')!;
        const right1Opt = right1.querySelector<HTMLOptionElement>('option[value="T201"]')!;
        expect(left1Opt).not.toBeNull();
        expect(left1Opt.disabled).toBe(true);
        expect(left1Opt.textContent).toBe('Unknown');
        expect(right1Opt).not.toBeNull();
        expect(right1Opt.disabled).toBe(true);
        expect(right1Opt.textContent).toBe('Unknown');

        // Rack 2 (T200) and Rack 3 (unset) on left card must NOT expose T201 at all.
        expect(host.querySelector('select[aria-label="Tip rack 2 tip size"] option[value="T201"]')).toBeNull();
        expect(host.querySelector('select[aria-label="Tip rack 3 tip size"] option[value="T201"]')).toBeNull();

        // Right panel on rack 2 (T200) and rack 3 (unset) must NOT expose T201.
        await act(async () => root.render(<BioXpBetaTipRackPanel plan={planWithT201} tray={2} onPlanChange={onPlanChange} generation={0} />));
        expect(host.querySelector('select[aria-label="Tip rack 2 tip type"] option[value="T201"]')).toBeNull();
        await act(async () => root.render(<BioXpBetaTipRackPanel plan={planWithT201} tray={3} onPlanChange={onPlanChange} generation={0} />));
        expect(host.querySelector('select[aria-label="Tip rack 3 tip type"] option[value="T201"]')).toBeNull();

        // BioXpMethodStartingDeck: disabled T201 when present, absent when unset/T200.
        await act(async () => root.render(<BioXpMethodStartingDeck plan={planWithT201} station="TECANRACK1" wells={[]} onChange={onPlanChange} />));
        const deck1 = host.querySelector<HTMLSelectElement>('select[aria-label="Tip rack 1 tip type"]')!;
        expect(deck1.value).toBe('T201');
        const deck1Opt = deck1.querySelector<HTMLOptionElement>('option[value="T201"]')!;
        expect(deck1Opt.disabled).toBe(true);
        expect(deck1Opt.textContent).toBe('Unknown');

        await act(async () => root.render(<BioXpMethodStartingDeck plan={planWithT201} station="TECANRACK2" wells={[]} onChange={onPlanChange} />));
        expect(host.querySelector('select[aria-label="Tip rack 2 tip type"] option[value="T201"]')).toBeNull();
    });

    it('Item 6b: recoveryKeys clears on 422, but retains frozen UUID and blocks switching decision on 502, 504, and network errors', async () => {
        const runCase = async (gateId: string, mode: '422' | '502' | '504' | 'network') => {
            const jobId = `job-rec-${mode}`;
            const controls: Array<Record<string, unknown>> = [];
            let failOnce = true;
            const wf = { command_id: jobId, phase: 'waiting', gate: 'error_hold', gate_id: gateId, native_action_id: 'a-eject', source_occurrence_id: 'occ-1', attempt: 1 };
            const row = { action_id: 'a-eject', source_occurrence_id: 'occ-1', attempt: 1, hold_id: gateId, kind: 'tip_eject', ok: false, unresolved_attempt: true };
            const report = { job_id: jobId, workflow: wf, action_results: [row] };

            api.defaults.adapter = async config => {
                const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
                if (config.url === `/api/bioxp/methods/runs/${jobId}`) {
                    return ok({
                        job_id: jobId,
                        status: 'dispatched',
                        command: { command_id: jobId, ownership_generation: 3, status: 'dispatched', terminal: false, state_version: 1 },
                        execution: { dry_run: false, runtime_state: { workflow: wf } },
                    });
                }
                if (config.url === `/api/bioxp/methods/runs/${jobId}/report`) return ok(report);
                if (config.url === `/api/bioxp/methods/runs/${jobId}/recovery-preview`) {
                    const body = JSON.parse(config.data);
                    return ok({ ...body, job_id: jobId, submitted: false, editable_settings: [], attempt_results: [row], sibling_results: [] });
                }
                if (config.url === `/api/bioxp/methods/runs/${jobId}/control`) {
                    const body = JSON.parse(config.data);
                    controls.push(body);
                    if (failOnce) {
                        failOnce = false;
                        if (mode === '422') throw { response: { status: 422, data: { detail: 'Invalid override' } } };
                        if (mode === '502') throw { response: { status: 502, data: { detail: 'Bad Gateway' } } };
                        if (mode === '504') throw { response: { status: 504, data: { detail: 'Gateway Timeout' } } };
                        throw new Error('Network Error');
                    }
                    return ok({ accepted: true, reached: true, command_id: jobId, idempotency_key: body.idempotency_key, ownership_generation: 3 });
                }
                throw new Error(`Unexpected ${config.url}`);
            };

            client.clear();
            await act(async () => root.render(
                <QueryClientProvider client={client}>
                    <BioXpWorkflowJobMonitor
                        key={jobId}
                        methodsFacade
                        jobId={jobId}
                        generation={4}
                        connected
                        controlsEnabled
                        recoveryReport={report}
                        busyRef={{ current: false }}
                        onBusyChange={() => {}}
                    />
                </QueryClientProvider>,
            ));
            await tick(40);

            const submitBtn = () => [...host.querySelectorAll('button')].find(b => b.textContent === 'Submit recovery decision') as HTMLButtonElement;
            const previewBtn = () => [...host.querySelectorAll('button')].find(b => b.textContent === 'Preview decision') as HTMLButtonElement;
            const decisionSel = () => host.querySelector('select[aria-label="Recovery decision"]') as HTMLSelectElement;

            // 1st submit (retry) fails with the configured error.
            await act(async () => submitBtn().click());
            await tick(40);
            expect(controls).toHaveLength(1);
            const firstKey = String(controls[0].idempotency_key);
            expect(controls[0].decision).toBe('retry');

            // Switch to skip and attempt submit.
            await setFieldValue(decisionSel(), 'skip');
            await act(async () => previewBtn().click());
            await tick(40);
            await act(async () => submitBtn().click());
            await tick(40);

            if (mode === '422') {
                expect(controls).toHaveLength(2);
                expect(controls[1].decision).toBe('skip');
                expect(controls[1].idempotency_key).not.toBe(firstKey);
            } else {
                // Must reject switching decision without sending a second POST!
                expect(controls).toHaveLength(1);
                expect(host.textContent).toContain('already pending reconciliation');

                // Switching back to exact original decision (retry) MUST reuse the exact same idempotency UUID!
                await setFieldValue(decisionSel(), 'retry');
                await act(async () => previewBtn().click());
                await tick(40);
                await act(async () => submitBtn().click());
                await tick(40);
                expect(controls).toHaveLength(2);
                expect(controls[1].decision).toBe('retry');
                expect(controls[1].idempotency_key).toBe(firstKey);
            }
        };

        await runCase('g-422', '422');
        await runCase('g-502', '502');
        await runCase('g-504', '504');
        await runCase('g-net', 'network');
    });

    it('Item 7: BioXpBetaRunsSplit renders Create recovery draft whenever visibleReport is loaded, even when runIsTerminal is false', async () => {
        const jobId = `protocol-live-${'d'.repeat(64)}`;
        const provenance = [{ occurrence_id: 'occ-1', step_id: 's1', path: '/steps/0', call_path: [], loop_path: [], native_action_ids: ['a1'] }];
        const visibleReport = {
            job_id: jobId,
            workflow: { command_id: jobId, phase: 'waiting', gate: 'error_hold' },
            method_snapshot: { method: { name: 'Held Run', steps: [{ step_id: 's1', label: 'Dispense' }] }, compilation: { provenance } },
            occurrences: [],
        };
        api.defaults.adapter = async config => ({
            data: {
                job_id: jobId,
                status: 'waiting',
                command: { command_id: jobId, ownership_generation: 1, status: 'dispatched', terminal: false, state_version: 1 },
                execution: { dry_run: false, runtime_state: { workflow: visibleReport.workflow } },
            },
            status: 200, statusText: 'OK', headers: {}, config,
        });
        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <BioXpBetaRunsSplit
                    history={[]}
                    robotJobs={[]}
                    runsLoading={false}
                    runsSearch=""
                    runsOffset={0}
                    onRunsSearchChange={() => {}}
                    onRunsOffsetChange={() => {}}
                    onRefreshRuns={() => {}}
                    discoveryError={null}
                    run={{ jobId, key: 'k1', generation: 3, snapshot: {}, name: 'Held Run', startedAt: '2026-12-01T00:00:00Z' }}
                    runTitle="Held Run"
                    runStatus="waiting"
                    runPhase="waiting"
                    runIsTerminal={false}
                    runPending={false}
                    runMessage={null}
                    runContext={undefined}
                    runContextError={false}
                    liveObservation={null}
                    accepted={null}
                    visibleReport={visibleReport}
                    provenance={provenance}
                    occurrence="occ-1"
                    nativeAction=""
                    recoveryInitialState={undefined}
                    recoveryEvidence={null}
                    onOccurrenceChange={() => {}}
                    onNativeActionChange={() => {}}
                    onRecoveryInitialStateChange={() => {}}
                    onSelectHistory={() => {}}
                    onSelectRobotJob={() => {}}
                    onClone={() => {}}
                    onLoadReport={() => {}}
                    onExportJson={() => {}}
                    onCreateRecovery={() => {}}
                    onHeld={() => {}}
                    onObserved={() => {}}
                    jobDisplayName={() => 'Held Run'}
                    formatWhen={() => 'now'}
                    generation={3}
                    connected
                    controlsEnabled
                    visible
                    busy={false}
                    storageBusy={false}
                    busyRef={{ current: false }}
                    onBusyChange={() => {}}
                />
            </QueryClientProvider>,
        ));
        await tick(30);
        const recoverySection = host.querySelector('section[aria-label="Create recovery draft"]');
        expect(recoverySection).not.toBeNull();
        expect(recoverySection?.textContent).toContain('Create recovery draft');
    });
});
