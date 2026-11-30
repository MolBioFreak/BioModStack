import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import blockedPreviewWire from '../fixtures/blocked-preparation-preview.json?raw';
import '../../src/components/ExecutionPlanApproval';
import { ExecutionPolicyControl } from '../../src/components/ExecutionPolicyControl';
import { ExecutionTargetPicker } from '../../src/components/ExecutionTargetPicker';
import { ProteinModificationTemplate } from '../../src/components/ProteinModificationTemplate';
import {
    DE_NOVO_PRELOAD_SELECTION,
    IndependentProvisionPanel,
    WorkflowProvisionPanel,
} from '../../src/components/dashboard/IndependentProvisionPanel';
import { ManagedRuntimeInventoryPanel } from '../../src/components/dashboard/ManagedRuntimeInventoryPanel';
import { RemotePreloadPanel } from '../../src/components/dashboard/RemotePreloadPanel';
import { setDraftExecutionPolicy } from '../../src/lib/executionPolicy';
import {
    api,
    EXECUTION_TARGET_STORAGE_KEY,
    type ArtifactPage,
    type CatalogProvisionSelection,
    type ExecutionTarget,
    type ManagedRuntimeInventory,
    type PreloadArtifactReceipt,
    type ProvisionPreview,
    type ProvisionSelection,
    type ShapeNativeSettingsDefinition,
    type ShapeSettingsDefinition,
    type WorkflowPackCatalogEntry,
} from '../../src/lib/api';

vi.mock('../../src/components/CanonicalMeshPreview', () => ({ default: () => <div /> }));
vi.mock('../../src/components/EpitopeMolstarViewer', () => ({ default: () => <div /> }));
vi.mock('../../src/components/MolstarViewer', () => ({ default: () => <div /> }));

const ok = (data: unknown, config: any = {}) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
const compactEmpty = { artifact_summary: { total_count: 0, verified_count: 0, total_bytes: 0, verified_bytes: 0 }, cached_artifact_count: 0 };
const sampleArtifacts = [{ name: 'runtime/protenix.sif', sha256: 'a'.repeat(64), size_bytes: 1234 }];
const makePreview = (selection: ProvisionSelection): ProvisionPreview => ({
    selection,
    artifacts: sampleArtifacts,
    total_bytes: 1234,
    preview_sha256: 'b'.repeat(64),
    scientific_ready: false,
    scope: 'download_only',
});

// Static catalog fixture (no synchronous Python subprocess at import time).
const structurePredictionPack: WorkflowPackCatalogEntry = {
    kind: 'workflow_pack',
    workflow_id: 'structure_prediction',
    components: [
        { model_id: 'protenix', label: 'Protenix', selected_by_default: true },
        { model_id: 'pytorch_frustratometer', label: 'PyTorch Frustratometer', selected_by_default: true },
        { model_id: 'esmfold2', label: 'ESMFold2', selected_by_default: false },
        { model_id: 'boltz2', label: 'Boltz-2', selected_by_default: false },
        { model_id: 'boltz_cp_experimental', label: 'Fold-CP', selected_by_default: false },
    ],
};
const baseCatalog = (): Array<CatalogProvisionSelection | WorkflowPackCatalogEntry> => [
    { kind: 'model', model_id: 'protenix' },
    { kind: 'image', model_id: 'protenix' },
    { kind: 'image', model_id: 'foldcp' },
    { kind: 'model', model_id: 'esmfold2' },
    { kind: 'workflow_pack', workflow_id: 'structure_prediction', components: [] },
    { kind: 'workflow_pack', workflow_id: 'antibody_denovo', components: [] },
    { kind: 'workflow_pack', workflow_id: 'de_novo_design', components: [] },
];
const componentCatalog = (): Array<CatalogProvisionSelection | WorkflowPackCatalogEntry> => [
    { kind: 'model', model_id: 'protenix' },
    { kind: 'image', model_id: 'protenix' },
    { kind: 'image', model_id: 'foldcp' },
    { kind: 'model', model_id: 'esmfold2' },
    structurePredictionPack,
    { kind: 'workflow_pack', workflow_id: 'antibody_denovo', components: [] },
    { kind: 'workflow_pack', workflow_id: 'de_novo_design', components: [] },
];

const makeTarget = (overrides: Partial<ExecutionTarget> = {}): ExecutionTarget => ({
    id: 'vast:123', provider: 'vast', provider_instance_id: '123', name: 'Worker',
    state: 'ready', active: true, host: 'host', port: 22, username: 'root', remote_root: '/opt/bms',
    host_key_sha256: 'c'.repeat(64), capabilities: {}, pricing: {},
    last_error: null, last_seen_at: null, activated_at: null, ...overrides,
});

const makePreload = (overrides: Partial<NonNullable<ExecutionTarget['preload']>> = {}): NonNullable<ExecutionTarget['preload']> => ({
    ...compactEmpty,
    operation_id: 'op-1',
    source_revision: 'a'.repeat(40),
    source_tree: 'b'.repeat(40),
    request_sha256: 'c'.repeat(64),
    phase: 'transferring',
    artifact: null,
    message: 'Transferring',
    started_at: '2026-09-20T23:54:14Z',
    updated_at: '2026-09-20T23:56:14Z',
    ...overrides,
});

const makeObservation = (): ManagedRuntimeInventory => ({
    observed_at: '2026-09-07T15:00:00Z',
    boot_id: 'boot-identity',
    state: 'current',
    scope: 'managed_independent_asset_releases',
    scientific_ready: false,
    critical_runtime_ready: false,
    blockers: ['critical_release_not_verified', 'scientific_readiness_not_checked'],
    releases: [
        {
            selection: { kind: 'model', model_id: 'protenix' },
            release_sha256: 'a'.repeat(64),
            source_revision: 'b'.repeat(40),
            source_tree: 'c'.repeat(40),
            state: 'partial',
            artifacts: [{ name: 'weights/model.pt', size_bytes: 1234, sha256: 'd'.repeat(64), state: 'missing' }],
        },
        {
            selection: { kind: 'image', model_id: 'esmfold2' },
            release_sha256: 'e'.repeat(64),
            source_revision: 'b'.repeat(40),
            source_tree: 'c'.repeat(40),
            state: 'verified',
            artifacts: [{ name: 'images/esmfold2.sif', size_bytes: 5678, sha256: 'f'.repeat(64), state: 'verified' }],
        },
    ],
});

