import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { JobDetailsPanel } from '../../src/components/JobDetailsPanel';
import { api, type Job } from '../../src/lib/api';
import { getJobOutputSummary, getBatchJobOutputSummary } from '../../src/lib/jobOutputSummary';

let root: Root | undefined;
let host: HTMLDivElement;
let client: QueryClient;
const base = {
    id: 'summary-job',
    name: 'Summary job',
    model_id: 'ppiflow',
    mode: 'protein_binder',
    status: 'completed',
    design_count: 7,
    created_at: '2026-01-01T00:00:00Z',
    params: {},
} as Job;
const close = vi.fn();

async function mount(job: Job) {
    host = document.createElement('div');
    document.body.append(host);
    root = createRoot(host);
    client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    vi.stubGlobal('fetch', vi.fn(() => Promise.reject(new Error('Summary must not load candidate data'))));
    vi.spyOn(api, 'get').mockRejectedValue(new Error('Summary must not load candidate data'));
    await act(async () => {
        root!.render(
            <QueryClientProvider client={client}>
                <MemoryRouter initialEntries={['/?launch_context_id=destination%2Fone&design_id=unrelated']}>
                    <table><tbody><JobDetailsPanel job={job} onClose={close} /></tbody></table>
                </MemoryRouter>
            </QueryClientProvider>,
        );
    });
}

afterEach(async () => {
    await act(async () => root?.unmount());
    client?.clear();
    host?.remove();
    root = undefined;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    close.mockClear();
});

it.each([
    ['ppiflow', 'completed'],
    ['bindcraft2', 'running'],
    ['esmfold2', 'failed'],
] as const)('%s / %s renders a job-only summary with launch-context Results link and zero candidate fetches', async (model_id, status) => {
    await mount({ ...base, model_id, status });
    const panel = host.querySelector('section[aria-label="Job quick summary"]')!;
    expect(panel.textContent).toContain('Summary job');
    expect(panel.textContent).toContain(status);
    expect(fetch).not.toHaveBeenCalled();
    expect(api.get).not.toHaveBeenCalled();
    expect(panel.querySelector('a[href^="/designs/"]')?.getAttribute('href')).toBe('/designs/summary-job?launch_context_id=destination%2Fone');
});

it('keeps requested, stored, and native counts distinct and closes through the owner', async () => {
    await mount({ ...base, requested_design_count: 100, design_count: 0 });
    expect(host.textContent).toContain('100');
    expect(host.textContent).toContain('Stored designs');
    await act(async () => (host.querySelector('button[aria-label="Close job summary"]') as HTMLButtonElement).click());
    expect(close).toHaveBeenCalledOnce();

    await act(async () => root?.unmount());
    host.remove();
    await mount({ ...base, model_id: 'pytorch_frustratometer', native_result_count: 3, design_count: 0 });
    expect(host.textContent).toContain('Frustration results');
    expect(host.textContent).toContain('3');
    expect(host.textContent).not.toContain('Stored designs');
});

it('shows aggregate publication totals without leaking per-candidate details or fetching candidates', async () => {
    await mount({
        ...base,
        result_summary: {
            state: 'validated',
            partial: false,
            requested_count: null,
            generated_count: 1000,
            rejected_count: 0,
            failed_count: null,
            unevaluable_count: 2,
            expected_publication_count: 998,
            persisted_count: 998,
            dispositions: [{ candidate_id: 'private-candidate', disposition: 'rejected', reason_code: 'candidate-reason' }],
        } as Job['result_summary'],
    });
    expect(host.textContent).toContain('1000');
    expect(host.textContent).toContain('998');
    expect(host.textContent).toContain('unknown');
    expect(host.textContent).not.toMatch(/private-candidate|candidate-reason/);
    expect(fetch).not.toHaveBeenCalled();
    expect(api.get).not.toHaveBeenCalled();
});

it('retains partial failure alert without claiming validated publication', async () => {
    await mount({
        ...base,
        status: 'failed',
        result_summary: {
            state: 'ingestion_failed',
            partial: true,
            generated_count: 10,
            persisted_count: 2,
            reason: { code: 'missing', message: 'Some results were not imported' },
        } as Job['result_summary'],
    });
    expect(host.querySelector('[role="alert"]')?.textContent).toContain('Some results were not imported');
    expect(host.textContent).not.toContain('Publication validated');
});

it('preserves manual remote-result retrieval button without starting a pull on expansion', async () => {
    await mount({
        ...base,
        status: 'awaiting_input',
        awaiting_input: true,
        awaiting_stage: 'remote_results',
        remote_state: 'results_available',
        execution_target_id: 'vast:fixture',
        execution_policy: { remote_result_policy: 'manual' },
    });
    expect(host.querySelector('[data-remote-results-job="summary-job"] button')).not.toBeNull();
    expect(fetch).not.toHaveBeenCalled();
    expect(api.get).not.toHaveBeenCalled();
});

it('counts published native results for native-only jobs without inventing designs', () => {
    const native = { ...base, model_id: 'rfd4_proteina', design_count: 0, native_result_count: 1 } as Job;
    expect(getJobOutputSummary(native)).toEqual({ count: 1, label: '1 native result' });
    expect(getBatchJobOutputSummary([native, { ...native, native_result_count: 2 } as Job]).label).toBe('3 native results');
    expect(getJobOutputSummary({ ...native, native_result_count: 0 } as Job).label).toBe('0 designs');
    expect(getJobOutputSummary({ ...native, requested_design_count: 5 } as Job).label).toBe('5 designs');
    expect(getJobOutputSummary({ ...native, design_count: 3 } as Job).label).toBe('3 designs');
});
