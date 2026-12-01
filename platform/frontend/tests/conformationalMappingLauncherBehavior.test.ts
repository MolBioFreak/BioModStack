import assert from 'node:assert/strict';
import test from 'node:test';
import * as React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';

import { ConformationalMappingLauncher } from '../src/components/conformationalMapping/ConformationalMappingLauncher.js';
import { compileCmRuntimePolicy } from '../src/components/conformationalMapping/conformationalMappingApi.js';
import {
    getDedicatedTemplateInitialValues,
    normalizeBioEmu2TemplateDraft,
    serializeConformationalMappingTemplateDraft,
} from '../src/components/jobSubmissionTemplateState.js';
import type { ModelIntegrationConfig } from '../src/lib/api.js';
import type {
    CmSource,
    CmSubmitReceipt,
    CmSubmitRequest,
} from '../src/components/conformationalMapping/conformationalMappingApi.js';

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean; React: typeof React }).IS_REACT_ACT_ENVIRONMENT = true;
(globalThis as typeof globalThis & { React: typeof React }).React = React;

const memory = new Map<string, string>();
Object.defineProperty(globalThis, 'sessionStorage', {
    configurable: true,
    value: {
        getItem: (key: string) => memory.get(key) ?? null,
        setItem: (key: string, value: string) => { memory.set(key, value); },
        removeItem: (key: string) => { memory.delete(key); },
        clear: () => { memory.clear(); },
        key: (index: number) => [...memory.keys()][index] ?? null,
        get length() { return memory.size; },
    },
});
const localMemory = new Map<string, string>();
const localStorageStub = {
    getItem: (key: string) => localMemory.get(key) ?? null,
    setItem: (key: string, value: string) => { localMemory.set(key, value); },
    removeItem: (key: string) => { localMemory.delete(key); },
    clear: () => { localMemory.clear(); },
    key: (index: number) => [...localMemory.keys()][index] ?? null,
    get length() { return localMemory.size; },
};
if (typeof globalThis.window === 'undefined') {
    Object.defineProperty(globalThis, 'window', {
        configurable: true,
        value: {
            addEventListener: () => {},
            removeEventListener: () => {},
            dispatchEvent: () => true,
            localStorage: localStorageStub,
            sessionStorage: globalThis.sessionStorage,
            location: { search: '', pathname: '/', origin: 'http://localhost' },
        },
    });
}

const source = (id: string, format: string): CmSource => ({
    source_id: id,
    source_kind: 'structure_upload',
    format,
    sha256: 'a'.repeat(64),
    bytes: 1024,
    metadata: { target_id: id },
    created_at: '2026-08-09T12:00:00Z',
    authority_receipt: {
        schema_name: 'cm_source_authority_receipt',
        schema_version: 1,
        source_id: id,
        source_kind: 'structure_upload',
        content_sha256: 'a'.repeat(64),
        authority_kind: 'complex_snapshot_normalization',
        payload: { request_id: `request-${id}` },
        receipt_sha256: 'b'.repeat(64),
    },
});

const containsOption = (node: ReactTestInstance, text: string): boolean =>
    node.findAllByType('option').some((option) => option.props.children === text);

const hasText = (root: ReactTestInstance, text: string): boolean =>
    root.findAll((node) => node.props.children === text).length > 0;

const loadFrustratometerIntegration = async (): Promise<ModelIntegrationConfig> => ({
    model_id: 'pytorch_frustratometer', model_name: 'PyTorch Frustratometer', model_version: '0.1.0',
    stage_parameter: 'run_frustratometer', operator_label: 'Frustration analysis',
    checkpoint_label: 'AWSEM (pytorch-frustratometer 0.1.0)', model_summary: 'Canonical frustration analysis.',
    semantic_roles: ['analysis_authority'],
    workflows: {
        conformational_mapping: {
            default_enabled: true,
            enabled_summary: 'Compare canonical frustration landscapes across conformers.',
        },
    },
});