const nativeShapeSettings = (model_id: string, mode: string): ShapeNativeSettingsDefinition => ({
    model_id,
    mode,
    model_version: 'fixture',
    schema_sha256: 'a'.repeat(64),
    params: [],
    initial_values: {},
    contextual_defaults: {},
    contextual_default_reason: 'Offline navigation fixture',
});
const shapeSettingsFixture: ShapeSettingsDefinition = {
    schema: 'bms_shape_settings_v1',
    sequence_engines: ['proteinmpnn', 'fampnn', 'caliby_experimental'],
    validators: {
        esmfold2: nativeShapeSettings('esmfold2', 'fold'),
        boltz2: nativeShapeSettings('boltz2', 'predict'),
        protenix_v2: nativeShapeSettings('protenix', 'predict'),
    },
};

const defaultAdapter = api.defaults.adapter;
const settle = (ms = 20) => new Promise((resolve) => setTimeout(resolve, ms));

let container: HTMLDivElement;
let root: Root;
let client: QueryClient;
let target: ExecutionTarget;
let catalogData: Array<CatalogProvisionSelection | WorkflowPackCatalogEntry>;
let posts: Array<{ url: string; body: any }>;
let gets: Array<{ url: string; params: Record<string, unknown> }>;
const changed = vi.fn(async () => {});

const button = (text: string, within: ParentNode = container) =>
    [...within.querySelectorAll('button')].find(b => b.textContent === text);

const click = async (text: string, options: { twice?: boolean; within?: ParentNode } = {}) => {
    const targetBtn = button(text, options.within);
    expect(targetBtn, `button "${text}"`).toBeTruthy();
    await act(async () => {
        targetBtn!.click();
        if (options.twice) targetBtn!.click();
        await settle();
    });
};

const disclose = async (labelPrefix: string, within: ParentNode = container) => {
    await act(async () => {
        const details = [...within.querySelectorAll('details')].find(item => item.querySelector('summary')?.textContent?.startsWith(labelPrefix));
        expect(details, `details "${labelPrefix}"`).toBeTruthy();
        details!.open = !details!.open;
        details!.dispatchEvent(new Event('toggle'));
        await settle();
    });
};

const selectOption = async (label: string, value: string) => {
    if (label === 'Provision model' && !container.querySelector('[aria-label="Provision model"]')) {
        await selectOption('Provision scope', 'model');
    }
    await act(async () => {
        const select = container.querySelector<HTMLSelectElement>(`[aria-label="${label}"]`)!;
        expect(select, `select "${label}"`).toBeTruthy();
        select.value = value;
        select.dispatchEvent(new Event('change', { bubbles: true }));
        await settle();
    });
};

const renderNode = async (node: React.ReactNode) => {
    await act(async () => {
        root.render(
            <QueryClientProvider client={client}>
                <MemoryRouter>{node}</MemoryRouter>
            </QueryClientProvider>,
        );
    });
    await act(async () => { await settle(); });
};

const renderPreloadOpen = async (jobs: Array<{ id: string; name?: string; model_id: string }> = []) => {
    await renderNode(<RemotePreloadPanel target={target} jobs={jobs} onChanged={changed} />);
    await act(async () => {
        const details = [...container.querySelectorAll('details')].find(item => item.querySelector('summary')?.textContent?.includes('Prepare worker'));
        if (details && !details.open) {
            details.open = true;
            details.dispatchEvent(new Event('toggle'));
        }
        await settle();
    });
};

beforeEach(() => {
    target = makeTarget();
    catalogData = baseCatalog();
    posts = [];
    gets = [];
    changed.mockClear();
    window.history.replaceState({}, '', '/submit');
    window.sessionStorage.clear();
    window.localStorage.clear();
    setDraftExecutionPolicy(undefined);
    client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } } });
    container = document.createElement('div');
    document.body.append(container);
    root = createRoot(container);
    api.defaults.adapter = async config => {
        const url = String(config.url);
        if (config.method === 'get') {
            gets.push({ url, params: (config.params ?? {}) as Record<string, unknown> });
            if (url.endsWith('/artifacts')) {
                return ok({
                    items: [{ ...sampleArtifacts[0], state: 'interrupted' }],
                    total_count: 1,
                    offset: 0,
                    limit: 100,
                    operation_id: target.preload?.operation_id,
                    sequence: target.preload?.sequence,
                }, config);
            }
            if (url === '/api/models') {
                return ok([
                    { id: 'boltz2', name: 'Boltz-2' },
                    { id: 'protenix', name: 'Protenix' },
                    { id: 'esmfold2', name: 'ESMFold2' },
                    { id: 'foldcp', name: 'FoldCP' },
                    { id: 'unsupported', name: 'Other registered model' },
                ], config);
            }
            if (url === '/api/templates') return ok([{ id: 'molecular_dynamics', name: 'Molecular Dynamics' }], config);
            if (url.endsWith('/catalog')) return ok(catalogData, config);
            if (url.endsWith('/runtime-inventory') || url.endsWith('/runtime-inventory/summary')) return ok(null, config);
            return ok([target], config);
        }
        const body = config.data ? JSON.parse(String(config.data)) : undefined;
        posts.push({ url, body });
        if (url === '/api/jobs/execution-plan/preview') {
            return ok({
                schema: 'bms.job.execution-preview.v1',
                approval_digest: 'd'.repeat(64),
                admissible: true,
                request: body,
                plan: {
                    requested_json: body.params,
                    effective_json: body.params,
                    source_identity: { revision: 'a'.repeat(40), tree: 'b'.repeat(40) },
                    metadata: { static_components: [], dynamic_templates: [], external_services: [] },
                },
                deferred_preparation: [],
                blockers: [],
            }, config);
        }
        return ok(url.endsWith('/preview') ? makePreview(body) : target, config);
    };
});

afterEach(async () => {
    await act(async () => root.unmount());
    client.clear();
    container.remove();
    api.defaults.adapter = defaultAdapter;
    window.sessionStorage.clear();
    window.localStorage.clear();
    setDraftExecutionPolicy(undefined);
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    vi.useRealTimers();
});

