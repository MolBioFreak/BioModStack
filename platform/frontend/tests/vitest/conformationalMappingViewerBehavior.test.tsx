import assert from 'node:assert/strict';
import { test } from 'vitest';

import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import React from 'react';
import { act, create, type ReactTestInstance, type ReactTestRenderer } from 'react-test-renderer';
import { MemoryRouter, useLocation, useNavigate } from 'react-router-dom';

import { CmEvidencePage } from '../../src/components/conformationalMapping/CmEvidencePage.js';
import { ConformationalMappingViewer } from '../../src/components/conformationalMapping/ConformationalMappingViewer.js';
import type { CmFrustratometerSummary, CmResults } from '../../src/components/conformationalMapping/conformationalMappingApi.js';
import { CANONICAL_AMINO_ACIDS } from '../../src/components/conformationalMapping/conformationalMappingSemantics.js';

const sha = (letter: string) => letter.repeat(64);

type ProducerBackend = 'protenix_v2_ensemble' | 'opendde_v2_ensemble' | 'bioemu2_ensemble' | 'confornets';
type FrustraDataShape = 'global' | 'legacy' | 'legacy_mixed' | 'legacy_page_extra' | 'legacy_refetch_error';

const results = (
    count: number,
    backend: ProducerBackend = 'protenix_v2_ensemble',
    frustraDataShape: FrustraDataShape = 'global',
): CmResults => {
    const coordinates = Array.from({ length: count }, (_, index) => backend === 'confornets' ? ({
        backend, target_id: 'target-a', task: 'diversity', test_case_id: 'target-a', reference_id: null,
        run_index: 0, saved_step: 0, confornet_index: index, sample_index: 0,
    }) : backend === 'bioemu2_ensemble' ? ({
        backend, target_id: 'target-a', ordered_seed: 42, sample_index: index,
    }) : ({
        backend, target_id: 'target-a', ordered_seed: 101 + index, sample_index: index,
    }));
    const candidates = coordinates.map((backend_coordinates, index) => ({
        candidate_id: `candidate-${index + 1}`,
        backend_coordinates,
        authoritative_structure_path: `native/target-a/structure-${index + 1}.cif`,
        authoritative_structure_sha256: sha(String(index + 1)),
        sidecar_paths: backend === 'bioemu2_ensemble'
            ? [`native/target-a/seed_42/physicality-${index + 1}.json`]
            : [`native/target-a/confidence-${index + 1}.json`, `native/target-a/full-data-${index + 1}.json`],
    }));
    return {
        request_id: 'request-viewer', backend, status: 'completed',
        result_contract_id: backend === 'confornets'
            ? 'conformational_mapping_confornets_v1'
            : backend === 'opendde_v2_ensemble' ? 'conformational_mapping_opendde_v1' : backend === 'bioemu2_ensemble'
                ? 'conformational_mapping_bioemu2_v1'
                : 'conformational_mapping_protenix_v1',
        records: [{
            type: 'ensemble', key: 'primary', sha256: sha('a'), payload: {
                schema_name: 'cm_ensemble', schema_version: 1, request_id: 'request-viewer', request_sha256: sha('b'),
                source_snapshot_sha256: sha('c'), backend, runtime_identity: 'runtime',
                container_digest: `sha256:${sha('d')}`, checkpoint_sha256: sha('e'), feature_policy_sha256: sha('f'),
                expected_cardinality: count, expected_coordinates: coordinates, candidates,
                native_manifest_path: 'cm_native_artifacts_v1.json', native_manifest_sha256: sha('0'), warnings: [], omissions: [],
                terminal_status: 'complete', started_at: '2026-07-31T00:00:00Z', completed_at: '2026-07-31T00:01:00Z',
                resumable: true, resume_key: sha('9'),
            },
        }, {
            type: 'analysis', key: 'primary', sha256: sha('8'), payload: {
                schema_name: 'cm_analysis', schema_version: 1, formula_version: 'cm_analysis_v1',
                results: [{
                    source_row_key: 'target-a:A:1', status: 'robust',
                    identity: { target_id: 'target-a', entity_instance_id: 'target-a:A', auth_asym_id: 'A', auth_seq_id: 1, sequence_index: 1 },
                    expected_coordinate_count: Math.max(1, count), valid_coordinate_count: count,
                    components: {}, sort_keys: {},
                }],
                expected_strata: ['primary'], support_records: [], pair_ledger: [], exclusions: [], clash_records: [],
                ranking_policy: { name: 'test_fixture' },
            },
        }, ...(frustraDataShape === 'global' ? [{
            type: 'frustratometer_result_references', key: 'primary', sha256: sha('4'), payload: {
                schema_name: 'cm_frustratometer_result_references', schema_version: 1,
            },
        }] : [{
            type: 'landscape', key: 'candidate-1', sha256: sha('4'), payload: {
                schema_name: 'cm_frustration_landscape', schema_version: 1,
            },
        }]), ...candidates.map((candidate, index) => ({
            type: 'structure_map', key: candidate.candidate_id, sha256: sha('7'), payload: {
                schema_name: 'cm_structure_map', schema_version: 1, candidate_id: candidate.candidate_id,
                original_cif_sha256: candidate.authoritative_structure_sha256, source_sha256: sha('6'), normalized_pdb_sha256: sha('5'),
                source_format: 'mmcif', normalizer_version: 'test-fixture-v1', altloc_policy: 'highest_occupancy',
                rows: [{
                    entity_instance_id: `target-a:A:${index + 1}`, label_asym_id: 'A', auth_asym_id: 'A',
                    sequence_index: 1, status: 'mapped',
                }],
            },
        }))],
        artifacts: candidates.map((candidate, index) => ({
            artifact_id: `artifact-${index + 1}`, candidate_id: candidate.candidate_id, role: 'authoritative_cif',
            relative_path: candidate.authoritative_structure_path, sha256: candidate.authoritative_structure_sha256,
            bytes: 20, media_type: 'chemical/x-mmcif',
        })),
    };
};

const text = (node: ReactTestInstance): string => node.children.map((child) => typeof child === 'string' ? child : text(child)).join('');
const flush = async () => { for (let index = 0; index < 8; index += 1) await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)); }); };

