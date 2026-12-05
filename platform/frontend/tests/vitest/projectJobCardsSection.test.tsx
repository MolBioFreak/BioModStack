import React, { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ProjectHubPage } from '../../src/components/project-manager/ProjectHubPage';
import { ProjectJobCardsSection } from '../../src/components/project-manager/ProjectJobCardsSection';
import { SaveJobToProjectDialog } from '../../src/components/project-manager/SaveJobToProjectDialog';
import { JobDetailPage } from '../../src/components/JobDetailPage';
import { JobQueueTable } from '../../src/components/dashboard/JobQueueTable';
import * as pm from '../../src/lib/projectManager';
import * as cardsApi from '../../src/lib/api/projectJobCards';
import * as jobsApi from '../../src/lib/api/jobs';
import type {
    DispatchPreviewResponse,
    ProjectJobCard,
    ProjectJobCardsListResponse,
} from '../../src/lib/api/projectJobCards';
import type { Job } from '../../src/lib/api/typesJobs';

vi.mock('../../src/lib/projectManager', async () => {
    const actual = await vi.importActual<typeof import('../../src/lib/projectManager')>('../../src/lib/projectManager');
    return {
        ...actual,
        getProjectHub: vi.fn(),
        getProject: vi.fn(),
        listProjects: vi.fn(),
        listDomainAdapters: vi.fn().mockResolvedValue({ adapters: [] }),
        listGlobalExperiments: vi.fn().mockResolvedValue([]),
    };
});

vi.mock('../../src/lib/api/projectJobCards', async () => {
    const actual = await vi.importActual<typeof import('../../src/lib/api/projectJobCards')>('../../src/lib/api/projectJobCards');
    return {
        ...actual,
        listProjectJobCards: vi.fn(),
        createProjectJobCard: vi.fn(),
        updateProjectJobCard: vi.fn(),
        reorderProjectJobCards: vi.fn(),
        deleteProjectJobCard: vi.fn(),
        importProjectWorkflowSetups: vi.fn(),
        previewProjectJobCardsDispatch: vi.fn(),
        dispatchProjectJobCards: vi.fn(),
        unqueueProjectJobCard: vi.fn(),
        saveJobAsProjectCard: vi.fn(),
    };
});

vi.mock('../../src/lib/api/jobs', async () => {
    const actual = await vi.importActual<typeof import('../../src/lib/api/jobs')>('../../src/lib/api/jobs');
    return {
        ...actual,
        fetchJobById: vi.fn(),
        cancelJob: vi.fn(),
    };
});

let container: HTMLDivElement;
let root: Root;
let renderNonce = 0;

async function flush() {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
    });
}

async function waitUntil(assertion: () => void) {
    for (let i = 0; i < 40; i += 1) {
        try {
            assertion();
            return;
        } catch {
            await flush();
        }
    }
    assertion();
}

function findButton(pattern: RegExp | string, scope: ParentNode = container): HTMLButtonElement | null {
    const buttons = Array.from(scope.querySelectorAll('button'));
    return (
        buttons.find((btn) => {
            const text = (btn.textContent ?? '').trim();
            return typeof pattern === 'string' ? text === pattern : pattern.test(text);
        }) ?? null
    );
}

function findButtonStartingWith(prefix: string, scope: ParentNode = container): HTMLButtonElement | null {
    const buttons = Array.from(scope.querySelectorAll('button'));
    return buttons.find((btn) => (btn.textContent ?? '').trim().startsWith(prefix)) ?? null;
}

function findLink(pattern: RegExp | string, scope: ParentNode = container): HTMLAnchorElement | null {
    const links = Array.from(scope.querySelectorAll('a'));
    return (
        links.find((link) => {
            const text = (link.textContent ?? '').trim();
            return typeof pattern === 'string' ? text === pattern : pattern.test(text);
        }) ?? null
    );
}

function setInputValue(input: HTMLInputElement, value: string) {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    setter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
}

function setSelectValue(select: HTMLSelectElement, value: string) {
    const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')?.set;
    setter?.call(select, value);
    select.dispatchEvent(new Event('change', { bubbles: true }));
}

async function renderNode(node: React.ReactElement, initialEntries: string[] = ['/']) {
    renderNonce += 1;
    const nonce = renderNonce;
    const client = new QueryClient({
        defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
    });
    await act(async () => {
        root.render(
            <QueryClientProvider key={`qc-${nonce}`} client={client}>
                <MemoryRouter key={`mr-${nonce}`} initialEntries={initialEntries}>
                    {node}
                </MemoryRouter>
            </QueryClientProvider>,
        );
    });
}

