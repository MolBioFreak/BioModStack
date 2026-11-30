import '../../src/components/ExecutionPlanApproval';
import React, { act } from 'react';
import { afterEach, expect, it, vi } from 'vitest';
import { api, launchAntibodyIteration, launchManualMutagenesis, resumeJob, submitJob } from '../../src/lib/api';
import type { ExecutionPlanPreview } from '../../src/components/ExecutionPlanApproval';

const preview: ExecutionPlanPreview = {
    schema: 'bms.job.execution-preview.v1',
    approval_digest: 'a'.repeat(64),
    admissible: true,
    request: { model_id: 'boltz2', mode: 'predict', execution_target_id: 'vast:one' },
    plan: {
        requested_json: { sequence: 'ACDE', boltz_use_msa: true },
        effective_json: { sequence: 'ACDE', boltz_use_msa: true, msa_provider: 'colabfold_api' },
        source_identity: { revision: 'b'.repeat(40), tree: 'c'.repeat(40) },
        metadata: {
            static_components: [{ component_key: 'Boltz2Predict' }],
            dynamic_templates: [],
            external_services: [{ logical_id: 'boltz2:msa', provider: 'colabfold_api', state: 'planned' }],
        },
    },
    deferred_preparation: ['boltz2:msa'],
    blockers: [],
};

const button = (text: string) => [...document.querySelectorAll('button')].find(row => row.textContent === text);

const waitForApproval = async () => {
    for (let attempt = 0; attempt < 100 && !button('Approve and submit'); attempt++) {
        await act(async () => { await new Promise(resolve => setTimeout(resolve, 10)); });
    }
    expect(button('Approve and submit')).toBeTruthy();
};

afterEach(() => {
    vi.restoreAllMocks();
    document.body.innerHTML = '';
});

it('actual shared submitJob waits for visible operator review and freezes science/placement', async () => {
    const post = vi.spyOn(api, 'post').mockImplementation(async (url) => ({ data: url.endsWith('/preview') ? preview : { id: 'queued' } }));
    const request = { name: 'test', model_id: 'boltz2', mode: 'predict', execution_target_id: 'vast:one', params: { sequence: 'ACDE', boltz_use_msa: true } };
    const pending = submitJob(request, { launchContext: false });
    await waitForApproval();
    expect(post).toHaveBeenCalledTimes(1);
    expect(post.mock.calls[0][0]).toBe('/api/jobs/execution-plan/preview');
    expect(document.body.textContent).toContain('colabfold_api');
    expect(document.body.textContent).toContain(preview.approval_digest);
    act(() => button('Show all settings')!.click());
    expect(document.body.textContent).toContain('ACDE');
    request.params.sequence = 'CHANGED';
    request.execution_target_id = 'vast:two';
    await act(async () => { button('Approve and submit')!.click(); await pending; });
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[1][1]).toMatchObject({
        execution_plan_approval: preview.approval_digest,
        execution_target_id: 'vast:one',
        params: { sequence: 'ACDE' },
    });
});

it('cancel does not enqueue and unsupported plans cannot be approved', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({
        data: { ...preview, admissible: false, blockers: [{ reason: 'Unsupported selected component' }] },
    });
    const pending = submitJob({ ...preview.request, name: 'test', params: {} }, { launchContext: false }).catch(error => error);
    await waitForApproval();
    expect(button('Approve and submit')!.disabled).toBe(true);
    expect(document.body.textContent).toContain('Unsupported selected component');
    await act(async () => { button('Cancel')!.click(); await pending; });
    expect(post).toHaveBeenCalledTimes(1);
});

it('agent-supplied approval is forwarded unchanged; explicit local launches do not preview', async () => {
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: {} });
    await submitJob({ ...preview.request, execution_plan_approval: preview.approval_digest }, { launchContext: false });
    expect(post.mock.calls[0][1]).toMatchObject({ execution_plan_approval: preview.approval_digest });
    await submitJob({ ...preview.request, execution_target_id: null }, { launchContext: false });
    expect(post.mock.calls.map(row => row[0])).toEqual(['/api/jobs', '/api/jobs']);
});

it.each(['missing-digest', 'wrong-target', 'wrong-model', 'wrong-mode'])(
    'does not enqueue from an invalid preview response: %s',
    async fault => {
        const invalid = structuredClone(preview) as any;
        if (fault === 'missing-digest') delete invalid.approval_digest;
        else if (fault === 'wrong-target') invalid.request.execution_target_id = 'vast:other';
        else if (fault === 'wrong-model') invalid.request.model_id = 'other';
        else invalid.request.mode = 'other';
        const post = vi.spyOn(api, 'post').mockResolvedValue({ data: invalid });
        await expect(submitJob({ ...preview.request, name: 'test', params: {} }, { launchContext: false }))
            .rejects.toThrow('preview does not bind this request');
        expect(post).toHaveBeenCalledTimes(1);
        expect(post.mock.calls[0][0]).toBe('/api/jobs/execution-plan/preview');
        expect(button('Approve and submit')).toBeUndefined();
    },
);

