import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { JobQueueTable } from '../../src/components/dashboard/JobQueueTable';
import { api, type JobGroup } from '../../src/lib/api';

vi.mock('../../src/components/JobDetailsPanel', () => ({ JobDetailsPanel: () => null }));

const wave5: JobGroup = {
    key: 'batch:b5', kind: 'batch', name: 'Wave 5 | Rab-ome', batch_id: 'b5', job_count: 106,
    status_counts: { running: 5, queued: 11, completed: 44, cancelled: 46 },
    design_count: 1100, native_result_count: 0, output_count: 1100, output_kind: 'design',
    created_at: '2026-12-16T03:47:44Z', mode: 'complex', model_id: 'protenix', job_ids: null, job: null,
};
const family: JobGroup = {
    key: 'family:f2', kind: 'family', name: 'myo_frust__noCaM', batch_id: null, job_count: 4,
    status_counts: { completed: 4 }, design_count: 0, native_result_count: 0, output_count: 4,
    output_kind: 'frustration result', created_at: '2026-12-13T09:00:00Z', mode: 'analyze',
    model_id: 'pytorch_frustratometer', job_ids: ['f5', 'f4', 'f3', 'f2'], job: null,
};
const member = (id: string, status: string) => ({
    id, name: `Wave 5 | Rab-ome_${id}`, status, model_id: 'protenix', mode: 'complex', created_at: '2026-12-16T03:47:44Z',
    design_count: 0, batch_id: 'b5', batch_name: 'Wave 5 | Rab-ome', completed_stages: [], execution_stages: [],
});

let root: Root | null = null;
let container: HTMLDivElement | null = null;
afterEach(() => {
    act(() => root?.unmount());
    container?.remove();
    root = null; container = null;
    vi.restoreAllMocks();
});

describe('Recent Jobs grouped rows', () => {
    it('shows whole-group status counts and reads members one bounded page at a time', async () => {
        window.matchMedia = window.matchMedia ?? ((query: string) => ({
            matches: false, media: query, onchange: null, addEventListener: () => {}, removeEventListener: () => {},
            addListener: () => {}, removeListener: () => {}, dispatchEvent: () => false,
        })) as unknown as typeof window.matchMedia;
        const get = vi.spyOn(api, 'get').mockImplementation(async () => ({
            status: 200, headers: {}, data: { jobs: [member('w5a', 'running'), member('w5b', 'queued')], total: 60 },
        }) as never);
        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const noop = () => {};
        await act(async () => {
            root!.render(
                <QueryClientProvider client={client}>
                    <MemoryRouter>
                        <JobQueueTable jobs={[]} groups={[wave5, family]} memberQuery={{ exclude_ngs: true }} loading={false}
                            onCancel={noop} onResubmit={noop} onResume={noop} onViewLogs={noop} onViewQuick={noop} quickViewJobId={null} />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
        });
        const text = container.textContent ?? '';
        expect(text).toContain('(106 jobs)');
        expect(text).toContain('5 running');
        expect(text).toContain('11 queued');
        expect(text).toContain('44 done');
        expect(text).toContain('46 cancelled');
        expect(text).toContain('Results (44)');
        expect(text).toContain('1,100 designs');
        expect(text).toContain('(4 similar)');
        expect(text).toContain('4 frustration results');
        expect(get).not.toHaveBeenCalled();

        const batchRow = [...container.querySelectorAll('tbody > tr')].find(row => row.textContent?.includes('(106 jobs)'))!;
        await act(async () => { (batchRow as HTMLElement).click(); });
        await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)); });

        expect(get).toHaveBeenCalledTimes(1);
        const [url, config] = get.mock.calls[0] as [string, { params: Record<string, unknown> }];
        expect(url).toBe('/api/jobs');
        expect(config.params).toMatchObject({ batch_id: 'b5', exclude_cancelled: true, limit: 10, offset: 0, exclude_ngs: true, summary: true });
        const after = container.textContent ?? '';
        expect(after).toContain('Active + done 60');
        expect(after).toContain('Cancelled 46');
        expect(after).toContain('w5a');
        expect(after).toContain('1–2 of 60 · cancelled hidden');
    });
});