function makeCard(overrides: Partial<ProjectJobCard> = {}): ProjectJobCard {
    return {
        id: 'card-1',
        project_id: 'proj-1',
        experiment_id: null,
        name: 'Myo5 Protenix Run 1',
        description: null,
        card_state: 'staged',
        effective_state: 'staged',
        last_run_status: null,
        can_unqueue: false,
        is_ready: true,
        payload_kind: 'core_job',
        model_id: 'protenix',
        mode: 'complex',
        native_route: '/submit?template=structure_prediction&pred_method=protenix',
        editor_state: {},
        submission_payload: {},
        settings_summary: [
            { key: 'chains', label: 'Chains', value: 'A: Myo5, B: CaM' },
            { key: 'samples', label: 'Samples', value: '5 seeds' },
        ],
        execution_target_id: null,
        execution_policy: { remote_result_policy: 'manual' },
        pinned_gpu: null,
        queue_position: 0,
        source_template_id: null,
        source_job_id: null,
        source_setup_context_id: null,
        active_job_id: null,
        active_job: null,
        run_history_job_ids: [],
        created_at: '2026-12-01T00:00:00Z',
        updated_at: '2026-12-04T00:00:00Z',
        ...overrides,
    };
}

function makeListResponse(overrides: Partial<ProjectJobCardsListResponse> = {}): ProjectJobCardsListResponse {
    return {
        project_id: 'proj-1',
        cards: [],
        type_groups: [],
        targets: {
            local_gpus: [{ index: 0, name: 'RTX 5090', memory_total_mb: 32768 }],
            remote_targets: [
                {
                    id: 'remote-h100',
                    label: 'RunPod H100',
                    provider: 'runpod',
                    gpu_name: 'H100 80GB',
                    gpu_count: 1,
                    ready: true,
                    phase: 'ready',
                },
                {
                    id: 'remote-booting',
                    label: 'Booting Worker',
                    provider: 'runpod',
                    gpu_name: 'A100',
                    gpu_count: 1,
                    ready: false,
                    phase: 'starting',
                },
            ],
        },
        unimported_setups: [],
        ...overrides,
    };
}

function makeHubResponse(overrides: {
    has_in_silico?: boolean;
    project_scope?: 'global' | 'ngs_molbio_local';
} = {}): pm.ProjectHubResponse {
    return {
        capabilities: {
            has_in_silico: overrides.has_in_silico ?? true,
            has_molbio: true,
            has_ngs_ont: true,
            has_stats: false,
        },
        project: {
            id: 'proj-1',
            name: 'Zebrafish Myo5',
            description: 'Structure predictions',
            lifecycle_state: 'active',
            project_scope: overrides.project_scope ?? 'global',
            created_at: '2026-11-01T00:00:00Z',
            updated_at: '2026-12-04T00:00:00Z',
            experiments: [{ id: 'exp-1', name: 'Round 1', status: 'active', item_count: 0 }],
            linked_local_projects: [],
        },
        counts: { in_silico: 0, molecular_sequences: 0, molecular_operations: 0, ngs_ont: 0, alignments: 0 },
        sections: { in_silico: [], molecular_sequences: [], molecular_operations: [], ngs_ont_and_alignments: [] },
    };
}

function makeJob(overrides: Partial<Job> = {}): Job {
    return {
        id: 'job-100',
        name: 'KRAS Binder Run',
        status: 'completed',
        model_id: 'protenix',
        mode: 'complex',
        params: {},
        created_at: '2026-12-04T12:00:00Z',
        design_count: 5,
        output_dir: '/tmp/job-100',
        parent_job_id: null,
        ...overrides,
    };
}