const mount = async (
    candidateCount: number,
    backend: ProducerBackend = 'protenix_v2_ensemble',
    frustraDataShape: FrustraDataShape = 'global',
    search = '',
    unavailable: boolean | 'contradictory-candidate' = false,
    mutateResults?: (value: CmResults) => void,
    statusJobId: string | null = 'retry-job',
) => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    const captured: Array<{ primary: string; overlays: Array<{ id: string; structureUrl: string }> }> = [];
    const Workbench = (props: { structureUrl: string; overlayStructures?: Array<{ id: string; structureUrl: string }> }) => {
        captured.push({ primary: props.structureUrl, overlays: props.overlayStructures || [] });
        return <div data-workbench="stub" data-primary={props.structureUrl} data-overlays={JSON.stringify(props.overlayStructures || [])} />;
    };
    const frustraCaptured: Array<{ jobId: string }> = [];
    let locationSearch = '';
    let locationPath = '';
    let go: ReturnType<typeof useNavigate>;
    const LocationProbe = () => { const location = useLocation(); locationSearch = location.search; locationPath = location.pathname; go = useNavigate(); return null; };
    const legacyLandscapeRequests: Array<{ candidateId: string; offset: number; limit: number }> = [];
    const FrustraWorkbench = (props: { job: { id: string }; onBack?: () => void; backLabel?: string; onOpenJob?: (id: string) => void }) => {
        frustraCaptured.push({ jobId: props.job.id });
        return <div data-frustra-workbench="stub" data-job-id={props.job.id}><button onClick={() => props.onOpenJob?.('child-job')}>Test child route</button></div>;
    };
    const services = {
        getStatus: async () => ({
            request_id: 'request-viewer', backend, status: 'completed', job_id: statusJobId ?? '', job_status: 'completed',
            result_contract_id: backend === 'confornets'
                ? 'conformational_mapping_confornets_v1'
                : backend === 'opendde_v2_ensemble' ? 'conformational_mapping_opendde_v1' : backend === 'bioemu2_ensemble'
                    ? 'conformational_mapping_bioemu2_v1'
                    : 'conformational_mapping_protenix_v1', retry_eligible: false,
            progress: { phase: 'completed', completed_coordinates: candidateCount, expected_coordinates: candidateCount },
            failure_receipt: null,
        } as never),
        getProgress: async () => ({ progress: { phase: 'completed', completed_coordinates: candidateCount, expected_coordinates: candidateCount } } as never),
        getFailureReceipts: async () => [],
        getResults: async () => {
            if (unavailable === true) throw new Error('ancillary artifact unavailable');
            const value = results(candidateCount, backend, frustraDataShape);
            if (unavailable === 'contradictory-candidate') value.artifacts[0].sha256 = sha('f');
            mutateResults?.(value);
            return value;
        },
        getStateAnalysis: async () => {
            if (!unavailable) throw new Error('no normalized state projection in fixture');
            return {
                request_id: 'request-viewer', analysis_id: `cm_state_landscape_analysis_${'a'.repeat(32)}`,
                authority: { content_sha256: sha('a'), source_ensemble_sha256: sha('b'), source_landscape_sha256: sha('c'), source_structure_map_sha256: sha('d'), comparison_sha256: sha('e'), formula_version: 'cm_state_landscape_analysis_v1', formula_sha256: sha('f'), policy_sha256: sha('1') },
                comparison: { mode: 'pairwise', target_id: 'target-a', scope: 'all_within_target', reference_backend_coordinates: null, reference_candidate_id: null },
                counts: { pairs: 1, rows: 0, exclusions: 0 }, pairs: [{ pair_id: 'candidate-1__candidate-2', candidate_a_id: 'candidate-1', candidate_b_id: 'candidate-2' }], artifact: null,
            };
        },
        getStateAnalysisRows: async () => ({
            request_id: 'request-viewer', selected_analysis_id: `cm_state_landscape_analysis_${'a'.repeat(32)}`, offset: 0, limit: 50,
            applied_filters: { pair_id: 'candidate-1__candidate-2', candidate_id: null, entity_instance_id: null, auth_asym_id: null, sequence_start: null, sequence_end: null }, next_offset: null, rows: [],
        }),
        getLandscape: async (_requestId: string, candidateId: string, offset: number, limit: number) => {
            legacyLandscapeRequests.push({ candidateId, offset, limit });
            if (frustraDataShape === 'legacy_refetch_error' && legacyLandscapeRequests.length > 1) {
                throw new Error('landscape refetch failed');
            }
            return {
                ...(frustraDataShape === 'legacy_page_extra' ? { unexpected_page_field: 'reject-me' } : {}),
                request_id: 'request-viewer', candidate_id: candidateId, entity_instance_id: null,
                sequence_start: null, sequence_end: null, offset, limit, next_offset: null,
                rows: CANONICAL_AMINO_ACIDS.map((mutation_aa, index) => ({
                    candidate_id: frustraDataShape === 'legacy_mixed' && index === 1 ? 'candidate-foreign' : candidateId,
                    entity_instance_id: 'target-a:A', auth_asym_id: 'A', auth_seq_id: '1',
                    insertion_code: '', sequence_index: 1, wt: 'G', mutation_aa,
                    score: index === 0 ? -1.2 : index === 19 ? 0.7 : 0,
                    class: index === 0 ? 'high' : index === 19 ? 'minimally_frustrated' : 'neutral',
                    scoreable: true, status: 'ok', reason: null,
                    provenance: {
                        raw_csv_sha256: sha('1'),
                        checkpoint_sha256: sha('2'),
                        tool_sha256: sha('3'),
                        threshold_policy_sha256: sha('4'),
                    },
                })),
            } as never;
        },
        artifactUrl: (requestId: string, artifactId: string) => `/api/conformational-mapping/requests/${requestId}/artifacts/${artifactId}`,
    };
    let renderer: ReactTestRenderer;
    await act(async () => {
        renderer = create(
            <MemoryRouter initialEntries={[`/designs/retry-job${search}`]}><LocationProbe /><QueryClientProvider client={client}>
                <ConformationalMappingViewer requestId="request-viewer" services={services as never} Workbench={Workbench as never} FrustraWorkbench={FrustraWorkbench as never} />
            </QueryClientProvider></MemoryRouter>,
        );
    });
    await flush();
    return { renderer: renderer!, client, captured, frustraCaptured, legacyLandscapeRequests, search: () => locationSearch, pathname: () => locationPath, go: (to: number | string) => go(to as never) };
};

for (const fault of ['missing', 'invalid', 'foreign-source'] as const) {
    test(`candidate ${fault} mapping is local; siblings and native downloads survive`, async () => {
        const mounted = await mount(2, 'protenix_v2_ensemble', 'global', '', false, (value) => {
            const mapping = value.records.find((record) => record.type === 'structure_map' && record.key === 'candidate-2')!;
            if (fault === 'missing') {
                value.records = value.records.filter((record) => record !== mapping);
                value.section_errors = [{ type: 'structure_map', key: 'candidate-2', status: 'unavailable', detail: 'Mapping unavailable' }];
            } else if (fault === 'invalid') mapping.payload!.candidate_id = 'foreign-candidate';
            else mapping.payload!.original_cif_sha256 = sha('f');
        });
        assert.match(mounted.renderer.root.findByProps({ 'data-workbench': 'stub' }).props['data-primary'], /artifact-1$/);
        const click = async (label: string) => {
            await act(async () => mounted.renderer.root.findAllByType('button').find((node) => text(node) === label)!.props.onClick());
            await flush();
        };
        await act(async () => mounted.go('/designs/retry-job?cm_candidate_id=candidate-2'));
        await flush();
        await click('Residue mapping');
        assert.match(text(mounted.renderer.root), /Selected candidate mapping unavailable/);
        assert.doesNotMatch(text(mounted.renderer.root), /Structure-map identity and residue mapping/);
        assert.match(mounted.renderer.root.findByProps({ 'data-workbench': 'stub' }).props['data-primary'], /artifact-2$/);
        await click('Downloads');
        assert.equal(mounted.renderer.root.findAllByType('a').filter((node) => /\/artifacts\/artifact-/.test(node.props.href)).length, 2);
        assert.doesNotMatch(text(mounted.renderer.root), /Canonical result validation failed closed/);
        await act(async () => mounted.renderer.unmount());
        mounted.client.clear();
    });
}

for (const fault of ['foreign-request', 'invalid-ensemble'] as const) {
    test(`root ${fault} remains fenced`, async () => {
        const mounted = await mount(2, 'protenix_v2_ensemble', 'global', '', false, (value) => {
            if (fault === 'foreign-request') value.request_id = 'other-request';
            else value.records[0].payload!.source_snapshot_sha256 = 'not-a-hash';
        });
        assert.match(text(mounted.renderer.root), /Canonical result validation failed closed/);
        assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 0);
        await act(async () => mounted.renderer.unmount());
        mounted.client.clear();
    });
}

