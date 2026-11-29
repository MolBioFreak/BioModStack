import assert from 'node:assert/strict';
import test from 'node:test';

import {
    buildWorkflowModelResults,
} from '../src/components/frustratometer/frustratometerWorkflowModelResults.js';
import {
    parseWorkflowResultViewState,
    updateWorkflowResultViewSearch,
} from '../src/components/frustratometer/frustratometerResultViewState.js';
import { parseProjectExperimentContext } from '../src/lib/projectManager.js';

test('structure workflow exposes primary and persisted real-model siblings in stable order', () => {
    const hierarchy = buildWorkflowModelResults({
        job: { model_id: 'structure_prediction', params: { structure_validator: 'protenix' } },
        modelCounts: { boltz2: 501, protenix: 3, thermompnn: 1 },
        frustratometerAvailable: true,
    });
    assert.deepEqual(hierarchy.map(({ modelId, label }) => ({ modelId, label })), [
        { modelId: 'structure_prediction', label: 'Structure Prediction' },
        { modelId: 'protenix', label: 'Validator' },
        { modelId: 'pytorch_frustratometer', label: 'PyTorch Frustratometer' },
        { modelId: 'boltz2', label: 'Boltz-2' },
        { modelId: 'thermompnn', label: 'ThermoMPNN' },
    ]);
});

test('Boltz2 structure-prediction jobs keep the workflow result primary and expose only persisted model siblings', () => {
    const hierarchy = buildWorkflowModelResults({
        job: { model_id: 'boltz2', mode: 'structure_prediction', params: {} },
        modelCounts: { boltz2: 1 },
        frustratometerAvailable: true,
    });
    assert.deepEqual(hierarchy.map(({ modelId, label, kind }) => ({ modelId, label, kind })), [
        { modelId: 'structure_prediction', label: 'Structure Prediction', kind: 'primary' },
        { modelId: 'pytorch_frustratometer', label: 'PyTorch Frustratometer', kind: 'frustratometer' },
        { modelId: 'boltz2', label: 'Boltz-2', kind: 'model' },
    ]);
});

test('result_model selects an available real model and defaults to the workflow primary', () => {
    const availableModelIds = ['structure_prediction', 'protenix', 'pytorch_frustratometer'];
    assert.equal(parseWorkflowResultViewState('?result_model=protenix', {
        availableModelIds,
        primaryModelId: 'structure_prediction',
    }).model, 'protenix');
    assert.equal(parseWorkflowResultViewState('?result_model=unknown', {
        availableModelIds,
        primaryModelId: 'structure_prediction',
    }).model, 'unknown');
    assert.equal(parseWorkflowResultViewState('', {
        availableModelIds,
        primaryModelId: 'structure_prediction',
    }).model, 'structure_prediction');
});

test('Project Manager context preserves exact selected revisions through deep links', () => {
    const search = '?workspace_id=project-1&global_experiment_id=global-1&domain_experiment_id=domain-1&global_experiment_revision_id=global-rev-4&domain_revision_id=domain-rev-7&result_model=pytorch_frustratometer';
    assert.deepEqual(parseProjectExperimentContext(search), {
        projectId: 'project-1',
        globalExperimentId: 'global-1',
        domainExperimentId: 'domain-1',
        globalExperimentRevisionId: 'global-rev-4',
        domainRevisionId: 'domain-rev-7',
    });
    const updated = updateWorkflowResultViewSearch(search, { model: 'protenix' });
    const params = new URLSearchParams(updated);
    assert.equal(params.get('global_experiment_revision_id'), 'global-rev-4');
    assert.equal(params.get('domain_revision_id'), 'domain-rev-7');
    assert.equal(params.get('result_model'), 'protenix');
});
