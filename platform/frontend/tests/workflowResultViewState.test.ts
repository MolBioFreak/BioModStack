import assert from 'node:assert/strict';
import test from 'node:test';
import { parseProjectExperimentContext } from '../src/lib/projectManager.js';

test('workflow result model is URL-owned with workflow-primary defaults', async () => {
    const module = await import('../src/components/frustratometer/frustratometerResultViewState.js').catch(() => null);
    assert.ok(module, 'workflow result view state contract is missing');

    assert.deepEqual(
        module.parseWorkflowResultViewState('', {
            availableModelIds: ['structure_prediction', 'pytorch_frustratometer'],
            primaryModelId: 'structure_prediction',
        }),
        { model: 'structure_prediction' },
    );
    assert.deepEqual(
        module.parseWorkflowResultViewState('', {
            availableModelIds: ['pytorch_frustratometer'],
            primaryModelId: 'pytorch_frustratometer',
        }),
        { model: 'pytorch_frustratometer' },
    );
    assert.deepEqual(
        module.parseWorkflowResultViewState(
            '?result_model=pytorch_frustratometer',
            {
                availableModelIds: ['structure_prediction', 'pytorch_frustratometer'],
                primaryModelId: 'structure_prediction',
            },
        ),
        { model: 'pytorch_frustratometer' },
    );
    assert.deepEqual(
        module.parseWorkflowResultViewState(
            '?result_model=pytorch_frustratometer',
            {
                availableModelIds: ['structure_prediction'],
                primaryModelId: 'structure_prediction',
            },
        ),
        { model: 'pytorch_frustratometer' },
    );

    const next = module.updateWorkflowResultViewSearch(
        '?frustratometer_candidate=cand-2&other=kept',
        { model: 'pytorch_frustratometer' },
    );
    assert.equal(
        next,
        '?frustratometer_candidate=cand-2&other=kept&result_model=pytorch_frustratometer',
    );

    assert.equal(typeof parseProjectExperimentContext, 'function');
    assert.equal(
        parseProjectExperimentContext('?workspace_id=project-1&global_experiment_id=experiment-1'),
        null,
    );
    assert.deepEqual(
        parseProjectExperimentContext(
            '?workspace_id=project-1&global_experiment_id=experiment-1&domain_experiment_id=domain-1&global_experiment_revision_id=global-rev-4&domain_revision_id=domain-rev-7',
        ),
        {
            projectId: 'project-1',
            globalExperimentId: 'experiment-1',
            domainExperimentId: 'domain-1',
            globalExperimentRevisionId: 'global-rev-4',
            domainRevisionId: 'domain-rev-7',
        },
    );
});