test('evidence paging replaces bounded rows, resets identity, and fences late/foreign/error pages', async () => {
    const client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    const artifact = { artifact_id: 'support-artifact', owner_kind: 'conformational_mapping', owner_id: 'request', role: 'support', schema_id: 'cm_support', schema_version: 1, content_sha256: sha('b'), size_bytes: 10000, row_count: 205, relative_path: 'support.json', media_type: 'application/json' };
    const record = { type: 'support', key: 'first', sha256: sha('a'), artifact };
    const calls: Array<[string, string, number, number]> = [];
    let release: (() => void) | undefined;
    let hold = false;
    let fault = '';
    const getPage = async (requestId: string, type: string, key: string, collection: string, offset = 0, limit = 100) => {
        calls.push([requestId, key, offset, limit]);
        if (hold) await new Promise<void>((resolve) => { release = resolve; });
        if (fault === 'error') throw new Error('Evidence storage unavailable');
        const total = key === 'empty' ? 0 : 205;
        return { request_id: fault === 'foreign' ? 'foreign' : requestId, record_type: type, record_key: key, sha256: record.sha256,
            artifact: fault === 'artifact' ? { ...artifact, content_sha256: sha('c') } : artifact,
            collection, key: collection, offset: fault === 'offset' ? offset + 1 : offset, limit, total_count: total,
            next_offset: offset + limit < total ? offset + limit : null,
            rows: Array.from({ length: Math.min(limit, Math.max(0, total - offset)) }, (_, index) => ({ identity: `${key}-row-${offset + index}`, score: null })),
        } as never;
    };
    const view = (requestId = 'request', key = 'first') => <QueryClientProvider client={client}><CmEvidencePage requestId={requestId} record={{ ...record, key }} collection="records" label="Support evidence" getPage={getPage} /></QueryClientProvider>;
    let renderer: ReactTestRenderer;
    await act(async () => { renderer = create(view()); });
    await flush();
    const click = async (label: string) => {
        await act(async () => renderer.root.findAllByType('button').find((node) => text(node) === label)!.props.onClick());
        await flush();
    };
    assert.match(text(renderer!.root), /100 loaded · 205 total · rows 1–100/);
    await click('Next page');
    assert.match(text(renderer!.root), /rows 101–200/);
    assert.equal(renderer!.root.findAllByType('td').some((node) => text(node) === 'first-row-0'), false);
    await click('Next page');
    assert.match(text(renderer!.root), /5 loaded · 205 total · rows 201–205/);
    assert.equal(renderer!.root.findAllByType('button').find((node) => text(node) === 'Next page')!.props.disabled, true);
    await click('Previous page');
    assert.match(text(renderer!.root), /rows 101–200/);
    hold = true;
    await act(async () => { renderer!.update(view('request', 'delayed')); });
    await flush();
    hold = false;
    await act(async () => { renderer!.update(view('new-request', 'second')); });
    await flush();
    assert.match(text(renderer!.root), /rows 1–100/);
    await act(async () => release!());
    await flush();
    assert.doesNotMatch(text(renderer!.root), /delayed-row/);
    assert.match(text(renderer!.root), /second-row-0/);
    await act(async () => { renderer!.update(view('new-request', 'empty')); });
    await flush();
    assert.match(text(renderer!.root), /0 loaded · 0 total/);
    assert.match(text(renderer!.root), /No records in this collection/);
    for (const mode of ['foreign', 'artifact', 'offset', 'error']) {
        fault = mode;
        await act(async () => { renderer!.update(view('new-request', mode)); });
        await flush();
        assert.equal(renderer!.root.findAllByProps({ role: 'alert' }).length, 1);
        assert.equal(renderer!.root.findAllByType('tbody').length, 0);
    }
    assert.ok(calls.every((call) => call[3] === 100));
    assert.ok(calls.some((call) => call[2] === 200));
    assert.deepEqual(calls.find((call) => call[1] === 'second'), ['new-request', 'second', 0, 100]);
    await act(async () => renderer!.unmount());
    client.clear();
});

test('mounted viewer manages governed alternative overlays across candidate cardinalities', async () => {
    const two = await mount(2);
    const initialWorkbenches = two.renderer.root.findAllByProps({ 'data-workbench': 'stub' });
    if (initialWorkbenches.length === 0) {
        const alerts = two.renderer.root.findAllByProps({ role: 'alert' }).map(text).join(' ');
        throw new Error(`viewer did not render workbench: ${alerts}`);
    }
    let workbench = initialWorkbenches[0];
    assert.equal(workbench.props['data-primary'], '/api/conformational-mapping/requests/request-viewer/artifacts/artifact-1');
    assert.deepEqual(JSON.parse(workbench.props['data-overlays']).map((item: { id: string }) => item.id), ['candidate-2']);
    assert.match(JSON.stringify(JSON.parse(workbench.props['data-overlays'])), /\/api\/conformational-mapping\/requests\/request-viewer\/artifacts\/artifact-2/u);

    const progressLens = two.renderer.root.findAllByType('button').find((node) => text(node) === 'Progress');
    const logsLens = two.renderer.root.findAllByType('button').find((node) => text(node) === 'Logs');
    const ensembleLens = two.renderer.root.findAllByType('button').find((node) => text(node) === 'Ensemble');
    assert.equal(progressLens?.props['aria-pressed'], true);
    assert.equal(logsLens?.props['aria-pressed'], false);
    assert.equal(ensembleLens?.props['aria-pressed'], true);
    await act(async () => logsLens?.props.onClick());
    assert.equal(two.renderer.root.findAllByType('button').find((node) => text(node) === 'Logs')?.props['aria-pressed'], true);

    const checkedAlternative = two.renderer.root.findAllByType('input').find((node) => node.props.checked === true);
    assert.ok(checkedAlternative);
    await act(async () => checkedAlternative.props.onChange({ target: { checked: false } }));
    await flush();
    workbench = two.renderer.root.findByProps({ 'data-workbench': 'stub' });
    assert.deepEqual(JSON.parse(workbench.props['data-overlays']), []);

    const candidateTwoButton = two.renderer.root.findAllByType('button').find((node) => text(node).includes('Candidate 2'));
    assert.ok(candidateTwoButton);
    await act(async () => candidateTwoButton.props.onClick());
    await flush();
    workbench = two.renderer.root.findByProps({ 'data-workbench': 'stub' });
    assert.equal(workbench.props['data-primary'], '/api/conformational-mapping/requests/request-viewer/artifacts/artifact-2');
    assert.deepEqual(JSON.parse(workbench.props['data-overlays']).map((item: { id: string }) => item.id), ['candidate-1']);
    await act(async () => two.renderer.unmount());
    two.client.clear();

    const one = await mount(1);
    workbench = one.renderer.root.findByProps({ 'data-workbench': 'stub' });
    assert.equal(workbench.props['data-primary'], '/api/conformational-mapping/requests/request-viewer/artifacts/artifact-1');
    assert.deepEqual(JSON.parse(workbench.props['data-overlays']), []);
    await act(async () => one.renderer.unmount());
    one.client.clear();

    const zero = await mount(0);
    assert.equal(zero.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 0);
    const alerts = zero.renderer.root.findAllByProps({ role: 'alert' }).map(text).join(' ');
    assert.match(alerts, /validation failed closed|candidate|cardinality/i);
    await act(async () => zero.renderer.unmount());
    zero.client.clear();
});

test('mounted CM result keeps ConforNets and global PyTorch Frustratometer data in sibling model views', async () => {
    const mounted = await mount(3, 'confornets');
    const candidateThree = mounted.renderer.root.findAllByType('button').find((node) => text(node).includes('Candidate 3'));
    assert.ok(candidateThree);
    await act(async () => candidateThree.props.onClick());
    const confornetsView = mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'ConforNets data');
    const frustraView = mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'PyTorch Frustratometer data');
    assert.equal(confornetsView?.props['aria-pressed'], true);
    assert.equal(frustraView?.props['aria-pressed'], false);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 1);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-frustra-workbench': 'stub' }).length, 0);
    await act(async () => frustraView?.props.onClick());
    await flush();
    const workbench = mounted.renderer.root.findByProps({ 'data-frustra-workbench': 'stub' });
    assert.equal(workbench.props['data-job-id'], 'retry-job');
    assert.equal(new URLSearchParams(mounted.search()).get('frustratometer_candidate'), 'candidate-3');
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 0);
    assert.equal(mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'ConforNets data')?.props['aria-pressed'], false);
    assert.equal(mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'PyTorch Frustratometer data')?.props['aria-pressed'], true);
    await act(async () => mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'ConforNets data')?.props.onClick());
    await flush();
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 1);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-frustra-workbench': 'stub' }).length, 0);
    await act(async () => mounted.renderer.unmount());
    mounted.client.clear();
});

