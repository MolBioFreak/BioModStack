import { afterEach, describe, expect, it, vi } from 'vitest';
import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const httpMock = vi.hoisted(() => ({
    get: vi.fn(),
    post: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
}));

vi.mock('../../src/lib/api/http', () => ({
    api: httpMock,
}));

import { ProjectWorkflowSetupsSection } from '../../src/components/project-manager/ProjectWorkflowSetupsSection';
import { ProjectJobCardsSection } from '../../src/components/project-manager/ProjectJobCardsSection';

describe('Saved Workflow Setups UI & External Active Project Queue Tracking', () => {
    let root: Root | null = null;
    let container: HTMLDivElement | null = null;

    afterEach(async () => {
        if (root) {
            await act(async () => {
                root?.unmount();
            });
            root = null;
        }
        container?.remove();
        container = null;
        httpMock.get.mockReset();
        httpMock.post.mockReset();
        httpMock.patch.mockReset();
        httpMock.delete.mockReset();
    });

    it('renders grouped contextual Saved Workflow Setups with live status counts, search, and inline inspector', async () => {
        httpMock.get.mockResolvedValue({
            data: {
                schema: 'bms.project-workflow-setup.detail.v1',
                setup_context_id: 'sc-1',
                project_id: 'proj-1',
                project_label: 'Zebrafish Myosin V',
                global_experiment_id: 'exp-1',
                domain_experiment_id: 'dom-1',
                relationship_kind: 'primary',
                capability_id: 'protein.structure_prediction.protenix_v2',
                workflow_label: 'Protenix V2',
                experiment_label: 'Tranche 3A | Dimeric CC+GTD',
                state: 'submitted',
                validation_state: 'ready',
                generation: 1,
                setup_destination: '/submit?template=structure_prediction',
                return_uri: '/projects/proj-1',
                draft: { native_job_request: { name: '01_t3a_dimer_apo' } },
                field_errors: {},
                diagnostics: {},
            },
        });
        httpMock.post.mockResolvedValue({
            data: { id: 'card-1', name: '01_t3a_dimer_apo', card_state: 'staged' },
        });

        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

        await act(async () => {
            root!.render(
                <QueryClientProvider client={qc}>
                    <MemoryRouter>
                        <ProjectWorkflowSetupsSection
                            projectId="proj-1"
                            setups={[
                                {
                                    id: 'sc-1',
                                    label: '01_t3a_dimer_apo',
                                    state: 'submitted',
                                    workflow_label: 'Protenix V2 · complex',
                                    experiment_id: 'exp-1',
                                    experiment_name: 'Tranche 3A | Dimeric CC+GTD',
                                    batch_name: 'Tranche 3A Batch',
                                    job_id: 'job-1',
                                    job_status: 'queued',
                                    job_open_href: '/jobs/job-1',
                                    settings_summary: [{ key: 'sampling', label: 'Sampling', value: '5 seeds · 10 cycles' }],
                                    submitted_at: '2026-12-06T20:29:51Z',
                                },
                                {
                                    id: 'sc-2',
                                    label: '01_zf_MyoVBb__Rab11a',
                                    state: 'submitted',
                                    workflow_label: 'Protenix V2 · complex',
                                    experiment_id: 'exp-2',
                                    experiment_name: 'Tranche 2A | Core Panel',
                                    job_id: 'job-2',
                                    job_status: 'completed',
                                    job_open_href: '/designs/job-2',
                                    settings_summary: [{ key: 'sampling', label: 'Sampling', value: '5 seeds · 5 samples' }],
                                    submitted_at: '2026-12-05T15:00:00Z',
                                },
                            ]}
                        />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });

        expect(container.textContent).toContain('Saved workflow setups');
        expect(container.textContent).toContain('1 queued / active');
        expect(container.textContent).toContain('1 completed');

        const toggleBtn = container.querySelector('button[aria-expanded="false"]') as HTMLButtonElement;
        await act(async () => { toggleBtn.click(); });

        expect(container.textContent).toContain('Tranche 3A | Dimeric CC+GTD');
        expect(container.textContent).toContain('01_t3a_dimer_apo');
        expect(container.textContent).toContain('5 seeds · 10 cycles');
        expect(container.textContent).toContain('01_zf_MyoVBb__Rab11a');

        // Filter to Queued/Active only
        const activeFilterBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Queued/Active (1)'))!;
        await act(async () => { activeFilterBtn.click(); });
        expect(container.textContent).toContain('01_t3a_dimer_apo');
        expect(container.textContent).not.toContain('01_zf_MyoVBb__Rab11a');

        // Inspect inline (raw JSON hidden by default)
        const inspectBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Inspect'))!;
        await act(async () => { inspectBtn.click(); });
        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Setup ID:');
            expect(container!.textContent).toContain('Show raw JSON');
        });

        // Save as Card
        const saveCardBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Save as Card'))!;
        await act(async () => { saveCardBtn.click(); });
        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Saved "01_t3a_dimer_apo" to Job Cards & Queue');
        });
    });

    it('surfaces untracked external active/queued jobs inside Job Cards & Queue and supports adoption / recall', async () => {
        httpMock.get.mockResolvedValue({
            data: {
                project_id: 'proj-1',
                cards: [],
                type_groups: [],
                targets: { local_gpus: [], remote_targets: [] },
                unimported_setups: [],
                external_active_jobs: [
                    {
                        job_id: 'job-q1',
                        name: '01_t3a_dimer_apo__hs_MYO5A',
                        model_id: 'protenix',
                        mode: 'complex',
                        type_label: 'Protenix V2 · complex',
                        status: 'queued',
                        queue_status: 'queued',
                        effective_state: 'queued',
                        batch_id: 'b-t3a',
                        batch_name: 'Tranche 3A Dimeric (36)',
                        experiment_id: 'exp-3a',
                        experiment_name: 'Tranche 3A',
                        setup_context_id: 'sc-q1',
                        execution_target_id: null,
                        execution_target_label: 'Local',
                        settings_summary: [{ key: 'sampling', label: 'Sampling', value: '5 seeds · 10 cycles' }],
                        created_at: '2026-12-06T20:29:16Z',
                        open_href: '/jobs/job-q1',
                        can_recall_to_staged: true,
                    },
                ],
            },
        });
        httpMock.post.mockResolvedValue({
            data: { project_id: 'proj-1', adopted_count: 1, recalled_count: 1, skipped: [], cards: [] },
        });

        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });

        await act(async () => {
            root!.render(
                <QueryClientProvider client={qc}>
                    <MemoryRouter>
                        <ProjectJobCardsSection projectId="proj-1" />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });

        await vi.waitFor(() => {
            expect(container!.textContent).toContain('Active & Queued Project Jobs Submitted Directly (1)');
            expect(container!.textContent).toContain('01_t3a_dimer_apo__hs_MYO5A');
            expect(container!.textContent).not.toContain('No job cards yet.');
        });

        // Click Move Queued -> Project Queue and confirm
        const moveBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent?.includes('Move Queued → Project Queue'))!;
        await act(async () => { moveBtn.click(); });
        const confirmBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Confirm')!;
        await act(async () => { confirmBtn.click(); });

        await vi.waitFor(() => {
            expect(httpMock.post).toHaveBeenCalledWith(
                '/api/projects/proj-1/job-cards/adopt-active-jobs',
                { recall_to_staged: true, job_ids: ['job-q1'] },
            );
            expect(container!.textContent).toContain('Moved 1 queued job into the Staged project queue');
        });
    });
});