test('runtime policy overrides are executable only for Protenix', () => {
    assert.deepEqual(compileCmRuntimePolicy('protenix_v2_ensemble', false, 12, 240), {
        use_default_params: false,
        n_cycle: 12,
        n_step: 240,
    });
    assert.deepEqual(compileCmRuntimePolicy('protenix_v2_ensemble', true, 12, 240), { use_default_params: true });
    assert.deepEqual(compileCmRuntimePolicy('confornets', false, 12, 240), { use_default_params: true });
    assert.deepEqual(compileCmRuntimePolicy('external_import', false, 12, 240), { use_default_params: true });
    assert.deepEqual(compileCmRuntimePolicy('bioemu2_ensemble', false, 12, 240), { use_default_params: true });
});

test('rendered external import refresh clears stale IDs, filters formats, becomes ready, and submits exact payload', async () => {
    memory.clear();
    const submissions: CmSubmitRequest[] = [];
    const sources = [source('valid-mmcif', 'mmcif'), source('invalid-pdb', 'pdb')];
    const receipt: CmSubmitReceipt = {
        request_id: '11111111-1111-4111-8111-111111111111',
        job_id: '11111111-1111-4111-8111-111111111111',
        status: 'queued',
        backend: 'external_import',
        request_sha256: 'a'.repeat(64),
        coordinate_plan_sha256: 'b'.repeat(64),
        expected_cardinality: 1,
    };
    const services = {
        listSources: async () => sources,
        loadFrustratometerIntegration,
        submitRequest: async (payload: CmSubmitRequest) => {
            submissions.push(payload);
            return receipt;
        },
    };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    let renderer: ReactTestRenderer;

    await act(async () => {
        renderer = create(React.createElement(
            QueryClientProvider,
            { client },
            React.createElement(
                MemoryRouter,
                null,
                React.createElement(ConformationalMappingLauncher, {
                    initialValues: {
                        name: 'Imported structure',
                        notes: 'Preserve the imported state.',
                        backend: 'external_import',
                        registered_artifact_ids: ['stale-source'],
                        analysis_policy: {
                            sign_zero_epsilon: 0.002,
                            clash_detector_id: 'bms_clash',
                            clash_detector_version: '1',
                            outer_support_minimum: 0.8,
                            inner_support_minimum: 0.7,
                            sign_consistency_minimum: 0.6,
                            clash_free_minimum: 0.5,
                            rank_stability_minimum: 0.4,
                            minimum_common_ranked_universe_size: 11,
                        },
                    },
                    services,
                }),
            ),
        ));
        await new Promise<void>((resolve) => setTimeout(resolve, 25));
    });
    await act(async () => {
        await new Promise<void>((resolve) => setTimeout(resolve, 0));
    });

    const root = renderer!.root;
    const cachedTab = root.findAllByType('button').find((node) => node.props.children === 'Cached');
    assert.ok(cachedTab, 'cached source tab was not rendered');
    await act(async () => { cachedTab.props.onClick(); });
    assert.equal(hasText(root, 'stale-source'), false, 'stale persisted source ID was not cleared after refresh');
    assert.equal(hasText(root, 'valid-mmcif'), true);
    assert.equal(hasText(root, 'invalid-pdb'), false);
    assert.equal(hasText(root, 'Ready for typed admission'), false);

    const sourceButton = root.findAllByType('button').find((node) => hasText(node, 'valid-mmcif'));
    assert.ok(sourceButton, 'compatible source control was not rendered');
    await act(async () => {
        sourceButton.props.onClick();
    });
    assert.equal(
        hasText(root, 'Ready for typed admission'),
        true,
        root.findAll(() => true).flatMap((node) => node.children.filter((child): child is string => typeof child === 'string')).join(' | '),
    );
    const renderedText = root.findAll(() => true)
        .flatMap((node) => node.children.filter((child): child is string => typeof child === 'string'))
        .join(' | ');
    assert.match(renderedText, /analysis bms_clash\/1/);
    assert.match(renderedText, /support 0\.8\/0\.6/);

    const submit = root.findAllByType('button').find((node) =>
        node.props.children === 'Launch conformational mapping');
    assert.ok(submit, 'submit control was not rendered');
    assert.equal(submit.props.disabled, false);
    await act(async () => {
        submit.props.onClick();
        await new Promise<void>((resolve) => setImmediate(resolve));
    });

    assert.equal(submissions.length, 1);
    assert.deepEqual(submissions[0].registered_artifact_ids, ['valid-mmcif']);
    assert.equal(submissions[0].notes, 'Preserve the imported state.');
    assert.deepEqual(submissions[0].ordered_seeds, [0]);
    assert.equal(submissions[0].samples_per_seed, 1);
    assert.deepEqual(submissions[0].runtime_policy, { use_default_params: true });
    assert.deepEqual(submissions[0].analysis_policy, {
        sign_zero_epsilon: 0.000001,
        clash_detector_id: 'bms_clash',
        clash_detector_version: '1',
        outer_support_minimum: 0.8,
        inner_support_minimum: 0.6,
        sign_consistency_minimum: 0.8,
        clash_free_minimum: 0.9,
        rank_stability_minimum: 0.6,
        minimum_common_ranked_universe_size: 3,
    });
    assert.equal('registered_snapshot_id' in submissions[0], false);
    assert.equal(submissions[0].frustratometer_requiredness, 'disabled');
    assert.equal('frustratometer_settings' in submissions[0], false);
    assert.equal('frustratometer_selection' in submissions[0], false);

    await act(async () => { renderer!.unmount(); });
    client.clear();
});