describe('ProjectJobCardsSection & SaveJobToProjectDialog', () => {
    beforeEach(() => {
        vi.clearAllMocks();
        if (typeof window.matchMedia !== 'function') {
            Object.defineProperty(window, 'matchMedia', {
                writable: true,
                value: vi.fn().mockImplementation((query: string) => ({
                    matches: false,
                    media: query,
                    onchange: null,
                    addListener: vi.fn(),
                    removeListener: vi.fn(),
                    addEventListener: vi.fn(),
                    removeEventListener: vi.fn(),
                    dispatchEvent: vi.fn(),
                })),
            });
        }
        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
    });

    afterEach(async () => {
        await act(async () => {
            root.unmount();
        });
        container.remove();
    });

    it('capability-gates ProjectJobCardsSection in ProjectHubPage (hidden when has_in_silico=false or ngs_molbio_local)', async () => {
        vi.mocked(pm.getProjectHub).mockResolvedValue(makeHubResponse({ has_in_silico: false, project_scope: 'global' }));
        await renderNode(<ProjectHubPage projectId="proj-1" />);
        await waitUntil(() => expect(container.textContent).toContain('Zebrafish Myo5'));
        expect(container.textContent).not.toContain('Job Cards & Queue');
        expect(cardsApi.listProjectJobCards).not.toHaveBeenCalled();

        vi.clearAllMocks();
        vi.mocked(pm.getProjectHub).mockResolvedValue(makeHubResponse({ has_in_silico: true, project_scope: 'ngs_molbio_local' }));
        await renderNode(<ProjectHubPage projectId="proj-local" />);
        await waitUntil(() => expect(container.textContent).toContain('Zebrafish Myo5'));
        expect(container.textContent).not.toContain('Job Cards & Queue');
        expect(cardsApi.listProjectJobCards).not.toHaveBeenCalled();

        vi.clearAllMocks();
        vi.mocked(pm.getProjectHub).mockResolvedValue(makeHubResponse({ has_in_silico: true, project_scope: 'global' }));
        vi.mocked(cardsApi.listProjectJobCards).mockResolvedValue(makeListResponse({ cards: [makeCard()] }));
        await renderNode(<ProjectHubPage projectId="proj-1" />);
        await waitUntil(() => expect(container.textContent).toContain('Myo5 Protenix Run 1'));
        expect(container.textContent).toContain('Job Cards & Queue');
    });

    it('starts collapsed when empty and expanded when cards or unimported setups exist; imports saved setups', async () => {
        vi.mocked(cardsApi.listProjectJobCards).mockResolvedValue(makeListResponse());
        await renderNode(<ProjectJobCardsSection projectId="proj-1" />);
        await waitUntil(() => expect(cardsApi.listProjectJobCards).toHaveBeenCalledTimes(1));
        const toggleBtn = container.querySelector('#section-job-cards-heading') as HTMLButtonElement;
        expect(toggleBtn.getAttribute('aria-expanded')).toBe('false');
        const newCardLink = findLink('+ New Job Card');
        expect(newCardLink?.getAttribute('href')).toBe('/submit?project_id=proj-1&new_card=1');

        vi.mocked(cardsApi.listProjectJobCards).mockResolvedValue(
            makeListResponse({
                unimported_setups: [
                    {
                        setup_context_id: 'sc-1',
                        label: 'Myo5 Ba',
                        capability_id: 'structure_prediction',
                        updated_at: '2026-12-01T00:00:00Z',
                    },
                    {
                        setup_context_id: 'sc-2',
                        label: 'Myo5 Bb',
                        capability_id: 'structure_prediction',
                        updated_at: '2026-12-02T00:00:00Z',
                    },
                ],
            }),
        );
        vi.mocked(cardsApi.importProjectWorkflowSetups).mockResolvedValue({
            project_id: 'proj-2',
            imported_count: 2,
            skipped_count: 0,
            cards: [],
        });

        await renderNode(<ProjectJobCardsSection projectId="proj-2" />);
        await waitUntil(() => expect(container.textContent).toContain('Import 2 saved setups'));
        const expandedToggle = container.querySelector('#section-job-cards-heading') as HTMLButtonElement;
        expect(expandedToggle.getAttribute('aria-expanded')).toBe('true');

        const importBtn = findButton('Import 2 saved setups')!;
        await act(async () => {
            importBtn.click();
        });
        await waitUntil(() => expect(cardsApi.importProjectWorkflowSetups).toHaveBeenCalledWith('proj-2', {}));
    });

    it('renders filter tabs, enforces NO blind Run All button, and verifies Edit native /submit href and card actions', async () => {
        const stagedCard = makeCard({
            id: 'c-staged',
            name: 'Staged Protenix',
            card_state: 'staged',
            effective_state: 'staged',
            queue_position: 0,
            native_route: '/submit?template=structure_prediction&pred_method=protenix',
        });
        const draftCard = makeCard({
            id: 'c-draft',
            name: 'Draft Boltz',
            card_state: 'draft',
            effective_state: 'draft',
            model_id: 'boltz2',
            mode: 'predict',
            queue_position: null,
            native_route: '/submit?template=structure_prediction&pred_method=boltz',
        });
        const activeCard = makeCard({
            id: 'c-active',
            name: 'Active Queued MD',
            card_state: 'staged',
            effective_state: 'queued',
            can_unqueue: true,
            model_id: 'molecular_dynamics',
            mode: 'simulate',
            payload_kind: 'md_intent',
            native_route: '/submit?template=molecular_dynamics',
            active_job_id: 'job-md-1',
            active_job: {
                id: 'job-md-1',
                name: 'Active Queued MD',
                status: 'queued',
                queue_status: 'queued',
                remote_state: null,
                paused: false,
                assigned_gpu: null,
                execution_target_id: null,
                created_at: '2026-12-04T00:00:00Z',
                started_at: null,
                completed_at: null,
                error_message: null,
                open_href: '/designs/job-md-1',
            },
        });
        const templateCard = makeCard({
            id: 'c-tmpl',
            name: 'Binder Baseline (Template)',
            card_state: 'template',
            effective_state: 'template',
            model_id: 'bindcraft2',
            mode: 'design',
            queue_position: null,
            native_route: '/submit?template=binder_design',
        });

        vi.mocked(cardsApi.listProjectJobCards).mockResolvedValue(
            makeListResponse({
                cards: [stagedCard, draftCard, activeCard, templateCard],
                type_groups: [
                    { model_id: 'protenix', mode: 'complex', label: 'protenix', staged_count: 1, total_count: 1 },
                ],
            }),
        );
        vi.mocked(cardsApi.createProjectJobCard).mockResolvedValue(
            makeCard({ id: 'c-clone', name: 'Binder Baseline', card_state: 'draft', effective_state: 'draft' }),
        );

        await renderNode(<ProjectJobCardsSection projectId="proj-1" />);
        await waitUntil(() => expect(container.textContent).toContain('Staged Protenix'));

        const allButtonTexts = Array.from(container.querySelectorAll('button')).map((b) =>
            (b.textContent ?? '').trim().toLowerCase(),
        );
        expect(allButtonTexts.some((t) => t.includes('run all'))).toBe(false);

        const stagedArticle = container.querySelector('article[data-card-id="c-staged"]')!;
        const editLink = findLink('Edit', stagedArticle);
        expect(editLink?.getAttribute('href')).toBe(
            '/submit?template=structure_prediction&pred_method=protenix&project_id=proj-1&project_card_id=c-staged',
        );
        expect(stagedArticle.textContent).toContain('Staged #1');
        expect(stagedArticle.textContent).toContain('A: Myo5, B: CaM');

        const activeArticle = container.querySelector('article[data-card-id="c-active"]')!;
        expect(findLink('Open Results', activeArticle)?.getAttribute('href')).toBe('/designs/job-md-1');

        await act(async () => {
            findButtonStartingWith('Staged')!.click();
        });
        expect(container.querySelectorAll('article[data-card-id]').length).toBe(1);
        expect(container.textContent).toContain('Staged Protenix');

        await act(async () => {
            findButtonStartingWith('Drafts')!.click();
        });
        expect(container.querySelectorAll('article[data-card-id]').length).toBe(1);
        expect(container.textContent).toContain('Draft Boltz');

        await act(async () => {
            findButtonStartingWith('Active / Queued')!.click();
        });
        expect(container.querySelectorAll('article[data-card-id]').length).toBe(1);
        expect(container.textContent).toContain('Active Queued MD');

        await act(async () => {
            findButtonStartingWith('Templates')!.click();
        });
        expect(container.querySelectorAll('article[data-card-id]').length).toBe(1);
        expect(container.textContent).toContain('Binder Baseline (Template)');
        const fromTemplateBtn = findButton('+ New Card from Template');
        expect(fromTemplateBtn).not.toBeNull();
        await act(async () => {
            fromTemplateBtn!.click();
        });
        await waitUntil(() =>
            expect(cardsApi.createProjectJobCard).toHaveBeenCalledWith('proj-1', {
                from_template_id: 'c-tmpl',
                card_state: 'draft',
                name: 'Binder Baseline',
            }),
        );
    });

    it('dispatches local-only selections directly without preview modal, and supports Queue by type', async () => {
        const c1 = makeCard({ id: 'c1', name: 'Card 1', queue_position: 0, execution_target_id: null });
        const c2 = makeCard({ id: 'c2', name: 'Card 2', queue_position: 1, execution_target_id: null });
        vi.mocked(cardsApi.listProjectJobCards).mockResolvedValue(
            makeListResponse({
                cards: [c1, c2],
                type_groups: [
                    { model_id: 'protenix', mode: 'complex', label: 'protenix', staged_count: 28, total_count: 28 },
                    { model_id: 'boltz2', mode: 'predict', label: 'boltz2', staged_count: 0, total_count: 2 },
                ],
            }),
        );
        vi.mocked(cardsApi.dispatchProjectJobCards).mockResolvedValue({
            project_id: 'proj-1',
            batch_id: 'batch-1',
            batch_name: 'Batch 1',
            submitted: [
                {
                    card_id: 'c1',
                    job_id: 'j1',
                    name: 'Card 1',
                    model_id: 'protenix',
                    mode: 'complex',
                    execution_target_id: null,
                    status: 'queued',
                    open_href: '/jobs/j1',
                },
            ],
            failed: [],
        });

        await renderNode(<ProjectJobCardsSection projectId="proj-1" />);
        await waitUntil(() => expect(container.textContent).toContain('Card 1'));

        const checkbox = container.querySelector('input[aria-label="Select Card 1"]') as HTMLInputElement;
        await act(async () => {
            checkbox.click();
        });
        const queueSelectedBtn = findButton('Queue Selected (1)')!;
        expect(queueSelectedBtn).not.toBeNull();
        await act(async () => {
            queueSelectedBtn.click();
        });

        await waitUntil(() => expect(cardsApi.dispatchProjectJobCards).toHaveBeenCalledTimes(1));
        expect(cardsApi.previewProjectJobCardsDispatch).not.toHaveBeenCalled();
        expect(container.querySelector('[role="dialog"]')).toBeNull();
        const [pid, payload, idemKey] = vi.mocked(cardsApi.dispatchProjectJobCards).mock.calls[0];
        expect(pid).toBe('proj-1');
        expect(payload).toEqual({ card_ids: ['c1'] });
        expect(typeof idemKey).toBe('string');
        expect(idemKey!.length).toBeGreaterThan(8);

        await act(async () => {
            findButtonStartingWith('Queue by type')!.click();
        });
        expect(container.textContent).toContain('Queue all protenix (28)');
        expect(container.textContent).not.toContain('boltz2');

        await act(async () => {
            findButton('Queue all protenix (28)')!.click();
        });
        await waitUntil(() => expect(cardsApi.dispatchProjectJobCards).toHaveBeenCalledTimes(2));
        expect(vi.mocked(cardsApi.dispatchProjectJobCards).mock.calls[1][1]).toEqual({
            by_model_id: 'protenix',
            by_mode: 'complex',
        });
    });

    it('requires remote preview and confirmation modal before remote dispatch, supports target override, and handles 409 REMOTE_APPROVAL_REQUIRED', async () => {
        const remoteCard = makeCard({
            id: 'c-remote',
            name: 'Remote Protenix',
            execution_target_id: 'remote-h100',
        });
        const localCard = makeCard({
            id: 'c-local',
            name: 'Local Fallback Card',
            queue_position: 1,
            execution_target_id: null,
        });
        const previewResponse: DispatchPreviewResponse = {
            project_id: 'proj-1',
            requires_approval: true,
            all_admissible: true,
            cards: [
                {
                    card_id: 'c-remote',
                    name: 'Remote Protenix',
                    payload_kind: 'core_job',
                    model_id: 'protenix',
                    mode: 'complex',
                    effective_target_id: 'remote-h100',
                    requires_approval: true,
                    approval_digest: 'sha256:digest-remote-123',
                    admissible: true,
                    blockers: [],
                    preview: null,
                    approved_request: { model_id: 'protenix', mode: 'complex' },
                },
            ],
        };

        vi.mocked(cardsApi.listProjectJobCards).mockResolvedValue(
            makeListResponse({ cards: [remoteCard, localCard] }),
        );
        vi.mocked(cardsApi.previewProjectJobCardsDispatch).mockResolvedValue(previewResponse);
        vi.mocked(cardsApi.dispatchProjectJobCards).mockResolvedValue({
            project_id: 'proj-1',
            batch_id: 'batch-remote',
            batch_name: 'Remote Batch',
            submitted: [
                {
                    card_id: 'c-remote',
                    job_id: 'job-r1',
                    name: 'Remote Protenix',
                    model_id: 'protenix',
                    mode: 'complex',
                    execution_target_id: 'remote-h100',
                    status: 'queued',
                    open_href: '/jobs/job-r1',
                },
            ],
            failed: [],
        });

        await renderNode(<ProjectJobCardsSection projectId="proj-1" />);
        await waitUntil(() => expect(container.textContent).toContain('Remote Protenix'));

        await act(async () => {
            (container.querySelector('input[aria-label="Select Remote Protenix"]') as HTMLInputElement).click();
        });
        await act(async () => {
            findButton('Queue Selected (1)')!.click();
        });

        await waitUntil(() => expect(container.querySelector('[role="dialog"]')).not.toBeNull());
        expect(cardsApi.previewProjectJobCardsDispatch).toHaveBeenCalledWith('proj-1', { card_ids: ['c-remote'] });
        expect(cardsApi.dispatchProjectJobCards).not.toHaveBeenCalled();

        const dialog = container.querySelector('[role="dialog"]')!;
        expect(dialog.textContent).toContain('Remote Protenix');
        expect(dialog.textContent).toContain('RunPod H100');
        expect(dialog.textContent).toContain('sha256:digest-remote-123');
        expect(dialog.textContent).toContain('Admissible');

        await act(async () => {
            findButton('Approve & Queue (1)', dialog)!.click();
        });
        await waitUntil(() => expect(cardsApi.dispatchProjectJobCards).toHaveBeenCalledTimes(1));
        expect(vi.mocked(cardsApi.dispatchProjectJobCards).mock.calls[0][1]).toEqual({
            card_ids: ['c-remote'],
            approvals: { 'c-remote': 'sha256:digest-remote-123' },
            approved_requests: { 'c-remote': { model_id: 'protenix', mode: 'complex' } },
        });
        expect(vi.mocked(cardsApi.dispatchProjectJobCards).mock.calls[0][2]).toBeTruthy();

        // Overriding a local card to a remote target must also trigger preview
        const overrideSelect = container.querySelector('select[aria-label="Dispatch target override"]') as HTMLSelectElement;
        await act(async () => {
            setSelectValue(overrideSelect, 'remote-h100');
            (container.querySelector('input[aria-label="Select Local Fallback Card"]') as HTMLInputElement).click();
        });
        await act(async () => {
            findButton('Queue Selected (1)')!.click();
        });
        await waitUntil(() => expect(cardsApi.previewProjectJobCardsDispatch).toHaveBeenCalledTimes(2));
        expect(vi.mocked(cardsApi.previewProjectJobCardsDispatch).mock.calls[1][1]).toEqual({
            card_ids: ['c-local'],
            override_target: true,
            execution_target_id: 'remote-h100',
        });
        await act(async () => {
            findButton('Cancel', container.querySelector('[role="dialog"]')!)!.click();
        });

        // Reset override to keep card targets and verify 409 REMOTE_APPROVAL_REQUIRED opens the confirmation dialog
        await act(async () => {
            setSelectValue(overrideSelect, '__keep__');
        });
        const conflictPreview: DispatchPreviewResponse = {
            project_id: 'proj-1',
            requires_approval: true,
            all_admissible: false,
            cards: [
                {
                    card_id: 'c-local',
                    name: 'Local Fallback Card',
                    payload_kind: 'core_job',
                    model_id: 'protenix',
                    mode: 'complex',
                    effective_target_id: 'remote-h100',
                    requires_approval: true,
                    approval_digest: 'sha256:conflict-digest',
                    admissible: false,
                    blockers: [{ reason: 'Remote worker image not staged' }],
                    preview: null,
                    approved_request: null,
                },
            ],
        };
        vi.mocked(cardsApi.dispatchProjectJobCards).mockRejectedValueOnce({
            response: {
                status: 409,
                data: {
                    detail: {
                        code: 'REMOTE_APPROVAL_REQUIRED',
                        detail: 'Remote approval is required before queuing.',
                        preview: conflictPreview,
                    },
                },
            },
        });

        await act(async () => {
            findButton('Queue Selected (1)')!.click();
        });
        await waitUntil(() => expect(container.querySelector('[role="dialog"]')).not.toBeNull());
        const conflictDialog = container.querySelector('[role="dialog"]')!;
        expect(conflictDialog.textContent).toContain('Remote worker image not staged');
        expect(conflictDialog.textContent).toContain('sha256:conflict-digest');
        expect((findButton('Approve & Queue (1)', conflictDialog) as HTMLButtonElement).disabled).toBe(true);
    });

    it('supports inline target switching, staged card reordering, and strict Unqueue visibility & action', async () => {
        const stagedA = makeCard({ id: 's-1', name: 'First Staged', queue_position: 0, can_unqueue: false });
        const stagedB = makeCard({ id: 's-2', name: 'Second Staged', queue_position: 1, can_unqueue: false });
        const queuedUnclaimable = makeCard({
            id: 'q-1',
            name: 'Queued Unstarted',
            card_state: 'staged',
            effective_state: 'queued',
            can_unqueue: true,
            queue_position: null,
        });
        const runningCard = makeCard({
            id: 'r-1',
            name: 'Running Job Card',
            card_state: 'staged',
            effective_state: 'running',
            can_unqueue: false,
            queue_position: null,
        });

        vi.mocked(cardsApi.listProjectJobCards).mockResolvedValue(
            makeListResponse({ cards: [stagedA, stagedB, queuedUnclaimable, runningCard] }),
        );
        vi.mocked(cardsApi.updateProjectJobCard).mockResolvedValue({ ...stagedA, execution_target_id: 'remote-h100' });
        vi.mocked(cardsApi.reorderProjectJobCards).mockResolvedValue([stagedB, stagedA]);
        vi.mocked(cardsApi.unqueueProjectJobCard).mockResolvedValue({
            ...queuedUnclaimable,
            effective_state: 'staged',
            can_unqueue: false,
        });

        await renderNode(<ProjectJobCardsSection projectId="proj-1" />);
        await waitUntil(() => expect(container.textContent).toContain('First Staged'));

        const targetSelect = container.querySelector('select[aria-label="Compute target for First Staged"]') as HTMLSelectElement;
        expect(targetSelect.textContent).toContain('Local · RTX 5090 (32 GB)');
        expect(targetSelect.textContent).toContain('Remote · RunPod H100');
        expect(targetSelect.textContent).not.toContain('Booting Worker');

        await act(async () => {
            setSelectValue(targetSelect, 'remote-h100');
        });
        await waitUntil(() =>
            expect(cardsApi.updateProjectJobCard).toHaveBeenCalledWith('proj-1', 's-1', {
                execution_target_id: 'remote-h100',
            }),
        );

        const moveDownBtn = container.querySelector('button[aria-label="Move First Staged down"]') as HTMLButtonElement;
        const moveUpFirstBtn = container.querySelector('button[aria-label="Move First Staged up"]') as HTMLButtonElement;
        expect(moveUpFirstBtn.disabled).toBe(true);
        expect(moveDownBtn.disabled).toBe(false);
        await act(async () => {
            moveDownBtn.click();
        });
        await waitUntil(() => expect(cardsApi.reorderProjectJobCards).toHaveBeenCalledWith('proj-1', ['s-2', 's-1']));

        const stagedArticle = container.querySelector('article[data-card-id="s-1"]')!;
        const queuedArticle = container.querySelector('article[data-card-id="q-1"]')!;
        const runningArticle = container.querySelector('article[data-card-id="r-1"]')!;
        expect(findButton('Unqueue', stagedArticle)).toBeNull();
        expect(findButton('Unqueue', runningArticle)).toBeNull();
        const unqueueBtn = findButton('Unqueue', queuedArticle);
        expect(unqueueBtn).not.toBeNull();

        await act(async () => {
            unqueueBtn!.click();
        });
        await waitUntil(() => expect(cardsApi.unqueueProjectJobCard).toHaveBeenCalledWith('proj-1', 'q-1', 'staged'));
    });

    it('SaveJobToProjectDialog saves jobs to eligible projects and JobDetailPage/JobQueueTable gate child jobs', async () => {
        vi.mocked(pm.listProjects).mockResolvedValue({
            items: [
                {
                    id: 'proj-active',
                    kind: 'project',
                    storage_kind: 'workspace',
                    project_id: 'proj-active',
                    workspace_id: 'proj-active',
                    parent_id: null,
                    current_revision_id: 'r1',
                    head_generation: 1,
                    lifecycle_state: 'active',
                    status: 'active',
                    project_scope: 'global',
                    name: 'Active Binder Project',
                    description: '',
                    payload: null,
                    created_at: '',
                    updated_at: '',
                },
                {
                    id: 'proj-local',
                    kind: 'project',
                    storage_kind: 'workspace',
                    project_id: 'proj-local',
                    workspace_id: 'proj-local',
                    parent_id: null,
                    current_revision_id: 'r2',
                    head_generation: 1,
                    lifecycle_state: 'active',
                    status: 'active',
                    project_scope: 'ngs_molbio_local',
                    name: 'Local Only Project',
                    description: '',
                    payload: null,
                    created_at: '',
                    updated_at: '',
                },
            ],
            next_cursor: null,
        });
        vi.mocked(cardsApi.saveJobAsProjectCard).mockResolvedValue(
            makeCard({ id: 'saved-1', project_id: 'proj-active', name: 'Saved Binder Template', card_state: 'template' }),
        );

        const onSaved = vi.fn();
        const rootJob = makeJob({ id: 'job-root', name: 'KRAS Binder Run' });
        const childJob = makeJob({ id: 'job-child', name: 'Child Stage', parent_job_id: 'job-root' });
        const mdReplicaJob = makeJob({ id: 'job-rep', name: 'MD Replica 1', model_id: 'molecular_dynamics', mode: 'replica' });

        await renderNode(
            <SaveJobToProjectDialog open job={rootJob} onClose={vi.fn()} onSaved={onSaved} />,
        );
        await waitUntil(() => expect(pm.listProjects).toHaveBeenCalledTimes(1));
        const projectSelect = container.querySelector('select[aria-label="Target project"]') as HTMLSelectElement;
        await waitUntil(() => expect(projectSelect.textContent).toContain('Active Binder Project'));
        expect(projectSelect.textContent).not.toContain('Local Only Project');

        const nameInput = container.querySelector('input[aria-label="Card name"]') as HTMLInputElement;
        const stateSelect = container.querySelector('select[aria-label="Card state"]') as HTMLSelectElement;
        await act(async () => {
            setInputValue(nameInput, 'Saved Binder Template');
            setSelectValue(stateSelect, 'template');
        });
        await act(async () => {
            findButton('Save Card')!.click();
        });
        await waitUntil(() =>
            expect(cardsApi.saveJobAsProjectCard).toHaveBeenCalledWith('job-root', {
                project_id: 'proj-active',
                name: 'Saved Binder Template',
                card_state: 'template',
            }),
        );
        expect(onSaved).toHaveBeenCalledTimes(1);

        const onSaveToProject = vi.fn();
        await renderNode(
            <JobQueueTable
                jobs={[rootJob, childJob, mdReplicaJob]}
                loading={false}
                onCancel={vi.fn()}
                onResubmit={vi.fn()}
                onResume={vi.fn()}
                onViewLogs={vi.fn()}
                onViewQuick={vi.fn()}
                onSaveToProject={onSaveToProject}
                quickViewJobId={null}
            />,
        );
        const saveButtons = Array.from(container.querySelectorAll('button')).filter(
            (btn) => (btn.textContent ?? '').trim() === 'Save to Project',
        );
        expect(saveButtons.length).toBe(1);
        await act(async () => {
            saveButtons[0].click();
        });
        expect(onSaveToProject).toHaveBeenCalledWith(rootJob);

        const fetchSpy = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
            ok: true,
            json: async () => ({ structures: [], count: 0 }),
        } as Response);
        try {
            vi.mocked(jobsApi.fetchJobById).mockResolvedValue({ data: rootJob } as never);
            await renderNode(
                <Routes>
                    <Route path="/jobs/:jobId" element={<JobDetailPage />} />
                </Routes>,
                ['/jobs/job-root'],
            );
            await waitUntil(() => expect(container.textContent).toContain('KRAS Binder Run'));
            const detailSaveBtn = findButton('Save to Project');
            expect(detailSaveBtn).not.toBeNull();
            await act(async () => {
                detailSaveBtn!.click();
            });
            await waitUntil(() => expect(container.querySelector('[role="dialog"]')).not.toBeNull());

            // Child job on JobDetailPage must NOT render Save to Project
            vi.mocked(jobsApi.fetchJobById).mockResolvedValue({ data: childJob } as never);
            await renderNode(
                <Routes>
                    <Route path="/jobs/:jobId" element={<JobDetailPage />} />
                </Routes>,
                ['/jobs/job-child'],
            );
            await waitUntil(() => expect(container.textContent).toContain('Child Stage'));
            expect(findButton('Save to Project')).toBeNull();
        } finally {
            fetchSpy.mockRestore();
        }
    });

    it('supports Stage, Unstage, Save as Template, Duplicate, Delete, and terminal status pills', async () => {
        const draftCard = makeCard({
            id: 'c-d1',
            name: 'Draft Candidate',
            card_state: 'draft',
            effective_state: 'draft',
            queue_position: null,
            last_run_status: 'failed',
        });
        const stagedCompletedCard = makeCard({
            id: 'c-s1',
            name: 'Completed Staged Card',
            card_state: 'staged',
            effective_state: 'staged',
            queue_position: 0,
            last_run_status: 'completed',
        });

        vi.mocked(cardsApi.listProjectJobCards).mockResolvedValue(
            makeListResponse({ cards: [draftCard, stagedCompletedCard] }),
        );
        vi.mocked(cardsApi.updateProjectJobCard).mockResolvedValue({ ...draftCard, card_state: 'staged', effective_state: 'staged' });
        vi.mocked(cardsApi.createProjectJobCard).mockResolvedValue({ ...draftCard, id: 'c-copy', name: 'Draft Candidate (Template)', card_state: 'template', effective_state: 'template' });
        vi.mocked(cardsApi.deleteProjectJobCard).mockResolvedValue({ deleted: true, card_id: 'c-d1' });

        await renderNode(<ProjectJobCardsSection projectId="proj-1" />);
        await waitUntil(() => expect(container.textContent).toContain('Draft Candidate'));

        const draftArticle = container.querySelector('article[data-card-id="c-d1"]')!;
        const stagedArticle = container.querySelector('article[data-card-id="c-s1"]')!;
        expect(draftArticle.textContent).toContain('Failed');
        expect(stagedArticle.textContent).toContain('Completed');

        await act(async () => {
            findButton('Stage', draftArticle)!.click();
        });
        await waitUntil(() =>
            expect(cardsApi.updateProjectJobCard).toHaveBeenCalledWith('proj-1', 'c-d1', { card_state: 'staged' }),
        );

        await act(async () => {
            findButton('Unstage', stagedArticle)!.click();
        });
        await waitUntil(() =>
            expect(cardsApi.updateProjectJobCard).toHaveBeenCalledWith('proj-1', 'c-s1', { card_state: 'draft' }),
        );

        await act(async () => {
            findButton('Save as Template', draftArticle)!.click();
        });
        await waitUntil(() =>
            expect(cardsApi.createProjectJobCard).toHaveBeenCalledWith('proj-1', {
                from_card_id: 'c-d1',
                card_state: 'template',
                name: 'Draft Candidate (Template)',
            }),
        );

        await act(async () => {
            findButton('Duplicate', draftArticle)!.click();
        });
        await waitUntil(() =>
            expect(cardsApi.createProjectJobCard).toHaveBeenCalledWith('proj-1', {
                from_card_id: 'c-d1',
                card_state: 'draft',
                name: 'Draft Candidate (Copy)',
            }),
        );

        await act(async () => {
            findButton('Delete', draftArticle)!.click();
        });
        await waitUntil(() => expect(cardsApi.deleteProjectJobCard).toHaveBeenCalledWith('proj-1', 'c-d1'));
    });
});