// ---------------------------------------------------------------------------
// 1. Workflow-pack component selection, one-click packs, and blocked previews
// ---------------------------------------------------------------------------
describe('workflow pack & scope provisioning', () => {
    const componentInput = (modelId: string) => {
        const label = structurePredictionPack.components.find(item => item.model_id === modelId)!.label;
        return [...container.querySelectorAll('label')].find(item => item.textContent === label)!.querySelector<HTMLInputElement>('input')!;
    };
    const toggleComponent = async (modelId: string) => {
        await act(async () => { componentInput(modelId).click(); await settle(); });
    };

    it('sends workflow-pack component defaults, subset edits, full-pack toggle, and refuses empty selection', async () => {
        catalogData = componentCatalog();
        await renderPreloadOpen();
        await selectOption('Preparation workflow', 'structure_prediction');

        expect(componentInput('protenix').checked).toBe(true);
        expect(componentInput('pytorch_frustratometer').checked).toBe(true);
        expect(componentInput('esmfold2').checked).toBe(false);
        expect(posts).toEqual([]);

        const defaults = { kind: 'workflow_pack', workflow_id: 'structure_prediction', component_ids: ['protenix', 'pytorch_frustratometer'] };
        await click('Preview artifact downloads');
        expect(posts[0].body).toEqual(defaults);
        expect(button('Start provision')!.disabled).toBe(false);

        // Editing component selection invalidates the previous preview.
        await toggleComponent('esmfold2');
        expect(button('Start provision')!.disabled).toBe(true);
        await click('Preview artifact downloads');
        expect(posts.at(-1)?.body).toEqual({ ...defaults, component_ids: ['esmfold2', 'protenix', 'pytorch_frustratometer'] });

        // One-click prepare deduplicates same-tick double click and attaches preview_sha256.
        await toggleComponent('esmfold2');
        await click('Prepare selected components', { twice: true });
        expect(posts.slice(-2).map(item => item.body)).toEqual([defaults, { ...defaults, preview_sha256: 'b'.repeat(64) }]);

        // Selecting all components sends the historical whole-pack request without component_ids.
        await act(async () => {
            [...container.querySelectorAll('label')].find(item => item.textContent === 'All components (full workflow)')!.querySelector<HTMLInputElement>('input')!.click();
            await settle();
        });
        await click('Prepare entire workflow');
        expect(posts.slice(-2).map(item => item.body)).toEqual([
            { kind: 'workflow_pack', workflow_id: 'structure_prediction' },
            { kind: 'workflow_pack', workflow_id: 'structure_prediction', preview_sha256: 'b'.repeat(64) },
        ]);

        // Clearing every component disables preview & start with zero POSTs.
        for (const comp of structurePredictionPack.components) {
            if (componentInput(comp.model_id).checked) await toggleComponent(comp.model_id);
        }
        expect(button('Preview artifact downloads')!.disabled).toBe(true);
        expect(button('Start provision')!.disabled).toBe(true);
    });

    it('prepares whole workflow packs in one click, survives active claim arrival, and blocks on host asset blockers', async () => {
        target = { ...target, active_job_ids: [] };
        await renderPreloadOpen();
        await selectOption('Preparation workflow', 'antibody_denovo');
        await click('Prepare entire workflow', { twice: true });
        expect(posts).toEqual([
            { url: '/api/execution-targets/vast%3A123/provision/preview', body: { kind: 'workflow_pack', workflow_id: 'antibody_denovo' } },
            { url: '/api/execution-targets/vast%3A123/provision', body: { kind: 'workflow_pack', workflow_id: 'antibody_denovo', preview_sha256: 'b'.repeat(64) } },
        ]);
        expect(posts.some(post => post.url.endsWith('/runtime-inventory/refresh'))).toBe(false);

        // Claim arrival mid-preview still finishes the explicitly requested one-click pack.
        posts = [];
        await selectOption('Preparation workflow', 'structure_prediction');
        let finish!: (value: ReturnType<typeof ok>) => void;
        vi.spyOn(api, 'post').mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
        await click('Prepare entire workflow');
        target = { ...target, active_job_ids: ['claimed'], progress: null };
        await renderPreloadOpen();
        await act(async () => { finish(ok(makePreview({ kind: 'workflow_pack', workflow_id: 'structure_prediction' }))); await settle(); });
        expect(posts).toEqual([
            { url: '/api/execution-targets/vast%3A123/provision', body: { kind: 'workflow_pack', workflow_id: 'structure_prediction', preview_sha256: 'b'.repeat(64) } },
        ]);

        // Blocked preview wire surfaces missing host asset blockers and refuses Start.
        posts = [];
        const wire: ProvisionPreview = JSON.parse(blockedPreviewWire);
        catalogData = [...baseCatalog(), wire.selection as CatalogProvisionSelection];
        client.setQueryData(['remote-provision-catalog'], catalogData);
        await renderPreloadOpen();
        await selectOption('Provision model', 'boltz2');
        vi.spyOn(api, 'post').mockResolvedValueOnce(ok(wire));
        await click('Preview artifact downloads');
        expect(container.textContent).toContain('host_asset_unavailable');
        expect(container.textContent).toContain('containers/boltz2.sif');
        expect(container.textContent).toContain('weights/boltz');
        expect(button('Start provision')!.disabled).toBe(true);
        await click('Start provision');
        expect(posts).toEqual([]);
    });

    it('enforces model vs image catalog boundaries, accepts supported preview scopes, and rejects unknown scopes', async () => {
        await renderPreloadOpen();
        await selectOption('Provision scope', 'model');
        const modelOptions = [...container.querySelectorAll<HTMLOptionElement>('[aria-label="Provision model"] option')].map(o => o.value);
        expect(modelOptions).toEqual(['', 'esmfold2', 'protenix']);
        expect(modelOptions).not.toContain('foldcp');
        expect(modelOptions).not.toContain('unsupported');

        await selectOption('Provision scope', 'image');
        await selectOption('Provision model', 'foldcp');
        expect(container.textContent).toContain('Container image only');
        expect(button('Preview artifact downloads')!.disabled).toBe(false);

        // Unknown preview scope is rejected before enabling Start.
        await selectOption('Provision scope', 'model');
        await selectOption('Provision model', 'protenix');
        vi.spyOn(api, 'post').mockResolvedValueOnce(ok({ ...makePreview({ kind: 'model', model_id: 'protenix' }), scope: 'cache_download_only' }));
        await click('Preview artifact downloads');
        expect(button('Start provision')!.disabled).toBe(true);
        expect(container.querySelector('[aria-label="Provision preview"]')).toBeNull();

        // Both download_only and managed_asset_activation scopes are accepted.
        for (const scope of ['download_only', 'managed_asset_activation'] as const) {
            posts = [];
            vi.spyOn(api, 'post').mockResolvedValueOnce(ok({ ...makePreview({ kind: 'model', model_id: 'protenix' }), scope }));
            await click('Preview artifact downloads');
            expect(button('Start provision')!.disabled).toBe(false);
            await click('Start provision', { twice: true });
            expect(posts).toEqual([
                { url: '/api/execution-targets/vast%3A123/provision', body: { kind: 'model', model_id: 'protenix', preview_sha256: 'b'.repeat(64) } },
            ]);
        }
    });

    it('discards late previews after selection, endpoint, or runtime-binding changes and requires explicit retry after API error', async () => {
        await renderPreloadOpen();
        await selectOption('Provision model', 'protenix');
        let finish!: (value: ReturnType<typeof ok>) => void;
        const post = vi.spyOn(api, 'post').mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
        await click('Preview artifact downloads');
        await selectOption('Provision model', 'esmfold2');
        await act(async () => { finish(ok(makePreview({ kind: 'model', model_id: 'protenix' }))); await settle(); });
        expect(button('Start provision')!.disabled).toBe(true);

        // Late preview after host_key_sha256 replacement is also discarded.
        post.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
        await click('Preview artifact downloads');
        target = { ...target, host_key_sha256: 'd'.repeat(64) };
        await renderPreloadOpen();
        await act(async () => { finish(ok(makePreview({ kind: 'model', model_id: 'esmfold2' }))); await settle(); });
        expect(container.querySelector('[aria-label="Provision preview"]')).toBeNull();

        // Preview and start API errors surface alerts and require explicit retry.
        await selectOption('Provision model', 'protenix');
        post.mockRejectedValueOnce({ isAxiosError: true, response: { data: { detail: 'Managed weights missing' } } });
        await click('Preview artifact downloads');
        expect(container.textContent).toContain('Managed weights missing');
        expect(button('Start provision')!.disabled).toBe(true);
        post.mockRestore();
        await click('Preview artifact downloads');
        const reject = vi.spyOn(api, 'post').mockRejectedValueOnce({ isAxiosError: true, response: { data: { detail: 'Source changed; preview again' } } });
        await click('Start provision', { twice: true });
        expect(reject).toHaveBeenCalledTimes(1);
        expect(container.textContent).toContain('Source changed; preview again');
        expect(button('Start provision')!.disabled).toBe(true);
    });

    it('binds compact runtime identity faithfully without invalidating on unused legacy manifest diffs', async () => {
        const request = { name: 'Draft', model_id: 'protenix', mode: 'predict', params: { sequence: 'ACDE', seeds: [7] } };
        target.capabilities = {
            critical_runtime_binding: { release_sha256: 'release', paths: { runner: '/first' }, environment: { BMS_CONTAINER_BACKEND: 'udocker' } },
            critical_runtime: { release_sha256: 'release', state: 'verified', artifacts: [] },
        };
        await renderNode(<WorkflowProvisionPanel target={target} workflowRequest={request} onChanged={changed} />);
        await click('Preview artifact downloads');
        expect(button('Start provision')!.disabled).toBe(false);

        target = {
            ...target,
            capabilities: {
                ...target.capabilities,
                critical_runtime: { release_sha256: 'release', state: 'verified', artifacts: [{ name: 'unused legacy manifest record' }] },
            },
        };
        await renderNode(<WorkflowProvisionPanel target={target} workflowRequest={request} onChanged={changed} />);
        expect(button('Start provision')!.disabled).toBe(false);

        target = {
            ...target,
            capabilities: {
                ...target.capabilities,
                critical_runtime_binding: { release_sha256: 'release-replaced', paths: { runner: '/replacement' }, environment: { BMS_CONTAINER_BACKEND: 'udocker' } },
            },
        };
        await renderNode(<WorkflowProvisionPanel target={target} workflowRequest={request} onChanged={changed} />);
        expect(button('Start provision')!.disabled).toBe(true);
        expect(posts).toHaveLength(1);
    });
});