test('mounted CM result with persisted landscape records and no frustratometer_result_references mounts FrustraWorkbench when job_id exists', async () => {
    const mounted = await mount(3, 'confornets', 'legacy');
    const candidateTwo = mounted.renderer.root.findAllByType('button').find((node) => text(node).includes('Candidate 2'));
    assert.ok(candidateTwo);
    await act(async () => candidateTwo.props.onClick());
    const frustraView = mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'PyTorch Frustratometer data');
    assert.ok(frustraView);

    await act(async () => frustraView.props.onClick());
    await flush();

    const workbench = mounted.renderer.root.findByProps({ 'data-frustra-workbench': 'stub' });
    assert.equal(workbench.props['data-job-id'], 'retry-job');
    assert.equal(new URLSearchParams(mounted.search()).get('frustratometer_candidate'), 'candidate-2');
    assert.equal(new URLSearchParams(mounted.search()).get('cm_candidate_id'), 'candidate-2');
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 0);
    assert.equal(mounted.legacyLandscapeRequests.length, 0);
    assert.doesNotMatch(text(mounted.renderer.root), /Persisted exact-20 PyTorch Frustratometer landscape/i);

    await act(async () => mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'ConforNets data')?.props.onClick());
    await flush();
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-frustra-workbench': 'stub' }).length, 0);
    assert.equal(new URLSearchParams(mounted.search()).get('cm_candidate_id'), 'candidate-2');
    assert.equal(new URLSearchParams(mounted.search()).has('frustratometer_candidate'), false);
    assert.match(mounted.renderer.root.findByProps({ 'data-workbench': 'stub' }).props['data-primary'], /artifact-2$/);

    const candidateThree = mounted.renderer.root.findAllByType('button').find((node) => text(node).includes('Candidate 3'));
    assert.ok(candidateThree);
    await act(async () => candidateThree.props.onClick());
    await act(async () => mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'PyTorch Frustratometer data')?.props.onClick());
    await flush();
    assert.equal(new URLSearchParams(mounted.search()).get('frustratometer_candidate'), 'candidate-3');
    assert.equal(new URLSearchParams(mounted.search()).get('cm_candidate_id'), 'candidate-3');
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-frustra-workbench': 'stub' }).length, 1);

    await act(async () => mounted.renderer.unmount());
    mounted.client.clear();
});

test('mounted persisted CM result without a job_id keeps a bounded PyTorch Frustratometer landscape view without global references', async () => {
    const mounted = await mount(1, 'confornets', 'legacy', '', false, undefined, null);
    const frustraView = mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'PyTorch Frustratometer data');
    assert.ok(frustraView);

    await act(async () => frustraView.props.onClick());
    await flush();

    assert.match(text(mounted.renderer.root), /Persisted exact-20 PyTorch Frustratometer landscape/i);
    assert.deepEqual(mounted.legacyLandscapeRequests, [{ candidateId: 'candidate-1', offset: 0, limit: 1000 }]);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-frustra-workbench': 'stub' }).length, 0);
    await act(async () => mounted.renderer.unmount());
    mounted.client.clear();
});

test('mounted persisted PyTorch Frustratometer view fails closed on mixed-candidate rows', async () => {
    const mounted = await mount(1, 'confornets', 'legacy_mixed', '', false, undefined, null);
    const frustraView = mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'PyTorch Frustratometer data');
    assert.ok(frustraView);

    await act(async () => frustraView.props.onClick());
    await flush();

    const alerts = mounted.renderer.root.findAllByProps({ role: 'alert' }).map(text).join(' ');
    assert.match(alerts, /selected candidate/i);
    assert.equal(mounted.renderer.root.findAllByType('table').length, 0);
    assert.doesNotMatch(text(mounted.renderer.root), /Landscape provenance identity/i);
    await act(async () => mounted.renderer.unmount());
    mounted.client.clear();
});

test('mounted persisted PyTorch Frustratometer view rejects an unexpected page-envelope field', async () => {
    const mounted = await mount(1, 'confornets', 'legacy_page_extra', '', false, undefined, null);
    const frustraView = mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'PyTorch Frustratometer data');
    assert.ok(frustraView);

    await act(async () => frustraView.props.onClick());
    await flush();

    const alerts = mounted.renderer.root.findAllByProps({ role: 'alert' }).map(text).join(' ');
    assert.match(alerts, /exact keys|page envelope/i);
    assert.equal(mounted.renderer.root.findAllByType('table').length, 0);
    assert.doesNotMatch(text(mounted.renderer.root), /Landscape provenance identity/i);
    await act(async () => mounted.renderer.unmount());
    mounted.client.clear();
});

test('mounted persisted PyTorch Frustratometer view suppresses retained data after a failed refetch', async () => {
    const mounted = await mount(1, 'confornets', 'legacy_refetch_error', '', false, undefined, null);
    const frustraView = mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'PyTorch Frustratometer data');
    assert.ok(frustraView);

    await act(async () => frustraView.props.onClick());
    await flush();
    assert.equal(mounted.renderer.root.findAllByType('table').length, 1);
    assert.match(text(mounted.renderer.root), /Landscape provenance identity/i);

    await act(async () => {
        await mounted.client.invalidateQueries({
            queryKey: ['cm-persisted-landscape', 'request-viewer', 'candidate-1', 0],
        });
    });
    await flush();

    const alerts = mounted.renderer.root.findAllByProps({ role: 'alert' }).map(text).join(' ');
    assert.match(alerts, /landscape refetch failed|unavailable/i);
    assert.equal(mounted.renderer.root.findAllByType('table').length, 0);
    assert.doesNotMatch(text(mounted.renderer.root), /Landscape provenance identity/i);
    await act(async () => mounted.renderer.unmount());
    mounted.client.clear();
});


test('CM exact URL candidate, handoff, history and canonical child context', async () => {
    const context = '&workspace_id=p&global_experiment_id=g&domain_experiment_id=d&global_experiment_revision_id=gr&domain_revision_id=dr';
    const mounted = await mount(3, 'confornets', 'global', '?frustratometer_candidate=candidate-2' + context);
    const click = async (label: string) => { await act(async () => mounted.renderer.root.findAllByType('button').find(n => text(n) === label)!.props.onClick()); await flush(); };
    assert.equal(mounted.renderer.root.findByProps({ 'data-frustra-workbench': 'stub' }).props['data-job-id'], 'retry-job');
    assert.equal(new URLSearchParams(mounted.search()).get('frustratometer_candidate'), 'candidate-2');
    await click('ConforNets data');
    assert.match(mounted.renderer.root.findByProps({ 'data-workbench': 'stub' }).props['data-primary'], /artifact-2$/);
    await act(async () => mounted.renderer.root.findAllByType('button').find(n => text(n).includes('Candidate 3'))!.props.onClick());
    await click('PyTorch Frustratometer data');
    assert.equal(new URLSearchParams(mounted.search()).get('frustratometer_candidate'), 'candidate-3');
    await act(async () => mounted.go(-1)); await flush();
    assert.equal(new URLSearchParams(mounted.search()).get('cm_candidate_id'), 'candidate-3');
    await act(async () => mounted.go(1)); await flush();
    await click('Test child route');
    assert.equal(mounted.pathname(), '/designs/child-job');
    assert.match(mounted.search(), /global_experiment_revision_id=gr/);
    assert.equal(new URLSearchParams(mounted.search()).has('frustratometer_candidate'), false);
    await act(async () => mounted.renderer.unmount()); mounted.client.clear();
});

test('CM exact native workbench remains addressable when the ancillary shell request fails', async () => {
    const mounted = await mount(2, 'confornets', 'global', '?result_model=pytorch_frustratometer&frustratometer_candidate=candidate-2', true);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-frustra-workbench': 'stub' }).length, 1);
    assert.match(mounted.renderer.root.findAllByProps({ role: 'alert' }).map(text).join(' '), /ancillary artifact unavailable/);
    assert.match(text(mounted.renderer.root), /State-landscape|State landscape|State analysis/i);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 0);
    await act(async () => mounted.renderer.unmount()); mounted.client.clear();
});

test('CM unavailable exact candidate never substitutes the first candidate', async () => {
    const mounted = await mount(2, 'confornets', 'global', '?result_model=confornets&cm_candidate_id=missing');
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 0);
    assert.match(mounted.renderer.root.findAllByProps({ role: 'alert' }).map(text).join(' '), /exact requested candidate is unavailable/);
    await act(async () => mounted.renderer.unmount()); mounted.client.clear();
});