test('rendered pasted sequence canonicalizes bytes, rejects invalid residues, and selects the returned handle', async () => {
    memory.clear();
    const registered: Array<{ kind: string; bytes: string; name: string; metadata: Record<string, unknown> }> = [];
    const available: CmSource[] = [];
    const returned: CmSource = {
        source_id: 'cm_src_sequence_returned',
        source_kind: 'protein_sequence',
        format: 'fasta',
        sha256: 'c'.repeat(64),
        bytes: 4,
        metadata: { sequence: 'ACDE', target_id: 'cm_src_sequence_returned' },
    };
    const services = {
        listSources: async () => [...available],
        loadFrustratometerIntegration,
        registerSource: async (kind: string, file: File, metadata: Record<string, unknown>) => {
            registered.push({ kind, bytes: await file.text(), name: file.name, metadata });
            available.splice(0, available.length, returned);
            return returned;
        },
        submitRequest: async () => { throw new Error('submission is not part of this test'); },
    };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    let renderer: ReactTestRenderer;
    await act(async () => {
        renderer = create(React.createElement(
            QueryClientProvider,
            { client },
            React.createElement(
                MemoryRouter,
                null,
                React.createElement(ConformationalMappingLauncher, {
                    initialValues: { backend: 'confornets', ordered_seeds: [101, 202, 303] },
                    services,
                }),
            ),
        ));
        await new Promise<void>((resolve) => setTimeout(resolve, 0));
    });

    const root = renderer!.root;
    assert.ok(
        root.findAllByType('input').some((node) => node.props.type === 'number' && node.props.value === '101'),
        'ConforNets did not normalize cloned seed state to one explicit seed',
    );
    const sourceType = root.findAllByType('select').find((node) =>
        containsOption(node, 'Protein sequence'));
    assert.ok(sourceType, 'source-type selector was not rendered');
    await act(async () => { sourceType.props.onChange({ target: { value: 'protein_sequence' } }); });

    const sequenceBox = () => root.findAllByType('textarea').find((node) =>
        String(node.props.placeholder || '').startsWith('MQIFVKTL'))!;
    const registerButton = () => root.findAllByType('button').find((node) =>
        node.props.children === 'Register and select sequence')!;

    await act(async () => { sequenceBox().props.onChange({ target: { value: 'ACD*' } }); });
    await act(async () => { registerButton().props.onClick(); });
    assert.equal(registered.length, 0);
    assert.equal(
        root.findAllByProps({ role: 'alert' }).some((node) =>
            node.props.children === 'Paste one-letter protein residues only (ACDEFGHIKLMNPQRSTVWY); FASTA headers are not part of the registered sequence bytes.'),
        true,
    );

    await act(async () => { sequenceBox().props.onChange({ target: { value: ' ac d\nE ' } }); });
    await act(async () => {
        registerButton().props.onClick();
        await new Promise<void>((resolve) => setImmediate(resolve));
    });
    assert.deepEqual(registered, [{
        kind: 'protein_sequence',
        bytes: 'ACDE',
        name: 'protein-sequence.fasta',
        metadata: { name: 'protein-sequence.fasta' },
    }]);
    assert.equal(hasText(root, returned.source_id), true, 'returned sequence was not selected in the run record');
    await act(async () => { renderer!.unmount(); });
    client.clear();
});