// ---------------------------------------------------------------------------
// 2. Worker readiness, concurrency, cancellation, retry, and recovery fences
// ---------------------------------------------------------------------------
describe('provisioning lifecycle, concurrency, and recovery fences', () => {
    it('allows provisioning and saved-Job preloading alongside active scientific jobs and keeps occupied workers selectable', async () => {
        target = {
            ...target,
            active_job_ids: ['science-1', 'science-2'],
            job_progress: [{ operation_id: 'run', job_id: 'science-1', phase: 'running', artifact: null, message: 'Science running', updated_at: 'now' }],
            capabilities: { scheduling: { policy: 'vram_packing', new_work_ready: true } },
        };
        await renderPreloadOpen([{ id: 'saved', model_id: 'protenix' }]);
        expect(container.querySelector('[aria-label="Worker activity"]')?.textContent).toContain('Science running');
        expect(container.querySelector('[aria-label="Worker activity"]')?.textContent).toContain('Awaiting worker progress');

        await selectOption('Saved Job recipe', 'saved');
        await selectOption('Provision model', 'protenix');
        await click('Preview artifact downloads');

        let finishPreload!: (value: ReturnType<typeof ok>) => void;
        const post = vi.spyOn(api, 'post').mockImplementationOnce(() => new Promise(resolve => { finishPreload = resolve; }));
        await click('Preload selected worker', { twice: true });
        expect(post).toHaveBeenCalledTimes(1);
        expect(post).toHaveBeenCalledWith('/api/execution-targets/vast%3A123/preload', { job_id: 'saved' });
        expect(button('Start provision')!.disabled).toBe(true);
        expect(button('Preloading…')!.disabled).toBe(true);
        await act(async () => { finishPreload(ok(target)); await settle(); });
        expect(changed).toHaveBeenCalledTimes(1);
        expect(button('Start provision')!.disabled).toBe(false);

        // Concurrently occupied worker remains selectable in ExecutionTargetPicker.
        client.setQueryData(['execution-targets'], ok([target]));
        let selected: string | null = null;
        await renderNode(<ExecutionTargetPicker value={null} onChange={value => { selected = value; }} />);
        const workerBtn = button('Vast · Worker')!;
        expect(workerBtn.disabled).toBe(false);
        await act(async () => { workerBtn.click(); });
        expect(selected).toBe(target.id);
    });

    it('blocks provisioning on inactive, runtime-unready, or busy workers and fences saved preload during unresolved recovery', async () => {
        for (const patch of [
            { active: false },
            { state: 'unavailable' as const, active: true, last_error: 'Mount namespaces unavailable' },
            { preload: makePreload({ operation_id: 'op', job_id: 'job', phase: 'transferring' }) },
        ]) {
            target = makeTarget(patch);
            await renderPreloadOpen();
            await selectOption('Provision model', 'protenix');
            expect(button('Preview artifact downloads')!.disabled).toBe(true);
            expect(button('Start provision')!.disabled).toBe(true);
        }

        // Unresolved recovery_required fences saved-Job preloading.
        target = makeTarget({
            preload: makePreload({
                operation_id: 'owned',
                selection: { kind: 'workflow', workflow_request: { name: 'Draft', model_id: 'boltz2', mode: 'predict', params: { sequence: 'ACDE' } } },
                phase: 'recovery_blocked',
                recovery_required: true,
                message: 'Recovery pending',
            }),
        });
        await renderNode(<RemotePreloadPanel target={target} jobs={[{ id: 'saved', model_id: 'boltz2' }]} onChanged={changed} />);
        expect(container.querySelector<HTMLSelectElement>('[aria-label="Saved Job recipe"]')?.disabled).toBe(true);
        expect(button('Preloading…')!.disabled).toBe(true);
        expect(posts).toEqual([]);
    });

    it('encodes operation-bound cancel/recheck during recovery_blocked, retries cancelled operations only after fresh preview, and refreshes targets once', async () => {
        target.preload = makePreload({
            operation_id: 'op/1',
            selection: { kind: 'model', model_id: 'protenix' },
            phase: 'recovery_blocked',
            artifact: sampleArtifacts[0].name,
            message: 'Quiescence unknown',
            recovery_required: true,
            cancel_requested: true,
            sequence: 4,
            artifact_summary: { total_count: 1, verified_count: 0, total_bytes: 1234, verified_bytes: 0 },
        });
        await renderPreloadOpen();
        expect(button('Retry provision with fresh preview')!.disabled).toBe(true);
        await click('Recheck cancellation quiescence', { twice: true });
        expect(posts).toEqual([{ url: '/api/execution-targets/vast%3A123/provision/op%2F1/cancel', body: undefined }]);

        // Cancelled operation retries with a fresh preview digest and refreshes /api/execution-targets once.
        posts = [];
        window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, target.id);
        target = makeTarget({
            preload: makePreload({ operation_id: 'op/1', selection: { kind: 'model', model_id: 'protenix' }, phase: 'cancelled', message: 'Stopped' }),
        });
        const request = { name: 'Draft', model_id: 'boltz2', mode: 'predict', params: { sequence: 'ACDE' } };
        await renderNode(<ExecutionTargetPicker workflowRequest={request} />);
        const operation = container.querySelector('[aria-label="Provision operation"]')!;
        await click('Preview artifact downloads', { within: operation });
        const getSpy = vi.spyOn(api, 'get');
        await click('Retry provision with fresh preview');
        expect(getSpy.mock.calls.filter(([url]) => url === '/api/execution-targets')).toHaveLength(1);
        expect(posts.at(-1)).toEqual({
            url: '/api/execution-targets/vast%3A123/provision/op%2F1/retry',
            body: { kind: 'model', model_id: 'protenix', preview_sha256: 'b'.repeat(64) },
        });
    });

    it('keeps optional preparation closed on load/polling, retains form drafts, resets on backend change, and never triggers refresh on download settlement', async () => {
        const getSpy = vi.spyOn(api, 'get');
        const invalidateSpy = vi.spyOn(client, 'invalidateQueries');
        target = makeTarget({
            preload: makePreload({ operation_id: 'settle1', selection: { kind: 'model', model_id: 'protenix' }, artifact: sampleArtifacts[0].name, message: 'Downloading runtime' }),
            progress: { operation_id: 'run', job_id: 'job', phase: 'running', artifact: 'inputs/sample', message: 'Staging inputs', updated_at: '2026-09-20T23:56:14Z' },
        });

        await renderNode(<RemotePreloadPanel target={target} jobs={[]} onChanged={changed} />);
        const details = container.querySelector<HTMLDetailsElement>('[aria-label="Remote preload and activity"] > details')!;
        expect(details.open).toBe(false);
        expect(getSpy).not.toHaveBeenCalled();
        // Activity and preload progress stay visible outside the collapsed controls.
        expect(container.querySelector('[aria-label="Worker activity"]')?.textContent).toContain('Staging inputs');
        expect(container.querySelector('[aria-label="Preload progress"]')?.textContent).toContain('Downloading runtime');

        // Download settlement never triggers /runtime-inventory/refresh or spurious invalidations.
        target = { ...target, preload: { ...target.preload!, phase: 'source_download_ready' } };
        await renderNode(<RemotePreloadPanel target={target} jobs={[]} onChanged={changed} />);
        expect(container.textContent).toContain('Downloads complete');
        expect(invalidateSpy).not.toHaveBeenCalled();
        expect(posts).toEqual([]);

        // Scope choice survives observation updates and resets when container backend changes.
        await renderNode(<IndependentProvisionPanel target={target} onChanged={changed} />);
        await selectOption('Provision scope', 'image');
        target = { ...target, capabilities: { readiness: { free_bytes: 123 }, scheduling: { inventory_fresh: false } } };
        await renderNode(<IndependentProvisionPanel target={target} onChanged={changed} />);
        expect(container.querySelector<HTMLSelectElement>('[aria-label="Provision scope"]')!.value).toBe('image');
        target = { ...target, capabilities: { container_backend: 'udocker' } };
        await renderNode(<IndependentProvisionPanel target={target} onChanged={changed} />);
        expect(container.querySelector<HTMLSelectElement>('[aria-label="Provision scope"]')!.value).toBe('workflow');
    });

    it('surfaces catalog fetch failure with explicit retry and zero provision POSTs', async () => {
        const originalGet = api.get.bind(api);
        const getSpy = vi.spyOn(api, 'get').mockImplementation((url, config) =>
            String(url).endsWith('/catalog') ? Promise.reject(new Error('Catalog unavailable')) : originalGet(url, config),
        );
        await renderPreloadOpen();
        expect(container.textContent).toContain('Catalog unavailable');
        expect(button('Start provision')).toBeUndefined();
        getSpy.mockRestore();
        await click('Retry catalog');
        await selectOption('Provision model', 'protenix');
        expect(button('Preview artifact downloads')!.disabled).toBe(false);
        expect(posts).toEqual([]);
    });
});