test('CM contradictory selected candidate digest fails closed without substituting coordinates', async () => {
    const mounted = await mount(2, 'confornets', 'global', '?cm_candidate_id=candidate-1', 'contradictory-candidate');
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 0);
    assert.match(mounted.renderer.root.findAllByProps({ role: 'alert' }).map(text).join(' '), /validation failed closed/);
    await act(async () => mounted.renderer.unmount()); mounted.client.clear();
});


test('mounted viewer renders skipped Frustratometer run cleanly without analysis/landscape errors and disables Frustratometer view', async () => {
    const mounted = await mount(
        2,
        'protenix_v2_ensemble',
        'global',
        '?result_model=pytorch_frustratometer&frustratometer_candidate=candidate-1',
        false,
        (value) => {
            value.records = value.records.filter((r) =>
                r.type !== 'analysis'
                && r.type !== 'landscape'
                && r.type !== 'frustratometer_result_references'
                && r.type !== 'structure_map',
            );
            value.records.push(
                {
                    type: 'request',
                    key: 'primary',
                    sha256: sha('1'),
                    payload: { schema_name: 'cm_request', schema_version: 1, frustratometer_requiredness: 'disabled' },
                },
                {
                    type: 'frustratometer_summary',
                    key: 'cm_frustratometer_summary_v1',
                    sha256: sha('2'),
                    payload: {
                        schema_name: 'cm_frustratometer_summary',
                        schema_version: 1,
                        requiredness: 'disabled',
                        status: 'skipped',
                        total_candidates: 2,
                        selected_candidate_ids: [],
                        scored_candidate_ids: [],
                        skipped_candidate_ids: ['candidate-1', 'candidate-2'],
                        max_candidates: null,
                        selection_mode: 'all',
                        exclude_physicality_rejected: false,
                    },
                },
            );
        },
    );
    assert.equal(mounted.renderer.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 1);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-frustra-workbench': 'stub' }).length, 0);
    const skippedNotice = mounted.renderer.root.findByProps({ 'data-cm-frustratometer-status': 'skipped' });
    assert.match(text(skippedNotice), /PyTorch Frustratometer skipped for this run/);
    const skippedViewButton = mounted.renderer.root.findByProps({ 'data-cm-frustratometer-view': 'skipped' });
    assert.equal(skippedViewButton.props.disabled, true);

    const analysisTab = mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'Analysis')!;
    await act(async () => analysisTab.props.onClick());
    await flush();
    assert.equal(mounted.renderer.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.match(text(mounted.renderer.root), /PyTorch Frustratometer skipped for this run/);

    const mappingTab = mounted.renderer.root.findAllByType('button').find((node) => text(node) === 'Residue mapping')!;
    await act(async () => mappingTab.props.onClick());
    await flush();
    assert.equal(mounted.renderer.root.findAllByProps({ role: 'alert' }).length, 0);
    await act(async () => mounted.renderer.unmount());
    mounted.client.clear();

    // Also verify skipped detection purely via request.frustratometer_requiredness === disabled
    const viaRequest = await mount(
        2,
        'protenix_v2_ensemble',
        'global',
        '',
        false,
        (value) => {
            value.records = value.records.filter((r) =>
                r.type !== 'analysis'
                && r.type !== 'landscape'
                && r.type !== 'frustratometer_result_references'
                && r.type !== 'structure_map',
            );
            value.records.push({
                type: 'request',
                key: 'primary',
                sha256: sha('1'),
                payload: { schema_name: 'cm_request', schema_version: 1, frustratometer_requiredness: 'disabled' },
            });
        },
    );
    assert.equal(viaRequest.renderer.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.equal(viaRequest.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 1);
    assert.match(text(viaRequest.renderer.root), /PyTorch Frustratometer skipped for this run/);
    assert.equal(viaRequest.renderer.root.findByProps({ 'data-cm-frustratometer-view': 'skipped' }).props.disabled, true);
    await act(async () => viaRequest.renderer.unmount());
    viaRequest.client.clear();
});

test('mounted viewer renders partial Frustratometer coverage notice, scored views, and explicit unscored state for skipped candidates', async () => {
    const summary: CmFrustratometerSummary = {
        schema_name: 'cm_frustratometer_summary',
        schema_version: 1,
        requiredness: 'optional',
        status: 'partial',
        total_candidates: 4,
        selected_candidate_ids: ['candidate-1', 'candidate-3'],
        scored_candidate_ids: ['candidate-1', 'candidate-3'],
        skipped_candidate_ids: ['candidate-2', 'candidate-4'],
        max_candidates: 2,
        selection_mode: 'evenly_spaced',
        exclude_physicality_rejected: false,
    };
    const attachPartialSummary = (value: CmResults) => {
        value.records.push({
            type: 'frustratometer_summary',
            key: 'cm_frustratometer_summary_v1',
            sha256: sha('2'),
            payload: summary as unknown as Record<string, unknown>,
        });
    };
    const click = async (renderer: ReactTestRenderer, label: RegExp) => {
        const btn = renderer.root.findAllByType('button').find((node) => label.test(text(node)));
        assert.ok(btn, `button ${String(label)} missing`);
        await act(async () => btn.props.onClick());
        await flush();
    };

    const mounted = await mount(4, 'protenix_v2_ensemble', 'global', '', false, attachPartialSummary);
    const coverageNotice = mounted.renderer.root.findByProps({ 'data-cm-frustratometer-status': 'partial' });
    assert.match(text(coverageNotice), /PyTorch Frustratometer scored 2 of 4 candidates/);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-cm-candidate-frustra': 'scored' }).length, 2);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-cm-candidate-frustra': 'unscored' }).length, 2);

    // Scored candidate-1 opens FrustraWorkbench
    await click(mounted.renderer, /^PyTorch Frustratometer data$/);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-frustra-workbench': 'stub' }).length, 1);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-cm-frustratometer-unscored': 'true' }).length, 0);

    // Switch back, pick skipped candidate-2, open Frustratometer view -> explicit unscored state
    await click(mounted.renderer, /^Protenix V2 data$/);
    await click(mounted.renderer, /Candidate 2/);
    await click(mounted.renderer, /^PyTorch Frustratometer data$/);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-frustra-workbench': 'stub' }).length, 0);
    const unscored = mounted.renderer.root.findByProps({ 'data-cm-frustratometer-unscored': 'true' });
    assert.match(text(unscored), /Candidate not scored by PyTorch Frustratometer/i);
    assert.match(text(unscored), /candidate-2/);

    // Jump directly to scored candidate-3 -> mounts FrustraWorkbench
    await click(mounted.renderer, /Inspect scored candidate-3/);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-frustra-workbench': 'stub' }).length, 1);
    assert.equal(new URLSearchParams(mounted.search()).get('frustratometer_candidate'), 'candidate-3');
    await act(async () => mounted.renderer.unmount());
    mounted.client.clear();

    // Persisted-landscape-only partial run (no job_id, no global references)
    const persisted = await mount(4, 'protenix_v2_ensemble', 'legacy', '', false, attachPartialSummary, null);
    await click(persisted.renderer, /Candidate 2/);
    await click(persisted.renderer, /^PyTorch Frustratometer data$/);
    assert.equal(persisted.legacyLandscapeRequests.length, 0);
    assert.equal(persisted.renderer.root.findAllByProps({ 'data-cm-frustratometer-unscored': 'true' }).length, 1);
    await click(persisted.renderer, /Inspect scored candidate-1/);
    assert.deepEqual(persisted.legacyLandscapeRequests, [{ candidateId: 'candidate-1', offset: 0, limit: 1000 }]);
    assert.match(text(persisted.renderer.root), /Persisted exact-20 PyTorch Frustratometer landscape/i);
    await act(async () => persisted.renderer.unmount());
    persisted.client.clear();
});