test('rendered stale Protenix source handle remains blocked after registry refresh', async () => {
    memory.clear();
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    let renderer: ReactTestRenderer;
    await act(async () => {
        renderer = create(React.createElement(
            QueryClientProvider,
            { client },
            React.createElement(
                MemoryRouter,
                null,
                React.createElement(ConformationalMappingLauncher, {
                    initialValues: { backend: 'protenix_v2_ensemble', registered_snapshot_id: 'stale-snapshot' },
                    services: {
                        listSources: async () => [],
                        loadFrustratometerIntegration,
                        submitRequest: async () => { throw new Error('blocked request must not submit'); },
                    },
                }),
            ),
        ));
        await new Promise<void>((resolve) => setTimeout(resolve, 25));
    });
    const root = renderer!.root;
    const submit = root.findAllByType('button').find((node) =>
        node.props.children === 'Launch conformational mapping');
    assert.ok(submit);
    assert.equal(submit.props.disabled, true);
    assert.equal(hasText(root, 'Ready for typed admission'), false);
    await act(async () => { renderer!.unmount(); });
    client.clear();
});


test('default opt-in OFF allows submission without Frustratometer integration config and disables state comparison', async () => {
    memory.clear();
    const submissions: CmSubmitRequest[] = [];
    const sources = [source('valid-mmcif-no-frustra', 'mmcif')];
    const receipt: CmSubmitReceipt = {
        request_id: '22222222-2222-4222-8222-222222222222',
        job_id: '22222222-2222-4222-8222-222222222222',
        status: 'queued',
        backend: 'external_import',
        request_sha256: 'a'.repeat(64),
        coordinate_plan_sha256: 'b'.repeat(64),
        expected_cardinality: 1,
    };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    let renderer: ReactTestRenderer;
    await act(async () => {
        renderer = create(React.createElement(
            QueryClientProvider,
            { client },
            React.createElement(
                MemoryRouter,
                null,
                React.createElement(ConformationalMappingLauncher, {
                    initialValues: {
                        name: 'No frustra import',
                        backend: 'external_import',
                        registered_artifact_ids: ['valid-mmcif-no-frustra'],
                    },
                    services: {
                        listSources: async () => sources,
                        loadFrustratometerIntegration: async () => { throw new Error('integration offline'); },
                        inspectFrustratometerSource: async () => { throw new Error('inspection must not run when disabled'); },
                        submitRequest: async (payload: CmSubmitRequest) => {
                            submissions.push(payload);
                            return receipt;
                        },
                    },
                }),
            ),
        ));
        await new Promise<void>((resolve) => setTimeout(resolve, 25));
    });
    await act(async () => {
        await new Promise<void>((resolve) => setTimeout(resolve, 25));
    });
    await act(async () => {
        await new Promise<void>((resolve) => setTimeout(resolve, 0));
    });
    const root = renderer!.root;
    const toggle = root.findByProps({ 'aria-label': 'Run PyTorch Frustratometer' });
    assert.equal(toggle.props.checked, false);
    const submit = root.findAllByType('button').find((node) =>
        node.props.children === 'Launch conformational mapping');
    assert.ok(submit);
    assert.equal(
        submit.props.disabled,
        false,
        root.findAll(() => true).flatMap((node) => node.children.filter((child): child is string => typeof child === 'string')).join(' | '),
    );
    await act(async () => {
        submit.props.onClick();
        await new Promise<void>((resolve) => setImmediate(resolve));
    });
    assert.equal(submissions.length, 1);
    assert.equal(submissions[0].frustratometer_requiredness, 'disabled');
    assert.equal('frustratometer_settings' in submissions[0], false);
    assert.equal('frustratometer_selection' in submissions[0], false);
    assert.equal('state_landscape_comparison' in submissions[0], false);
    await act(async () => { renderer!.unmount(); });
    client.clear();
});