// ---------------------------------------------------------------------------
// 3. Picker workflow binding, execution-policy invalidation, and De Novo forms
// ---------------------------------------------------------------------------
describe('picker workflow binding and De Novo preparation', () => {
    it('invalidates picker workflow preview on execution-policy and target changes, and fails closed when saved worker is unavailable', async () => {
        window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, target.id);
        const request = { name: 'Draft', model_id: 'boltz2', mode: 'predict', params: { sequence: 'ACDE' } };
        await renderNode(
            <>
                <ExecutionTargetPicker workflowRequest={request} />
                <ExecutionPolicyControl />
            </>,
        );
        await click('Preview artifact downloads');
        expect(button('Start provision')!.disabled).toBe(false);

        await selectOption('Successful remote results', 'automatic');
        expect(button('Start provision')!.disabled).toBe(true);
        await click('Preview artifact downloads');
        expect(posts.at(-1)?.body).toMatchObject({ workflow_request: { execution_policy: { remote_result_policy: 'automatic' } } });

        await click('Local');
        expect(container.querySelector('[aria-label="Provision preview"]')).toBeNull();
        await click('Vast · Worker');
        expect(button('Start provision')!.disabled).toBe(true);

        // Unavailable saved worker preserves sessionStorage without falling back to Local.
        client.setQueryData(['execution-targets'], ok([]));
        await renderNode(<ExecutionTargetPicker preloadSelection={DE_NOVO_PRELOAD_SELECTION} workflowRequest={null} />);
        expect(container.textContent).toContain(target.id);
        expect(button('Local')!.getAttribute('aria-pressed')).toBe('false');
        expect(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBe(target.id);
        expect(container.querySelector('[aria-label="Independent dependency preparation"]')).toBeNull();
    });

    it('prepares incomplete De Novo drafts via family pack, keeps exact unsaved request parity through launch approval, and targets telemetry worker in global panel', async () => {
        const other = makeTarget({ id: 'vast:456', provider_instance_id: '456', name: 'Other' });
        window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, target.id);
        vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, json: async () => ({ structures: [], cached: [] }) })));
        const baseAdapter = api.defaults.adapter!;
        api.defaults.adapter = async config => {
            const url = String(config.url);
            if (config.method === 'get') {
                if (url === '/api/execution-targets') return ok([target, other], config);
                if (url === '/api/shape-blueprint/settings') return ok(shapeSettingsFixture, config);
                if (url.endsWith('/geometries')) return ok({ geometries: [] }, config);
                if (url.includes('/sequence-settings/')) return ok({ engine: 'proteinmpnn', initial_values: {}, contextual_defaults: {}, params: [] }, config);
                if (url.includes('/system')) return ok({ gpus: [], gpu_error: null }, config);
            }
            return baseAdapter(config);
        };

        // 1) Incomplete draft prepares De Novo family pack without mutating draft or requiring a valid launch request.
        for (const [generator, design_task] of [['disco', 'unconditional'], ['laproteina', 'motif_scaffolding']] as const) {
            posts = [];
            const onDraftChange = vi.fn();
            await renderNode(
                <ProteinModificationTemplate
                    key={`incomplete-${generator}-${design_task}`}
                    onBack={() => {}}
                    onDraftChange={onDraftChange}
                    initialValues={{ generator, design_task, job_name: design_task === 'unconditional' ? '' : 'Incomplete draft' }}
                />,
            );
            expect(container.querySelector('[aria-label="Unsaved workflow provisioning"]')).toBeNull();
            const familyPanel = container.querySelector('[aria-label="Independent dependency preparation"]')!;
            const draftBefore = JSON.stringify(onDraftChange.mock.lastCall?.[0]);
            await click('Preview artifact downloads', { within: familyPanel });
            await click('Start provision', { within: familyPanel });
            expect(posts).toEqual([
                { url: '/api/execution-targets/vast%3A123/provision/preview', body: DE_NOVO_PRELOAD_SELECTION },
                { url: '/api/execution-targets/vast%3A123/provision', body: { ...DE_NOVO_PRELOAD_SELECTION, preview_sha256: 'b'.repeat(64) } },
            ]);
            expect(JSON.stringify(onDraftChange.mock.lastCall?.[0])).toBe(draftBefore);
        }

        // 2) Complete draft previews the exact unsaved request, invalidates edits, and submits the exact approved payload.
        posts = [];
        await renderNode(<ProteinModificationTemplate key="complete-disco" onBack={() => {}} initialValues={{ generator: 'disco', target_lengths: '100' }} />);
        const exactPanel = () => container.querySelector('[aria-label="Unsaved workflow provisioning"]')!;
        await click('Preview artifact downloads', { within: exactPanel() });
        expect(posts[0].body.workflow_request).toMatchObject({ model_id: 'protein_modification_experimental', mode: 'de_novo_design', params: { generator: 'disco', target_lengths: '100' } });

        const lengthInput = [...container.querySelectorAll('label')].find(l => l.textContent?.startsWith('Target lengths'))!.querySelector('input')!;
        await act(async () => {
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(lengthInput, '120');
            lengthInput.dispatchEvent(new Event('input', { bubbles: true }));
            await settle();
        });
        expect(button('Start provision', exactPanel())!.disabled).toBe(true);
        await click('Preview artifact downloads', { within: exactPanel() });
        const approvedRequest = posts.at(-1)!.body.workflow_request;
        expect(approvedRequest).toMatchObject({ params: { target_lengths: '120' } });

        await click('Generate candidates');
        for (let attempt = 0; attempt < 50 && !button('Approve and submit', document); attempt++) {
            await act(async () => { await settle(); });
        }
        await click('Approve and submit', { within: document });
        expect(posts.find(post => post.url === '/api/jobs')?.body).toEqual({ ...approvedRequest, execution_plan_approval: 'd'.repeat(64) });

        // 3) Global Dashboard De Novo pack targets the telemetry target prop, not sessionStorage.
        posts = [];
        window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, other.id);
        await renderPreloadOpen();
        await selectOption('Preparation workflow', 'protein_modification_experimental');
        await click('Prepare entire workflow');
        expect(posts).toEqual([
            { url: '/api/execution-targets/vast%3A123/provision/preview', body: DE_NOVO_PRELOAD_SELECTION },
            { url: '/api/execution-targets/vast%3A123/provision', body: { ...DE_NOVO_PRELOAD_SELECTION, preview_sha256: 'b'.repeat(64) } },
        ]);
        expect(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY)).toBe(other.id);
    });
});