it.each(['custom', 'manual', 'interactive'] as const)(
    'prepared %s follow-on requires mounted shared approval before canonical submission',
    async action => {
        const prepared = { name: 'prepared', model_id: 'boltz2', mode: 'complex', execution_target_id: 'vast:one', params: { sequence: 'ACDE' } };
        const preparedPreview: ExecutionPlanPreview = {
            schema: 'bms.job.execution-preview.v1',
            approval_digest: 'a'.repeat(64),
            admissible: true,
            request: prepared,
            plan: {
                requested_json: prepared.params,
                effective_json: prepared.params,
                source_identity: { revision: 'b'.repeat(40), tree: 'c'.repeat(40) },
                metadata: { static_components: [], dynamic_templates: [], external_services: [] },
            },
            deferred_preparation: [],
            blockers: [],
        };
        const post = vi.spyOn(api, 'post').mockImplementation(async (url) => {
            if (url === '/api/jobs/execution-plan/preview') return { data: preparedPreview };
            if (url === '/api/jobs') return { data: { id: 'queued', name: 'prepared' } };
            throw {
                isAxiosError: true,
                response: {
                    status: 409,
                    data: {
                        detail: {
                            code: 'remote_prepared_job_review_required',
                            job_request: prepared,
                            response_context: { source_job_id: 'source' },
                        },
                    },
                },
            };
        });
        const pending = action === 'custom'
            ? launchAntibodyIteration({ source_job_id: 'source', design_ids: ['d'], action: 'validate_boltz2' })
            : action === 'manual'
                ? launchManualMutagenesis({ source_job_id: 'source', design_ids: ['d'], config: { mutation_sets: ['A1G'] } })
                : resumeJob('source');
        await waitForApproval();
        expect(post).toHaveBeenCalledTimes(2);
        expect(post.mock.calls[1][0]).toBe('/api/jobs/execution-plan/preview');
        await act(async () => { button('Approve and submit')!.click(); await pending; });
        expect(post.mock.calls.map(row => row[0]).filter(url => url === '/api/jobs')).toHaveLength(1);
        expect(post).toHaveBeenCalledTimes(3);
        expect(post.mock.calls[2][1]).toMatchObject({ ...prepared, execution_plan_approval: preparedPreview.approval_digest });
        expect((await pending).data).toMatchObject({ new_job_id: 'queued', launched_job: { id: 'queued' } });
    },
);

it('explicit parent review discloses automatic child expansion bounds and overrides before enqueue', async () => {
    const followonPreview: ExecutionPlanPreview = {
        ...preview,
        request: { model_id: 'boltz2', mode: 'complex', execution_target_id: 'vast:one' },
        plan: {
            requested_json: {},
            effective_json: {},
            source_identity: { revision: 'b'.repeat(40), tree: 'c'.repeat(40) },
            metadata: { static_components: [], dynamic_templates: [], external_services: [] },
        },
        deferred_preparation: [],
        declared_expansions: [{
            authority: 'native:mutation-seed',
            child_model: 'template_antibody_denovo',
            child_mode: 'antibody_refinement_pipeline',
            max_children: 1,
            selection_rule: 'all ingested designs from successful reviewed variants',
            root: { params: { boltz_sampling_steps: 111, seq_design_fampnn: true } },
            trigger: { param_overrides: { boltz_sampling_steps: 222 } },
        }],
    };
    const post = vi.spyOn(api, 'post').mockImplementation(async (url) => ({
        data: url.endsWith('/preview') ? followonPreview : { id: 'seed-batch' },
    }));
    const pending = submitJob({ name: 'seeds', ...followonPreview.request, params: {} }, { launchContext: false });
    await waitForApproval();
    expect(post).toHaveBeenCalledTimes(1);
    expect(document.body.textContent).toContain('Up to 1');
    expect(document.body.textContent).toContain('antibody_refinement_pipeline');
    const details = document.querySelector('details')!;
    act(() => { details.open = true; });
    expect(details.textContent).toContain('parent.boltz_sampling_steps');
    expect(details.textContent).toContain('111');
    expect(details.textContent).toContain('overrides.boltz_sampling_steps');
    expect(details.textContent).toContain('222');
    await act(async () => { button('Approve and submit')!.click(); await pending; });
    expect(post).toHaveBeenCalledTimes(2);
    expect(post.mock.calls[1][1]).toMatchObject({ execution_plan_approval: followonPreview.approval_digest });
});