test('rendered BioEmu2 launcher defaults seeds=[42] and samples=16, submits exact bioemu2 payload, and omits bioemu2 on other backends', async () => {
    memory.clear();
    const submissions: CmSubmitRequest[] = [];
    const snapshotSource: CmSource = {
        source_id: 'snap-bioemu2',
        source_kind: 'complex_snapshot',
        format: 'json',
        sha256: 'c'.repeat(64),
        bytes: 2048,
        metadata: { target_ids: ['target-bio'] },
        created_at: '2026-12-01T00:00:00Z',
        authority_receipt: {
            schema_name: 'cm_source_authority_receipt',
            schema_version: 1,
            source_id: 'snap-bioemu2',
            source_kind: 'complex_snapshot',
            content_sha256: 'c'.repeat(64),
            authority_kind: 'complex_snapshot_normalization',
            payload: { target_ids: ['target-bio'], chain_ids: ['A', 'B'] },
            receipt_sha256: 'd'.repeat(64),
        },
    };
    const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    let renderer: ReactTestRenderer;
    await act(async () => {
        renderer = create(React.createElement(
            QueryClientProvider,
            { client },
            React.createElement(
                MemoryRouter,
                null,
                React.createElement(ConformationalMappingLauncher, {
                    initialValues: {
                        name: 'BioEmu2 ensemble run',
                        backend: 'protenix_v2_ensemble',
                        registered_snapshot_id: 'snap-bioemu2',
                    },
                    services: {
                        listSources: async () => [snapshotSource],
                        loadFrustratometerIntegration,
                        submitRequest: async (payload: CmSubmitRequest) => {
                            submissions.push(payload);
                            return {
                                request_id: `req-${submissions.length}`,
                                job_id: `req-${submissions.length}`,
                                status: 'queued',
                                backend: payload.backend,
                                request_sha256: 'a'.repeat(64),
                                coordinate_plan_sha256: 'b'.repeat(64),
                                expected_cardinality: 16,
                            };
                        },
                    },
                }),
            ),
        ));
        await new Promise<void>((resolve) => setTimeout(resolve, 25));
    });
    await act(async () => { await new Promise<void>((resolve) => setTimeout(resolve, 0)); });

    const root = renderer!.root;
    // Protenix submission must omit bioemu2
    const submitBtn = () => root.findAllByType('button').find((node) => node.props.children === 'Launch conformational mapping')!;
    await act(async () => {
        submitBtn().props.onClick();
        await new Promise<void>((resolve) => setImmediate(resolve));
    });
    assert.equal(submissions.length, 1);
    assert.equal(submissions[0].backend, 'protenix_v2_ensemble');
    assert.equal('bioemu2' in submissions[0], false);

    // Switch to BioEmu2 (All-Atom Ensemble)
    const bioBtn = root.findAllByType('button').find((node) => hasText(node, 'BioEmu2 (All-Atom Ensemble)'));
    assert.ok(bioBtn, 'BioEmu2 backend button was not rendered');
    await act(async () => { bioBtn.props.onClick(); });
    assert.equal(root.findByProps({ 'aria-label': 'Ordered seeds' }).props.value, '42');
    assert.equal(root.findByProps({ 'aria-label': 'Samples per seed' }).props.value, 16);
    // Opt-in exclude checkbox hidden when Frustratometer is OFF
    assert.equal(root.findAllByProps({ 'aria-label': 'Exclude physicality-rejected frames from Frustratometer' }).length, 0);

    // Add a contact constraint
    const addContactBtn = root.findAllByType('button').find((node) => node.props.children === 'Add contact');
    assert.ok(addContactBtn, 'Add contact button missing');
    await act(async () => { addContactBtn.props.onClick(); });
    await act(async () => {
        root.findByProps({ 'aria-label': 'Contact 1 residue A' }).props.onChange({ target: { value: '12' } });
        root.findByProps({ 'aria-label': 'Contact 1 residue B' }).props.onChange({ target: { value: '45' } });
        root.findByProps({ 'aria-label': 'Contact 1 max distance (Å)' }).props.onChange({ target: { value: '7.5' } });
    });

    await act(async () => {
        submitBtn().props.onClick();
        await new Promise<void>((resolve) => setImmediate(resolve));
    });
    assert.equal(submissions.length, 2);
    assert.equal(submissions[1].backend, 'bioemu2_ensemble');
    assert.equal(submissions[1].registered_snapshot_id, 'snap-bioemu2');
    assert.deepEqual(submissions[1].ordered_seeds, [42]);
    assert.equal(submissions[1].samples_per_seed, 16);
    assert.deepEqual(submissions[1].bioemu2, {
        mode: 'equilibrium',
        sampler_preset: 'default',
        num_steps: 200,
        batch_size: 4,
        precision: 'bf16-mixed',
        matmul_precision: 'high',
        physicality_filter_mode: 'high_quality',
        contacts: [{ chain_a: 'A', residue_a: 12, chain_b: 'B', residue_b: 45, max_distance_angstrom: 7.5 }],
        compute_pairwise_rmsd: true,
    });

    await act(async () => { renderer!.unmount(); });
    client.clear();
});