test('mounted viewer renders BioEmu2 physicality badges without hiding rejected candidates and shows Stats Toolkit MDS panel', async () => {
    const mounted = await mount(
        3,
        'bioemu2_ensemble',
        'global',
        '',
        false,
        (value) => {
            value.records = value.records.filter((r) =>
                r.type !== 'analysis'
                && r.type !== 'landscape'
                && r.type !== 'frustratometer_result_references'
                && r.type !== 'structure_map',
            );
            const ensemblePayload = value.records.find((r) => r.type === 'ensemble')!.payload as Record<string, unknown>;
            const candidates = ensemblePayload.candidates as Array<Record<string, unknown>>;
            candidates[0].physicality = { status: 'passed', reason: null, mode: 'high_quality', checked: true };
            candidates[1].physicality = { status: 'rejected', reason: 'steric_clash', mode: 'high_quality', checked: true };
            candidates[2].physicality = { status: 'not_checked', reason: null, mode: 'no_filter', checked: false };
            value.records.push(
                {
                    type: 'request',
                    key: 'primary',
                    sha256: sha('1'),
                    payload: { schema_name: 'cm_request', schema_version: 1, frustratometer_requiredness: 'disabled' },
                },
                {
                    type: 'bioemu2_mds',
                    key: 'cm_bioemu2_mds_v1',
                    sha256: sha('2'),
                    payload: {
                        status: 'available',
                        stats_backend: 'stats_toolkit',
                        stats_tool_id: 'multivariate.distance_clustering',
                        stats_run: { run_id: 'bioemu2-stats-run-42', tool_id: 'multivariate.distance_clustering' },
                        candidate_ids: ['candidate-1', 'candidate-2', 'candidate-3'],
                        coordinates: [
                            { candidate_id: 'candidate-1', x: -0.75, y: 0.25, cluster_id: 0 },
                            { candidate_id: 'candidate-2', x: 0.5, y: -0.1, cluster_id: 1 },
                            { candidate_id: 'candidate-3', x: 0.25, y: -0.15, cluster_id: 1 },
                        ],
                        cluster_summary: {
                            cluster_count: 2,
                            silhouette: 0.71,
                            medoid_candidate_ids: ['candidate-1', 'candidate-2'],
                            cluster_sizes: { '0': 1, '1': 2 },
                        },
                    },
                },
            );
        },
    );

    assert.equal(mounted.renderer.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 1);
    // All 3 candidates (including rejected candidate-2) remain visible
    const candidateAside = mounted.renderer.root.findByProps({ 'aria-label': 'Canonical structural hypotheses in API order' });
    const asideText = text(candidateAside);
    assert.ok(asideText.includes('Physicality: Passed'));
    assert.ok(asideText.includes('Physicality: Rejected (steric_clash)'));
    assert.ok(asideText.includes('Physicality: Not checked'));
    assert.equal(candidateAside.findAllByProps({ 'data-cm-candidate-physicality': 'passed' }).length, 1);
    assert.equal(candidateAside.findAllByProps({ 'data-cm-candidate-physicality': 'rejected' }).length, 1);
    assert.equal(candidateAside.findAllByProps({ 'data-cm-candidate-physicality': 'not_checked' }).length, 1);

    // BioEmu2 Stats Toolkit MDS panel renders server summary, coordinates, Open in Stats link, and InlineStatsToolkitEmbed
    const mdsSection = mounted.renderer.root.findByProps({ 'data-cm-bioemu2-mds': 'available' });
    const mdsText = text(mdsSection);
    assert.ok(mdsText.includes('Status: available'));
    assert.ok(mdsText.includes('3 / 3 candidates'));
    assert.ok(mdsText.includes('0.71'));
    assert.ok(mdsText.includes('candidate-1, candidate-2'));
    assert.ok(mdsText.includes('Cluster 0: 1'));
    assert.ok(mdsText.includes('Cluster 1: 2'));
    assert.ok(mdsText.includes('MDS1 -0.750 · MDS2 0.250'));
    const openInStats = mdsSection.findByProps({ 'data-open-in-stats': 'true' });
    assert.ok(String(openInStats.props.href).endsWith('stats?run_id=bioemu2-stats-run-42'));
    assert.equal(mdsSection.findAllByProps({ 'data-inline-stats-toggle': 'true' }).length, 1);

    // Select rejected candidate-2 and verify CandidateNativeConfidence displays its physicality detail
    const cand2Btn = candidateAside.findAllByType('button').find((node) => text(node).includes('Candidate 2'))!;
    await act(async () => cand2Btn.props.onClick());
    await flush();
    const detailsNode = mounted.renderer.root.findAllByType('details').find((node) => text(node).includes('BioEmu2 physicality and native artifacts'))!;
    assert.ok(text(detailsNode).includes('Physicality: Rejected (steric_clash)'));
    await act(async () => detailsNode.props.onToggle({ currentTarget: { open: true } }));
    await flush();
    const physDetail = mounted.renderer.root.findByProps({ 'data-cm-bioemu2-physicality-detail': 'true' });
    assert.ok(text(physDetail).includes('steric_clash'));
    assert.ok(text(physDetail).includes('high_quality'));

    // Clicking candidate-3 in MDS grid selects candidate-3
    const point3 = mdsSection.findByProps({ 'data-cm-bioemu2-mds-point': 'candidate-3' });
    const point3Btn = point3.findByType('button');
    await act(async () => point3Btn.props.onClick());
    await flush();
    assert.equal(new URLSearchParams(mounted.search()).get('cm_candidate_id'), 'candidate-3');

    await act(async () => mounted.renderer.unmount());
    mounted.client.clear();
});