// ---------------------------------------------------------------------------
// 4. Compact artifact pagination & lazy evidence loading
// ---------------------------------------------------------------------------
describe('compact artifact pagination', () => {
    it('renders compact counts without detail GETs, pages 100 rows at a time, handles errors/empty pages, and discards late replies on switch', async () => {
        let failOffset: number | undefined;
        let empty = false;
        let delayed: (() => Promise<ReturnType<typeof ok>>) | undefined;
        const page = (offset: number, operationId: string): ArtifactPage<PreloadArtifactReceipt> => {
            const total = empty ? 0 : 205;
            return {
                items: Array.from({ length: Math.min(100, Math.max(0, total - offset)) }, (_, i) => ({
                    name: `${operationId}/file-${offset + i}`,
                    sha256: 'd'.repeat(64),
                    size_bytes: 10,
                    state: 'verified',
                })),
                total_count: total,
                offset,
                limit: 100,
                operation_id: operationId,
                sequence: 4,
            };
        };

        target = makeTarget({
            preload: makePreload({
                operation_id: 'op/1',
                job_id: 'recipe',
                message: 'Downloading',
                sequence: 4,
                artifact_summary: { total_count: 205, verified_count: 137, total_bytes: 9000, verified_bytes: 6000 },
                cached_artifact_count: 137,
            }),
            artifact_inventory: {
                operation_id: 'receipt',
                selection: { kind: 'model', model_id: 'protenix' },
                observed_at: 'now',
                artifact_count: 89115,
                state: 'download_verified',
                scope: 'last_independent_provision',
                scientific_ready: false,
            },
        });
        api.defaults.adapter = async config => {
            const url = String(config.url);
            gets.push({ url, params: (config.params ?? {}) as Record<string, unknown> });
            if (url.endsWith('/artifacts')) {
                if (delayed) return delayed();
                const offset = Number(config.params.offset);
                if (offset === failOffset) throw new Error('Artifact page unavailable');
                const opId = url.includes('/artifact-inventory/') ? target.artifact_inventory!.operation_id : target.preload!.operation_id;
                return ok(page(offset, opId), config);
            }
            return ok(url.endsWith('/catalog') || url === '/api/models' || url === '/api/templates' ? [] : null, config);
        };

        const artifactGets = () => gets.filter(g => g.url.endsWith('/artifacts'));
        await renderNode(<RemotePreloadPanel target={target} jobs={[{ id: 'recipe', model_id: 'protenix' }]} onChanged={changed} />);
        expect(container.textContent).toContain('137 of 205 artifacts complete or cached');
        expect(artifactGets()).toEqual([]);
        expect(container.querySelectorAll('li')).toHaveLength(0);

        // Expand fetches page 0 (100 rows); Next replaces rather than accumulates; page error offers Retry.
        await disclose('Artifact progress');
        expect(artifactGets()).toEqual([{ url: '/api/execution-targets/vast%3A123/preload/op%2F1/artifacts', params: { collection: 'progress', offset: 0, limit: 100 } }]);
        expect(container.querySelectorAll('li')).toHaveLength(100);

        failOffset = 100;
        await click('Next artifacts');
        expect(container.querySelector('[role="alert"]')?.textContent).toContain('Artifact page unavailable');
        expect(container.querySelectorAll('li')).toHaveLength(0);
        failOffset = undefined;
        await click('Retry artifact details');
        expect(container.querySelectorAll('li')).toHaveLength(100);
        expect(container.textContent).not.toContain('op/1/file-0');
        await click('Next artifacts');
        expect(container.querySelectorAll('li')).toHaveLength(5);

        // Empty cached page renders truthful empty message.
        empty = true;
        await disclose('Cached preload artifacts');
        expect(artifactGets().at(-1)?.params).toEqual({ collection: 'cached', offset: 0, limit: 100 });
        expect(container.textContent).toContain('No artifacts reported.');

        // Late detail page from old operation is discarded after operation switch.
        empty = false;
        let finish!: (value: ReturnType<typeof ok>) => void;
        delayed = () => new Promise(resolve => { finish = resolve; });
        await disclose('Artifact progress'); // close
        await disclose('Artifact progress'); // reopen triggers delayed fetch
        target = { ...target, preload: { ...target.preload!, operation_id: 'new-op' } };
        await renderNode(<RemotePreloadPanel target={target} jobs={[{ id: 'recipe', model_id: 'protenix' }]} onChanged={changed} />);
        delayed = undefined;
        await act(async () => { finish(ok(page(0, 'op/1'))); await settle(); });
        expect(container.querySelectorAll('li')).toHaveLength(0);

        // Large 89,115 compact inventory renders directly without detail GETs until explicitly opened.
        gets = [];
        await renderNode(<IndependentProvisionPanel target={target} onChanged={changed} />);
        expect(container.textContent).toContain('89,115');
        expect(artifactGets()).toEqual([]);
        await disclose('What is already on this worker');
        expect(artifactGets()).toEqual([]);
        await disclose('Cache artifacts');
        expect(artifactGets()).toEqual([{ url: '/api/execution-targets/vast%3A123/artifact-inventory/artifacts', params: { offset: 0, limit: 100 } }]);
        expect(container.querySelectorAll('li')).toHaveLength(100);
    });
});