test('jobSubmissionTemplateState normalizes BioEmu2 drafts and strips bioemu2 on non-BioEmu2 backends', () => {
    const template = getDedicatedTemplateInitialValues('conformational_mapping');
    assert.ok(template);
    assert.deepEqual(template.bioemu2, {
        mode: 'equilibrium',
        sampler_preset: 'default',
        num_steps: 200,
        batch_size: 4,
        precision: 'bf16-mixed',
        matmul_precision: 'high',
        physicality_filter_mode: 'high_quality',
        contacts: [],
        compute_pairwise_rmsd: true,
    });
    const normalized = normalizeBioEmu2TemplateDraft({
        mode: 'structure',
        sampler_preset: 'physicality',
        num_steps: 100,
        batch_size: 8,
        precision: '32-true',
        matmul_precision: 'highest',
        physicality_filter_mode: 'no_filter',
        compute_pairwise_rmsd: false,
        contacts: [
            { chain_a: 'A', residue_a: 10, chain_b: 'B', residue_b: 20, max_distance_angstrom: 8, min_distance_angstrom: 2.5 },
            { chain_a: '', residue_a: 0, chain_b: 'B', residue_b: 20, max_distance_angstrom: -1 },
        ],
    });
    assert.deepEqual(normalized.contacts, [
        { chain_a: 'A', residue_a: 10, chain_b: 'B', residue_b: 20, max_distance_angstrom: 8, min_distance_angstrom: 2.5 },
    ]);
    const stripped = serializeConformationalMappingTemplateDraft('protenix_v2_ensemble', { backend: 'protenix_v2_ensemble', bioemu2: normalized });
    assert.equal('bioemu2' in stripped, false);
    const kept = serializeConformationalMappingTemplateDraft('bioemu2_ensemble', { backend: 'bioemu2_ensemble', bioemu2: normalized });
    assert.deepEqual(kept.bioemu2, normalized);
});