test('mounted viewer renders explicit unavailable notice for unavailable bioemu2_mds and alerts on invalid fallback coordinates', async () => {
    const unavailable = await mount(
        2,
        'bioemu2_ensemble',
        'global',
        '',
        false,
        (value) => {
            value.records = value.records.filter((r) =>
                r.type !== 'analysis'
                && r.type !== 'landscape'
                && r.type !== 'frustratometer_result_references'
                && r.type !== 'structure_map',
            );
            const ensemblePayload = value.records.find((r) => r.type === 'ensemble')!.payload as Record<string, unknown>;
            const candidates = ensemblePayload.candidates as Array<Record<string, unknown>>;
            candidates[0].physicality = { status: 'passed', reason: null, mode: 'high_quality', checked: true };
            candidates[1].physicality = { status: 'passed', reason: null, mode: 'high_quality', checked: true };
            value.records.push(
                {
                    type: 'request',
                    key: 'primary',
                    sha256: sha('1'),
                    payload: { schema_name: 'cm_request', schema_version: 1, frustratometer_requiredness: 'disabled' },
                },
                {
                    type: 'bioemu2_mds',
                    key: 'cm_bioemu2_mds_v1',
                    sha256: sha('2'),
                    payload: {
                        status: 'unavailable',
                        reason: 'stats_toolkit_unavailable',
                        stats_run: null,
                        candidate_ids: ['candidate-1', 'candidate-2'],
                        coordinates: [],
                    },
                },
            );
        },
    );
    assert.equal(unavailable.renderer.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.equal(unavailable.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 1);
    const mdsSection = unavailable.renderer.root.findByProps({ 'data-cm-bioemu2-mds': 'unavailable' });
    assert.equal(mdsSection.findAllByProps({ 'data-stats-unavailable': 'true' }).length, 1);
    const notice = mdsSection.findByProps({ 'data-cm-bioemu2-mds-unavailable': 'true' });
    assert.ok(text(notice).includes('Stats Toolkit is unavailable'));
    assert.ok(text(notice).includes('stats_toolkit_unavailable'));
    assert.equal(mdsSection.findAllByProps({ 'data-open-in-stats': 'true' }).length, 0);
    await act(async () => unavailable.renderer.unmount());
    unavailable.client.clear();

    // Malformed unavailable bioemu2_mds carrying fallback coordinates raises explicit alert while keeping 3D review
    const malformed = await mount(
        2,
        'bioemu2_ensemble',
        'global',
        '',
        false,
        (value) => {
            value.records = value.records.filter((r) =>
                r.type !== 'analysis'
                && r.type !== 'landscape'
                && r.type !== 'frustratometer_result_references'
                && r.type !== 'structure_map',
            );
            value.records.push(
                {
                    type: 'request',
                    key: 'primary',
                    sha256: sha('1'),
                    payload: { schema_name: 'cm_request', schema_version: 1, frustratometer_requiredness: 'disabled' },
                },
                {
                    type: 'bioemu2_mds',
                    key: 'cm_bioemu2_mds_v1',
                    sha256: sha('3'),
                    payload: {
                        status: 'unavailable',
                        reason: 'stats_toolkit_unavailable',
                        candidate_ids: ['candidate-1'],
                        coordinates: [{ candidate_id: 'candidate-1', x: 0, y: 0 }],
                    },
                },
            );
        },
    );
    assert.equal(malformed.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 1);
    assert.ok(malformed.renderer.root.findAllByProps({ role: 'alert' }).map(text).join(' ').includes('BioEmu2 MDS unavailable'));
    await act(async () => malformed.renderer.unmount());
    malformed.client.clear();
});


test('mounted viewer separates BioEmu2 rollout propagation from equilibrium hypotheses, navigates ordered time-axis steps, and renders Stats Toolkit convergence diagnostics', async () => {
    const x0Sha = sha('a');
    const mutateToRollout = (value: CmResults, convergencePayload?: Record<string, unknown>) => {
        value.records = value.records.filter((r) =>
            r.type !== 'analysis'
            && r.type !== 'landscape'
            && r.type !== 'frustratometer_result_references'
            && r.type !== 'structure_map',
        );
        const ensemblePayload = value.records.find((r) => r.type === 'ensemble')!.payload as Record<string, unknown>;
        const rolloutCoords = [0, 1, 2].map((step) => ({
            backend: 'bioemu2_ensemble',
            target_id: 'target-a',
            ordered_seed: 42,
            sample_index: 0,
            sampling_kind: 'propagation',
            propagation_mode: 'rollout',
            x0_index: 0,
            x0_source_sha256: x0Sha,
            x0_candidate_id: 'cm_be2_eq_cand_7',
            lag_time_ns: 10,
            step_index: step,
            time_ns: step * 10,
        }));
        ensemblePayload.sampling_kind = 'propagation';
        ensemblePayload.propagation = {
            propagation_mode: 'rollout',
            lag_time_ns: 10,
            rollout_steps: 2,
            x0_sources: [{
                x0_index: 0,
                source_id: 'cm_src_x0_eq',
                content_sha256: x0Sha,
                x0_candidate_id: 'cm_be2_eq_cand_7',
                x0_source_request_id: 'req-eq-prev',
                label: 'Active state x0',
            }],
        };
        ensemblePayload.expected_coordinates = rolloutCoords;
        const candidates = ensemblePayload.candidates as Array<Record<string, unknown>>;
        candidates.forEach((cand, idx) => {
            cand.backend_coordinates = rolloutCoords[idx];
            cand.physicality = { status: 'passed', reason: null, mode: 'high_quality', checked: true };
        });
        value.records.push({
            type: 'request',
            key: 'primary',
            sha256: sha('1'),
            payload: { schema_name: 'cm_request', schema_version: 1, frustratometer_requiredness: 'disabled' },
        });
        if (convergencePayload) {
            value.records.push({
                type: 'bioemu2_convergence',
                key: 'cm_bioemu2_convergence_v1',
                sha256: sha('4'),
                payload: convergencePayload,
            });
        }
    };

    const mounted = await mount(
        3,
        'bioemu2_ensemble',
        'global',
        '',
        false,
        (value) => mutateToRollout(value, {
            schema_name: 'cm_bioemu2_convergence',
            schema_version: 1,
            status: 'available',
            reason: null,
            minimum_frames: 12,
            lag_time_ns: 10,
            stats_backend: 'stats_toolkit',
            stats_tool_id: 'timeseries.convergence_diagnostics',
            stats_method_version: '1.0.0',
            stats_run: { run_id: 'conv-stats-run-77', tool_id: 'timeseries.convergence_diagnostics' },
            stats_runs: [{ run_id: 'conv-stats-run-77', tool_id: 'timeseries.convergence_diagnostics' }],
            analysis_run_id: 'ar-conv-77',
            rollouts: [
                {
                    rollout_id: 'x0_s42_r0',
                    target_id: 'target-a',
                    x0_index: 0,
                    x0_source_sha256: x0Sha,
                    x0_candidate_id: 'cm_be2_eq_cand_7',
                    ordered_seed: 42,
                    sample_index: 0,
                    n_frames: 13,
                    status: 'available',
                    reason: null,
                    stats_run: { run_id: 'conv-stats-run-77' },
                    autocorrelation_time: 1.5,
                    effective_sample_size: 8.2,
                    block_sem: 0.14,
                    converged: true,
                    diagnostics: { method: 'block_averaging' },
                },
            ],
            errors: [],
        }),
    );

    assert.equal(mounted.renderer.root.findAllByProps({ role: 'alert' }).length, 0);
    assert.equal(mounted.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 1);

    // Distinct propagation banner (never conflated with unordered equilibrium hypotheses banner)
    const banner = mounted.renderer.root.findByProps({ 'data-cm-propagation-banner': 'true' });
    assert.ok(text(banner).includes('Time-lagged BioEmu2 propagation'));
    assert.ok(!text(mounted.renderer.root).includes('Independent structural hypotheses with empirical backend confidence'));
    assert.equal(mounted.renderer.root.findAllByProps({ 'aria-label': 'Canonical propagation conformations in API order' }).length, 1);

    // Propagation timeline card displays mode, lag, x0 provenance, and ordered step chips
    const propSection = mounted.renderer.root.findByProps({ 'data-cm-bioemu2-propagation': 'rollout' });
    const propText = text(propSection);
    assert.ok(propText.includes('Sequential rollout'));
    assert.ok(propText.includes('10 ns'));
    assert.ok(propText.includes('Active state x0'));
    assert.ok(propText.includes('cm_be2_eq_cand_7'));
    assert.ok(propText.includes(x0Sha.slice(0, 12)));
    const stepChips = propSection.findAll((node) => node.type === 'button' && Boolean(node.props['data-cm-propagation-step-chip']));
    assert.deepEqual(stepChips.map((chip) => chip.props['data-step-index']), [0, 1, 2]);
    assert.deepEqual(stepChips.map((chip) => chip.props['data-time-ns']), ['0', '10', '20']);

    // Clicking step 2 chip selects candidate-3; clicking Previous step returns to step 1 (candidate-2)
    await act(async () => stepChips[2].props.onClick());
    await flush();
    assert.equal(new URLSearchParams(mounted.search()).get('cm_candidate_id'), 'candidate-3');
    const prevBtn = propSection.findByProps({ 'data-cm-propagation-prev-step': 'true' });
    await act(async () => prevBtn.props.onClick());
    await flush();
    assert.equal(new URLSearchParams(mounted.search()).get('cm_candidate_id'), 'candidate-2');

    // Controller-backed Stats Toolkit convergence diagnostics section
    const convSection = mounted.renderer.root.findByProps({ 'data-cm-bioemu2-convergence': 'available' });
    const convText = text(convSection);
    assert.ok(convText.includes('Status: available'));
    assert.ok(convText.includes('x0_s42_r0'));
    assert.ok(convText.includes('13'));
    assert.ok(convText.includes('1.5'));
    assert.ok(convText.includes('8.2'));
    assert.ok(convText.includes('0.14'));
    assert.ok(convText.includes('Converged'));
    assert.equal(convSection.findAllByProps({ 'data-cm-rollout-converged': 'true' }).length, 1);
    const openInStats = convSection.findByProps({ 'data-open-in-stats': 'true' });
    assert.ok(String(openInStats.props.href).endsWith('stats?run_id=conv-stats-run-77'));
    assert.equal(convSection.findAllByProps({ 'data-inline-stats-toggle': 'true' }).length, 1);

    await act(async () => mounted.renderer.unmount());
    mounted.client.clear();

    // Insufficient frames (< 12) notice rendered cleanly without fake stats
    const insufficient = await mount(
        3,
        'bioemu2_ensemble',
        'global',
        '',
        false,
        (value) => mutateToRollout(value, {
            schema_name: 'cm_bioemu2_convergence',
            schema_version: 1,
            status: 'unavailable',
            reason: 'insufficient_frames',
            minimum_frames: 12,
            lag_time_ns: 10,
            stats_backend: 'stats_toolkit',
            stats_tool_id: 'timeseries.convergence_diagnostics',
            stats_run: null,
            stats_runs: [],
            analysis_run_id: null,
            rollouts: [
                {
                    rollout_id: 'x0_s42_r0',
                    target_id: 'target-a',
                    x0_index: 0,
                    x0_source_sha256: x0Sha,
                    x0_candidate_id: 'cm_be2_eq_cand_7',
                    ordered_seed: 42,
                    sample_index: 0,
                    n_frames: 5,
                    status: 'insufficient_frames',
                    reason: 'insufficient_frames',
                    stats_run: null,
                    autocorrelation_time: null,
                    effective_sample_size: null,
                    block_sem: null,
                    converged: null,
                    diagnostics: null,
                },
            ],
            errors: [],
        }),
    );
    assert.equal(insufficient.renderer.root.findAllByProps({ role: 'alert' }).length, 0);
    const insSection = insufficient.renderer.root.findByProps({ 'data-cm-bioemu2-convergence': 'insufficient_frames' });
    assert.ok(text(insSection.findByProps({ 'data-cm-bioemu2-convergence-insufficient': 'true' })).includes('Minimum 12 frames'));
    assert.equal(insSection.findAllByProps({ 'data-cm-rollout-insufficient': 'true' }).length, 1);
    assert.equal(insSection.findAllByProps({ 'data-open-in-stats': 'true' }).length, 0);
    await act(async () => insufficient.renderer.unmount());
    insufficient.client.clear();

    // Unavailable Stats Toolkit notice rendered cleanly without fake stats
    const unavailable = await mount(
        3,
        'bioemu2_ensemble',
        'global',
        '',
        false,
        (value) => mutateToRollout(value, {
            schema_name: 'cm_bioemu2_convergence',
            schema_version: 1,
            status: 'unavailable',
            reason: 'stats_toolkit_unavailable',
            minimum_frames: 12,
            lag_time_ns: 10,
            stats_backend: 'stats_toolkit',
            stats_tool_id: 'timeseries.convergence_diagnostics',
            stats_run: null,
            stats_runs: [],
            analysis_run_id: null,
            rollouts: [],
            errors: [],
        }),
    );
    assert.equal(unavailable.renderer.root.findAllByProps({ role: 'alert' }).length, 0);
    const unavailSection = unavailable.renderer.root.findByProps({ 'data-cm-bioemu2-convergence': 'unavailable' });
    assert.equal(unavailSection.findAllByProps({ 'data-stats-unavailable': 'true' }).length, 1);
    assert.ok(text(unavailSection.findByProps({ 'data-cm-bioemu2-convergence-unavailable': 'true' })).includes('stats_toolkit_unavailable'));
    assert.equal(unavailSection.findAllByProps({ 'data-open-in-stats': 'true' }).length, 0);
    await act(async () => unavailable.renderer.unmount());
    unavailable.client.clear();

    // Malformed unavailable convergence record sneaking in fake stats alerts explicitly while keeping 3D review
    const malformed = await mount(
        3,
        'bioemu2_ensemble',
        'global',
        '',
        false,
        (value) => mutateToRollout(value, {
            schema_name: 'cm_bioemu2_convergence',
            schema_version: 1,
            status: 'unavailable',
            reason: 'stats_toolkit_unavailable',
            minimum_frames: 12,
            lag_time_ns: 10,
            stats_backend: 'stats_toolkit',
            stats_tool_id: 'timeseries.convergence_diagnostics',
            stats_run: null,
            stats_runs: [],
            analysis_run_id: null,
            rollouts: [
                {
                    rollout_id: 'x0_s42_r0',
                    target_id: 'target-a',
                    x0_index: 0,
                    x0_source_sha256: x0Sha,
                    x0_candidate_id: null,
                    ordered_seed: 42,
                    sample_index: 0,
                    n_frames: 13,
                    status: 'failed',
                    reason: 'stats_toolkit_unavailable',
                    stats_run: null,
                    autocorrelation_time: 1.5,
                    effective_sample_size: null,
                    block_sem: null,
                    converged: null,
                    diagnostics: null,
                },
            ],
            errors: [],
        }),
    );
    assert.equal(malformed.renderer.root.findAllByProps({ 'data-workbench': 'stub' }).length, 1);
    assert.ok(malformed.renderer.root.findAllByProps({ role: 'alert' }).map(text).join(' ').includes('BioEmu2 rollout convergence unavailable'));
    await act(async () => malformed.renderer.unmount());
    malformed.client.clear();

    // Endpoints propagation run mounts endpoints navigator without rollout step arrows
    const endpoints = await mount(2, 'bioemu2_ensemble', 'global', '', false, (value) => {
        value.records = value.records.filter((r) => r.type !== 'analysis' && r.type !== 'landscape' && r.type !== 'frustratometer_result_references' && r.type !== 'structure_map');
        const ensemblePayload = value.records.find((r) => r.type === 'ensemble')!.payload as Record<string, unknown>;
        const epCoords = [0, 1].map((sampleIdx) => ({
            backend: 'bioemu2_ensemble',
            target_id: 'target-a',
            ordered_seed: 42,
            sample_index: sampleIdx,
            sampling_kind: 'propagation',
            propagation_mode: 'endpoints',
            x0_index: 0,
            x0_source_sha256: x0Sha,
            x0_candidate_id: null,
            lag_time_ns: 25,
            step_index: 1,
            time_ns: 25,
        }));
        ensemblePayload.sampling_kind = 'propagation';
        ensemblePayload.propagation = {
            propagation_mode: 'endpoints',
            lag_time_ns: 25,
            rollout_steps: 1,
            x0_sources: [{
                x0_index: 0,
                source_id: 'cm_src_x0_ep',
                content_sha256: x0Sha,
                x0_candidate_id: null,
                x0_source_request_id: null,
                label: 'Holo endpoint x0',
            }],
        };
        ensemblePayload.expected_coordinates = epCoords;
        const candidates = ensemblePayload.candidates as Array<Record<string, unknown>>;
        candidates.forEach((cand, idx) => {
            cand.backend_coordinates = epCoords[idx];
            cand.physicality = { status: 'passed', reason: null, mode: 'high_quality', checked: true };
        });
        value.records.push({
            type: 'request',
            key: 'primary',
            sha256: sha('1'),
            payload: { schema_name: 'cm_request', schema_version: 1, frustratometer_requiredness: 'disabled' },
        });
    });
    assert.equal(endpoints.renderer.root.findAllByProps({ role: 'alert' }).length, 0);
    const epSection = endpoints.renderer.root.findByProps({ 'data-cm-bioemu2-propagation': 'endpoints' });
    assert.ok(text(epSection).includes('Endpoints'));
    assert.ok(text(epSection).includes('25 ns'));
    assert.ok(text(epSection).includes('Holo endpoint x0'));
    assert.ok(text(endpoints.renderer.root).includes('target-a · x0 #1 · seed 42 · sample 1 · t=25 ns'));
    assert.equal(epSection.findAllByProps({ 'data-cm-propagation-prev-step': 'true' }).length, 0);
    await act(async () => endpoints.renderer.unmount());
    endpoints.client.clear();

    // Equilibrium BioEmu2 run preserves exact equilibrium banner and does not mount propagation panel
    const equilibrium = await mount(2, 'bioemu2_ensemble', 'global', '', false, (value) => {
        value.records = value.records.filter((r) => r.type !== 'analysis' && r.type !== 'landscape' && r.type !== 'frustratometer_result_references' && r.type !== 'structure_map');
        value.records.push({
            type: 'request',
            key: 'primary',
            sha256: sha('1'),
            payload: { schema_name: 'cm_request', schema_version: 1, frustratometer_requiredness: 'disabled' },
        });
    });
    assert.equal(equilibrium.renderer.root.findAllByProps({ 'data-cm-propagation-banner': 'true' }).length, 0);
    assert.equal(equilibrium.renderer.root.findAllByProps({ 'data-cm-bioemu2-propagation-panel': 'true' }).length, 0);
    assert.ok(text(equilibrium.renderer.root).includes('Independent structural hypotheses'));
    await act(async () => equilibrium.renderer.unmount());
    equilibrium.client.clear();
});