// ---------------------------------------------------------------------------
// 5. Managed runtime inventory: evidence boundaries, refresh, and abort safety
// ---------------------------------------------------------------------------
describe('ManagedRuntimeInventoryPanel', () => {
    let saved: ManagedRuntimeInventory | null;
    let invRequests: Array<{ method?: string; url?: string; data: unknown }>;

    const setupInventoryAdapter = () => {
        saved = makeObservation();
        invRequests = [];
        api.defaults.adapter = async config => {
            invRequests.push({ method: config.method, url: config.url, data: config.data });
            if (config.url?.endsWith('/runtime-inventory/artifacts')) {
                const release = saved!.releases.find(r => r.release_sha256 === config.params.release_sha256)!;
                return ok({
                    observation_id: config.params.observation_id,
                    release_sha256: release.release_sha256,
                    offset: config.params.offset,
                    limit: 100,
                    total: release.artifacts.length,
                    artifacts: release.artifacts.slice(config.params.offset, config.params.offset + 100),
                }, config);
            }
            if (config.url?.includes('/runtime-inventory/')) {
                return ok(
                    saved && {
                        ...saved,
                        observation_id: 'observation-1',
                        releases: saved.releases.map(({ artifacts, ...release }) => ({ ...release, artifact_count: artifacts.length })),
                    },
                    config,
                );
            }
            return ok([], config);
        };
    };

    const renderInventory = async () => {
        await renderNode(<ManagedRuntimeInventoryPanel target={target} />);
        await act(async () => { await settle(); });
    };

    const openReleaseFiles = async (label = 'model protenix installed artifacts') => {
        const summary = [...container.querySelectorAll('summary')].find(item => item.textContent?.startsWith(label))!;
        if (!(summary.parentElement as HTMLDetailsElement).open) {
            await act(async () => { summary.click(); await settle(); });
            await act(async () => { await settle(); });
        }
    };

    it('reads saved summary without POST, enforces critical/native/scientific readiness boundaries, and rejects invalid scopes', async () => {
        setupInventoryAdapter();
        saved!.critical_runtime_ready = true;
        saved!.releases[0].native_readiness = {
            state: 'unverified',
            scope: 'native_runtime_preflight_only',
            authority: 'test-native-authority',
            blockers: [],
            missing_authorities: ['complete_selected_model_native_probe_coverage'],
            probe: {
                authority: 'scripts/check_rfantibody_runtime.py:run_preflight',
                outcome: 'passed',
                gpu_id: 0,
                observed_at: saved!.observed_at,
                release_sha256: 'a'.repeat(64),
                image_sha256: 'd'.repeat(64),
                script_sha256: 'e'.repeat(64),
                source_revision: 'b'.repeat(40),
                source_tree: 'c'.repeat(40),
                boot_id: saved!.boot_id,
            },
        };
        saved!.releases.push({
            selection: { kind: 'critical_runtime', model_id: 'worker' },
            release_sha256: '1'.repeat(64),
            source_revision: '2'.repeat(40),
            source_tree: '3'.repeat(40),
            state: 'verified',
            artifacts: [],
            critical: { compatible: true, requirements: { os: 'Linux' }, observed: { os: 'Linux' } },
        });
        await renderInventory();

        expect(invRequests).toEqual([{ method: 'get', url: '/api/execution-targets/vast%3A123/runtime-inventory/summary', data: undefined }]);
        expect(container.textContent).toContain('Critical runtime ready: true');
        expect(container.textContent).toContain('Scientific ready: false');
        expect(container.textContent).toContain('Last recorded native preflight: passed · GPU 0');
        expect(container.textContent).toContain('os: required Linux · observed Linux');

        // Stale observation never promotes critical readiness.
        saved = { ...saved!, state: 'stale' };
        await act(async () => { await client.invalidateQueries(); await settle(); });
        expect(container.textContent).toContain('Critical runtime ready: unknown (no fresh evidence)');
        expect(invRequests.every(r => r.method === 'get')).toBe(true);

        // Observations claiming scientific_ready: true are rejected.
        saved = { ...makeObservation(), scientific_ready: true };
        await act(async () => { await client.invalidateQueries(); await settle(); });
        expect(container.textContent).toContain('Unsupported managed inventory observation');
        expect(container.querySelector('[aria-label="Managed releases"]')).toBeNull();
    });

    it('sends single-flight summary refresh POST, retains prior evidence on error, fences late refreshes across endpoint change, and respects busy/recovery gates', async () => {
        setupInventoryAdapter();
        saved!.state = 'stale';
        await renderInventory();
        await openReleaseFiles();

        // Refresh error retains prior evidence without promoting freshness.
        const postSpy = vi.spyOn(api, 'post').mockRejectedValueOnce({ isAxiosError: true, response: { data: { detail: 'Worker observation failed' } } });
        await click('Refresh installed observation');
        expect(postSpy).toHaveBeenCalledTimes(1);
        expect(container.textContent).toContain('Worker observation failed');
        expect(container.textContent).toContain('Stale observation');
        expect(container.textContent).toContain('weights/model.pt');

        // Double-clicked refresh sends one bodyless POST with summary: true.
        let finishRefresh!: (value: ReturnType<typeof ok>) => void;
        postSpy.mockImplementationOnce(() => new Promise(resolve => { finishRefresh = resolve; }));
        await click('Refresh installed observation', { twice: true });
        expect(postSpy).toHaveBeenCalledTimes(2);
        expect(postSpy.mock.calls[1][2]).toEqual({ params: { summary: true } });
        expect(button('Observing installed assets…')!.disabled).toBe(true);

        // Endpoint replacement clears old view and discards late refresh reply.
        saved = null;
        target = { ...target, host: 'replacement' };
        await renderInventory();
        const staleObs = makeObservation();
        await act(async () => {
            finishRefresh(ok({
                ...staleObs,
                observation_id: 'stale-observation',
                releases: staleObs.releases.map(({ artifacts, ...release }) => ({ ...release, artifact_count: artifacts.length })),
            }));
            await settle();
        });
        expect(container.textContent).not.toContain('weights/model.pt');
        expect(container.textContent).toContain('No saved managed observation');

        // Refresh stays disabled during active claims or unresolved recovery_required.
        saved = makeObservation();
        target = makeTarget({ active_job_ids: ['one'], progress: null });
        await renderInventory();
        expect(button('Refresh installed observation')!.disabled).toBe(true);
        target = makeTarget({
            active_job_ids: [],
            preload: makePreload({
                operation_id: 'recovering',
                selection: { kind: 'model', model_id: 'boltz2' },
                phase: 'recovery_blocked',
                recovery_required: true,
                message: 'Transport quiescence unknown',
            }),
        });
        await renderInventory();
        expect(button('Refresh installed observation')!.disabled).toBe(true);
    });

    it('gates summary GET behind open disclosures, keeps stable reads across progress ticks, paginates large releases, and aborts in-flight reads on collapse/observation change', async () => {
        setupInventoryAdapter();
        saved!.releases[0].artifacts = Array.from({ length: 250 }, (_, i) => ({
            name: `support-python/file-${i}.py`,
            size_bytes: 123,
            sha256: 'd'.repeat(64),
            state: 'verified' as const,
        }));
        const summaryReads = () => invRequests.filter(r => r.url?.endsWith('/runtime-inventory/summary')).length;

        // Zero collapsed summary GETs across non-terminal progress updates; terminal transition re-reads.
        target = makeTarget({ preload: makePreload({ operation_id: 'op-prog', phase: 'checking', message: 'Planning' }) });
        await renderNode(<IndependentProvisionPanel target={target} onChanged={changed} />);
        expect(summaryReads()).toBe(0);
        await disclose('What is already on this worker');
        expect(summaryReads()).toBe(1);
        for (let n = 0; n < 3; n++) {
            target = {
                ...target,
                preload: { ...target.preload!, phase: n % 2 === 0 ? 'transferring' : 'verifying', sequence: n, updated_at: `2026-09-30T12:00:0${n}` },
            };
            await renderNode(<IndependentProvisionPanel target={target} onChanged={changed} />);
        }
        expect(summaryReads()).toBe(1);
        target = { ...target, preload: { ...target.preload!, phase: 'source_download_ready' } };
        await renderNode(<IndependentProvisionPanel target={target} onChanged={changed} />);
        await act(async () => { await settle(); });
        expect(summaryReads()).toBe(2);

        // Artifact pagination replaces 100 rows per page and aborts in-flight page on collapse or observation change.
        await openReleaseFiles();
        expect(container.querySelectorAll('[role="region"] li')).toHaveLength(100);
        expect(container.textContent).toContain('support-python/file-99.py');

        let finishPage!: (value: ReturnType<typeof ok>) => void;
        let pageSignal!: AbortSignal;
        const originalGet = api.get.bind(api);
        const getSpy = vi.spyOn(api, 'get').mockImplementationOnce((_url, config) => {
            pageSignal = config!.signal as AbortSignal;
            return new Promise(resolve => { finishPage = resolve; });
        });
        await click('Next');
        const summary = [...container.querySelectorAll('summary')].find(s => s.textContent?.startsWith('model protenix installed artifacts'))!;
        await act(async () => { summary.click(); await settle(); });
        expect(pageSignal.aborted).toBe(true);
        await act(async () => {
            finishPage(ok({
                observation_id: 'observation-1',
                release_sha256: 'a'.repeat(64),
                offset: 100,
                limit: 100,
                total: 250,
                artifacts: [{ name: 'late-hidden-row', size_bytes: 1, sha256: 'd'.repeat(64), state: 'verified' }],
            }));
            await settle();
        });
        expect(container.textContent).not.toContain('late-hidden-row');

        // Page error recovers on explicit reload.
        getSpy.mockRejectedValueOnce(new Error('Page unavailable'));
        await openReleaseFiles();
        expect(container.textContent).toContain('Page unavailable');
        getSpy.mockImplementation(originalGet);
        await click('Reload installed artifacts');
        expect(container.textContent).toContain('support-python/file-0.py');
    });
});
