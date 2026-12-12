import React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, type StructureMaterialization, type StructureSourceSelection } from '../../src/lib/api';
import {
    buildCmSourceStructureRef,
    continuationHref,
    isDeNovoDestination,
    isSubmitContinuationDestination,
    nativeSequenceInput,
    prepareDeNovoContinuation,
    prepareSequencePredictionContinuation,
    repeatDeNovoSettings,
    sequencePredictionHref,
} from '../../src/lib/deNovoContinuation';
import { deriveActiveSourceStructure } from '../../src/components/DeNovoNativeGenerationSettings';
import { withModel } from '../../src/components/DeNovoNativeSources';
import { NativeBinderGenerationResults } from '../../src/components/NativeBinderGenerationResults';
import { Rfd4RetainedStateContinuation } from '../../src/components/Rfd4RetainedStateContinuation';
import { SequenceContinuationWorkbenchHeader } from '../../src/components/SequenceContinuationWorkbenchHeader';
import ProtonPottsResultsView from '../../src/components/ProtonPottsResults';
import { ThemeProvider } from '../../src/components/ThemeProvider';
import { applyClonedJobDataAction } from '../../src/features/jobSubmission/jobSubmissionRouting';
import { buildWorkflowRequestPayload } from '../../src/features/jobSubmission/jobSubmissionRequestBuilder';
import { JobSubmission } from '../../src/features/jobSubmission/JobSubmissionView';

vi.mock('react-plotly.js', () => ({ default: () => <div data-plot /> }));
vi.mock('../../src/components/MolstarViewerImpl', () => ({ default: (props: any) => <div data-molstar={props.structureUrl} /> }));
vi.mock('../../src/components/EpitopeMolstarViewerImpl', () => ({ default: () => <div /> }));
vi.mock('../../src/components/ProteinModificationTemplate', () => {
    const Mock = (props: any) => <div data-protein-mod-template={JSON.stringify(props.initialValues ?? {})} />;
    return { default: Mock, ProteinModificationTemplate: Mock };
});
vi.mock('../../src/components/StructurePredictionTemplate', () => {
    const Mock = (props: any) => <div data-structure-pred-template={JSON.stringify(props.initialValues ?? {})} />;
    return { default: Mock, StructurePredictionTemplate: Mock };
});

let tree: ReactTestRenderer | undefined;
let client: QueryClient;
const originalAdapter = api.defaults.adapter;
const calls: Array<{ method: string; url: string; body: any }> = [];

const textOf = (node: any): string => (typeof node === 'string' ? node : (node?.children ?? []).map(textOf).join(''));

const flush = async () => {
    for (let i = 0; i < 8; i++) {
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 20));
        });
    }
};

function setBrowserUrl(url: string) {
    window.history.replaceState({}, '', url);
}

function mockMaterialization(overrides: Partial<StructureMaterialization> = {}): StructureMaterialization {
    return {
        path: 'inputs/structure-abc/selected.cif',
        format: 'cif',
        sha256: 'deadbeef',
        native_path: 'inputs/structure-abc/selected.cif',
        native_format: 'cif',
        native_sha256: 'deadbeef',
        original_path: 'inputs/structure-abc/selected.cif',
        original_sha256: 'deadbeef',
        model_number: 2,
        model_numbers: [1, 2],
        author_residues: [],
        source_positions: [
            { model_number: 2, auth_asym_id: 'T', label_asym_id: 'A' },
            { model_number: 2, auth_asym_id: 'B', label_asym_id: 'B' },
        ],
        source_identity: {
            owner_job_id: 'job-parent',
            producer_document: { binder_chains: ['B'], target_chains: ['T'] },
        },
        source_path: 'bms_results/job-parent/rfd4_proteina/out.cif',
        source_structure: {
            candidate: { kind: 'native_document', job_id: 'job-parent', artifact_id: 'art-1', model: 2 },
            path: 'inputs/structure-abc/selected.cif',
            expected_sha256: 'deadbeef',
            model_number: 2,
        },
        ...overrides,
    };
}

function JobSubmissionHarness() {
    return <JobSubmission />;
}

async function mount(element: React.ReactNode, route = '/') {
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity } } });
    await act(async () => {
        tree = create(
            <MemoryRouter initialEntries={[route]}>
                <QueryClientProvider client={client}>
                    <ThemeProvider>{element}</ThemeProvider>
                </QueryClientProvider>
            </MemoryRouter>,
        );
    });
    await flush();
}

beforeEach(() => {
    calls.length = 0;
    localStorage.clear();
    sessionStorage.clear();
    setBrowserUrl('/designs/job-parent');
});

afterEach(async () => {
    api.defaults.adapter = originalAdapter;
    if (tree) {
        await act(async () => {
            tree?.unmount();
        });
        tree = undefined;
    }
    client?.clear();
});

describe('Wave 3 Lane 2C: de novo identity & continuation handoffs (D1-D14)', () => {
    it('D1: redesign continuation builds valid RFD4 condition_spec + native_sources without dead _redesign_source', async () => {
        const mat = mockMaterialization();
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            calls.push({ method: String(config.method ?? 'get'), url, body: config.data ? JSON.parse(String(config.data)) : undefined });
            if (url.includes('/api/files/materialize-structure')) {
                return { data: mat, status: 200, statusText: 'OK', headers: {}, config };
            }
            throw new Error(`Unexpected request: ${url}`);
        };

        const prepared = await prepareDeNovoContinuation(
            { candidate: { kind: 'native_document', job_id: 'job-parent', artifact_id: 'art-1', model: 2 }, model_number: 2 },
            'redesign',
        );
        expect(prepared).not.toHaveProperty('_redesign_source');
        expect(prepared.generator).toBe('rfd4_proteina');
        expect(prepared.native_recipe).toBe('protein_context');
        expect((prepared as any).native_sources).toEqual({ selected: mat.source_structure });
        expect((prepared as any).rfd4_request).toEqual({
            input: {
                kind: 'condition_spec',
                examples: [{
                    name: 'redesign',
                    sources: [{ slot: 'selected' }],
                    conditions: {
                        C_CRD: { true: [{ select: 'chain_id == "A"' }] },
                        C_SEQ: { true: [{ select: 'chain_id == "A"' }] },
                    },
                }],
            },
        });
    });

    it('D2: JobSubmission surfaces project-setup failure and invalid continuation instead of deadlocking', async () => {
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            calls.push({ method: String(config.method ?? 'get'), url, body: config.data });
            if (url.includes('/workflow-setups/')) {
                const err: any = new Error('Setup disabled');
                err.response = { status: 404, data: { detail: 'Project workflow setup unavailable' } };
                throw err;
            }
            if (url.includes('/api/models') || url.includes('/api/templates') || url.includes('/api/execution-targets') || url.includes('/api/jobs/templates')) {
                return { data: [], status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
        };

        // 1. Project setup error with valid continuation must NOT deadlock on Preparing selected structure
        const srcParam = encodeURIComponent(JSON.stringify({ job_id: 'job-parent', document: { artifact_id: 'art-1' } }));
        const route1 = `/submit?continuation=redesign&source_structure=${srcParam}&project_id=proj-1&setup_context_id=sc-1`;
        setBrowserUrl(route1);
        await mount(<JobSubmissionHarness />, route1);
        const body1 = textOf(tree!.toJSON());
        expect(body1).toContain('Project workflow setup is unavailable or invalid');
        expect(body1).not.toContain('Preparing selected structure');

        // 2. Unsupported continuation destination fails visibly with alert
        const route2 = `/submit?continuation=conformational_mapping&source_structure=${srcParam}`;
        setBrowserUrl(route2);
        await act(async () => { tree?.unmount(); tree = undefined; });
        await mount(<JobSubmissionHarness />, route2);
        const body2 = textOf(tree!.toJSON());
        expect(body2).toContain('Conformational Mapping continuations open /conformational-mapping directly');
        expect(isDeNovoDestination('conformational_mapping')).toBe(true);
        expect(isSubmitContinuationDestination('conformational_mapping')).toBe(false);

        // 3. Malformed JSON fails visibly with alert instead of throwing
        const route3 = '/submit?continuation=prediction&source_structure=%7Bbad-json';
        setBrowserUrl(route3);
        await act(async () => { tree?.unmount(); tree = undefined; });
        await mount(<JobSubmissionHarness />, route3);
        expect(textOf(tree!.toJSON())).toContain('Malformed source_structure JSON');
    });

    it('D3: explicit URL continuation overrides stale projectSetup.settings (including sequence_continuation)', async () => {
        const newMat = mockMaterialization({
            path: 'inputs/new-art/selected.cif',
            native_path: 'inputs/new-art/selected.cif',
            source_structure: { candidate: { kind: 'native_document', job_id: 'job-new', artifact_id: 'art-new', model: 2 }, path: 'inputs/new-art/selected.cif', model_number: 2 },
        });
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            calls.push({ method: String(config.method ?? 'get'), url, body: config.data });
            if (url.includes('/api/capabilities') || url.includes('/api/projects/capability')) {
                return { data: { enabled: true, projects_enabled: true }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (url.includes('/workflow-setups/')) {
                return {
                    data: {
                        project_id: 'proj-1',
                        setup_context_id: 'sc-1',
                        project_label: 'Demo Project',
                        experiment_label: 'Exp 1',
                        workflow_label: 'De Novo Design',
                        state: 'open',
                        field_errors: {},
                        diagnostics: {},
                        setup_destination: '/submit?template=protein_modification_experimental',
                        return_uri: '/projects/proj-1',
                        draft: {
                            sequence_continuation: true,
                            model_id: 'proteinmpnn',
                            mode: 'design',
                            source_structure: { job_id: 'job-stale', document: { artifact_id: 'art-stale' } },
                            input_structure: 'inputs/stale/old.cif',
                            custom_operator_note: 'keep-me',
                        },
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (url.includes('/api/files/materialize-structure')) {
                return { data: newMat, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (url.includes('/api/models') || url.includes('/api/templates') || url.includes('/api/execution-targets') || url.includes('/api/jobs/templates')) {
                return { data: [], status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
        };

        const srcParam = encodeURIComponent(JSON.stringify({ candidate: { kind: 'native_document', job_id: 'job-new', artifact_id: 'art-new', model: 2 }, model_number: 2 }));
        const route = `/submit?continuation=redesign&template=protein_modification_experimental&modification_mode=redesign_structure&source_structure=${srcParam}&project_id=proj-1&setup_context_id=sc-1`;
        setBrowserUrl(route);
        await mount(<JobSubmissionHarness />, route);
        const modEl = tree!.root.findAll((n) => typeof n.props?.['data-protein-mod-template'] === 'string')[0];
        expect(modEl).toBeDefined();
        const initialValues = JSON.parse(modEl.props['data-protein-mod-template']);
        expect(initialValues.source_structure.candidate.artifact_id).toBe('art-new');
        expect(initialValues.input_structure).toBe('inputs/new-art/selected.cif');
        expect(initialValues.native_sources.selected.candidate.artifact_id).toBe('art-new');
        expect(initialValues.custom_operator_note).toBe('keep-me');
    });

    it('D5: cold-open explicit model_number refuses silent fallback to wrong MODEL entry', async () => {
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            if (url.includes('generation-results')) {
                return {
                    data: {
                        model_id: 'rfd4_proteina',
                        total: 1,
                        offset: 0,
                        limit: 100,
                        receipt: {},
                        publication: {},
                        records: [{
                            candidate_key: 'pub:0',
                            candidate_ref: { kind: 'native_document', job_id: 'job-m', artifact_id: 'art-m', model: 1 },
                            structures: [{
                                artifact_id: 'art-m',
                                logical_path: 'rfd4_proteina/out.cif',
                                download_url: '/api/jobs/job-m/artifacts/art-m/download',
                                primary: true,
                                model: 1,
                                model_numbers: [1],
                            }],
                            metrics: { plddt: 0.9 },
                        }],
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
        };

        setBrowserUrl('/designs/job-m?artifact_id=art-m&model_number=2');
        await mount(<NativeBinderGenerationResults jobId='job-m' status='completed' artifactId='art-m' />, '/designs/job-m?artifact_id=art-m&model_number=2');
        const body = textOf(tree!.toJSON());
        expect(body).toContain('Requested native document is unavailable');
        expect(tree!.root.findAll((n) => n.props?.['aria-label'] === 'Continue exact native document')).toHaveLength(0);
    });

    it('D6: never auto-promotes primary:false relation doc and surfaces sequence-only Structure Prediction action', async () => {
        const seqRef = { kind: 'native_sequence' as const, job_id: 'job-seq', publication_ref: 'pub-1', native_output_id: 'pub-1:0' };
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            if (url.includes('generation-results')) {
                return {
                    data: {
                        model_id: 'rfd4_proteina',
                        total: 1,
                        offset: 0,
                        limit: 100,
                        receipt: {},
                        publication: {},
                        records: [{
                            candidate_key: 'pub-1:0',
                            candidate_ref: seqRef,
                            sequence: 'MKTAYIAK',
                            structures: [{
                                artifact_id: 'art-input-rel',
                                logical_path: 'rfd4_proteina/input.cif',
                                download_url: '/api/jobs/job-seq/artifacts/art-input-rel/download',
                                primary: false,
                                relation_role: 'input',
                                producer_field: 'input_structure',
                            }],
                            metrics: { score: 1.5 },
                        }],
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
        };

        setBrowserUrl('/designs/job-seq');
        await mount(<NativeBinderGenerationResults jobId='job-seq' status='completed' launchContextId='lc-seq' />, '/designs/job-seq');
        // Must NOT auto-promote input relation artifact to document continuation bar
        expect(tree!.root.findAll((n) => n.props?.['aria-label'] === 'Continue exact native document')).toHaveLength(0);
        const seqNav = tree!.root.findAll((n) => n.props?.['aria-label'] === 'Continue exact native sequence');
        expect(seqNav).toHaveLength(1);
        const link = seqNav[0].findByType('a');
        const parsedUrl = new URL(link.props.href, 'http://localhost');
        expect(parsedUrl.pathname).toBe('/submit');
        expect(parsedUrl.searchParams.get('continuation')).toBe('prediction');
        expect(parsedUrl.searchParams.get('launch_context_id')).toBe('lc-seq');
        expect(parsedUrl.searchParams.get('source_structure')).toBeNull();
        const payload = JSON.parse(parsedUrl.searchParams.get('source_sequence')!);
        expect(payload.candidate).toEqual(seqRef);
        expect(payload.sequence).toBe('MKTAYIAK');

        const prepared = prepareSequencePredictionContinuation(payload);
        expect(prepared.sequence).toBe('MKTAYIAK');
        expect(prepared.source_structure).toEqual({ candidate: seqRef });
        expect(prepared._source_sequence_only).toBe(true);
        expect((prepared.source_structure as any).path).toBeUndefined();

        const directHref = sequencePredictionHref(payload, { return_to: '/bms/designs/job-seq', launch_context_id: 'lc-seq' });
        expect(new URL(directHref, 'http://localhost').searchParams.get('return_to')).toBe('/designs/job-seq');
    });

    it('D7: LigandMPNN & ProtonPottsMPNN receive native mmCIF directly without PDB conversion; Caliby strips role aliases', () => {
        const cifMat = mockMaterialization();
        expect(nativeSequenceInput('ligandmpnn', cifMat, cifMat, 'ligand_aware')).toEqual({
            input_pdb: 'inputs/structure-abc/selected.cif',
            target_pdb: 'inputs/structure-abc/selected.cif',
        });
        expect(nativeSequenceInput('protonpottsmpnn', cifMat, cifMat, 'redesign')).toEqual({
            input_pdb: 'inputs/structure-abc/selected.cif',
            target_pdb: 'inputs/structure-abc/selected.cif',
        });
        // ProteinMPNN still requires PDB format
        expect(nativeSequenceInput('proteinmpnn', cifMat, cifMat, 'design')).toEqual({});

        // buildWorkflowRequest strips stray chain-role aliases on caliby_experimental fallback & attaches sanitized _return_to
        setBrowserUrl('/bms/submit?return_to=%2Fbms%2Fdesigns%2Fjob-parent%3Fartifact_id%3Dart-1');
        const req = buildWorkflowRequestPayload({
            isTemplateMode: false,
            templateDetail: null,
            selectedTemplateId: null,
            templateLaunchName: '',
            selectedModelId: 'caliby_experimental',
            selectedModeId: 'ensemble_design',
            selectedMode: null,
            nativeGenerationInventory: null,
            nativeBinderModeMissing: false,
            jobName: 'Caliby Run',
            params: {
                source_structure: cifMat.source_structure,
                ensembles: [{ ensemble_id: 'e1', states: [{ state_id: 's1', path: cifMat.native_path }] }],
                binder_chains: 'B',
                design_chain: 'B',
                designed_chains: ['B'],
                target_chains: 'A',
            },
            ligands: [],
            fampnnOverrides: {} as any,
            resolvedFrustratometerWorkflowId: null,
            runFrustratometer: false,
            frustratometerSettings: {} as any,
        });
        expect(req).not.toBeNull();
        expect(req!.params).not.toHaveProperty('binder_chains');
        expect(req!.params).not.toHaveProperty('design_chain');
        expect(req!.params).not.toHaveProperty('designed_chains');
        expect(req!.params).not.toHaveProperty('target_chains');
        expect(req!.params._return_to).toBe('/designs/job-parent?artifact_id=art-1');
    });

    it('D9: Conformational Mapping link matches CONTRACTS.md §6 with app-relative return_to under /bms/ mount', async () => {
        setBrowserUrl('/bms/designs/job-cm?native_candidate=pub:0&artifact_id=art-cm&model_number=2&launch_context_id=lc-cm');
        const source: StructureSourceSelection = {
            job_id: 'job-cm',
            document: { artifact_id: 'art-cm', target_state: 'holo' },
            model_number: 2,
        };
        const href = continuationHref(source, 'conformational_mapping');
        const parsed = new URL(href, 'http://localhost');
        expect(parsed.pathname).toBe('/bms/conformational-mapping');
        expect(parsed.searchParams.get('return_to')).toBe('/designs/job-cm?native_candidate=pub:0&artifact_id=art-cm&model_number=2&launch_context_id=lc-cm');
        expect(parsed.searchParams.get('launch_context_id')).toBe('lc-cm');
        const cmSource = JSON.parse(parsed.searchParams.get('source_structure')!);
        expect(cmSource).toEqual(buildCmSourceStructureRef(source));
        expect(cmSource.job_id).toBe('job-cm');
        expect(cmSource.artifact_id).toBe('art-cm');
        expect(cmSource.model_number).toBe(2);
        expect(cmSource.candidate).toEqual({ kind: 'native_document', job_id: 'job-cm', artifact_id: 'art-cm', target_state: 'holo', model: 2 });

        // Also verify NativeBinderGenerationResults renders the Conformational Mapping link
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            if (url.includes('generation-results')) {
                return {
                    data: {
                        model_id: 'rfd4_proteina',
                        total: 1,
                        offset: 0,
                        limit: 100,
                        receipt: {},
                        publication: {},
                        records: [{
                            candidate_key: 'pub:0',
                            candidate_ref: { kind: 'native_document', job_id: 'job-cm', artifact_id: 'art-cm', model: 2 },
                            structures: [{
                                artifact_id: 'art-cm',
                                logical_path: 'rfd4_proteina/cm.cif',
                                download_url: '/api/jobs/job-cm/artifacts/art-cm/download',
                                primary: true,
                                model: 2,
                            }],
                            metrics: { plddt: 0.92 },
                        }],
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
        };
        await mount(<NativeBinderGenerationResults jobId='job-cm' status='completed' artifactId='art-cm' launchContextId='lc-cm' />, '/bms/designs/job-cm?artifact_id=art-cm&model_number=2');
        const links = tree!.root.findAllByType('a');
        const cmLink = links.find((a) => textOf(a.props.children) === 'Conformational Mapping');
        expect(cmLink).toBeDefined();
        const cmUrl = new URL(cmLink!.props.href, 'http://localhost');
        expect(cmUrl.pathname).toBe('/bms/conformational-mapping');
        expect(cmUrl.searchParams.get('return_to')!.startsWith('/designs/job-cm?')).toBe(true);
        expect(cmUrl.searchParams.get('return_to')!.startsWith('/bms/')).toBe(false);
    });

    it('D10: ProtonPottsResults forwards launchContextId, artifactId, targetState and canonical sequence', async () => {
        const ppRef = { kind: 'native_sequence' as const, job_id: 'job-pp', publication_ref: 'pp-pub', native_output_id: 'pp-d1' };
        api.defaults.adapter = async (config) => {
            const url = String(config.url ?? '');
            if (url.includes('protonpotts')) {
                return {
                    data: {
                        contract: 'protonpottsmpnn_design.v1',
                        request: {
                            contract: 'protonpottsmpnn_design.v1',
                            options: { criteria: [], binder_chain: 'B', seed: 7, engine_options: {} },
                            source: { requested_path: 'inputs/src.cif', sha256: 'abc123' },
                        },
                        runtime: {},
                        source: {},
                        artifacts: [],
                        designs: [{
                            design_id: 'pp-d1',
                            native_design_id: 'pp-d1',
                            criteria_index: 0,
                            candidate_ref: ppRef,
                            native: {
                                canonical_sequence: 'GAVLIMFW',
                                extended_tokens: ['G', 'A', 'V'],
                                final_potts_energy: -12.4,
                                binder_chain: 'B',
                                scheme: 'default',
                                extended_vocab: true,
                                sample: 0,
                                seed_idx: 0,
                                site_rank: null,
                                center_res_id: null,
                                n_neighbours: null,
                                selective_energy: -3.2,
                                n_centers: null,
                                global_protonation_dH: 1.1,
                                placement_prob: null,
                                placement_entropy: null,
                                sequence_decoded_prob_score: null,
                                sequence_entropy: null,
                                combined_lambda: null,
                                repetitive_window_weight: null,
                                block_size: null,
                                neighbour_k: null,
                                max_mutations: null,
                                protonation_type: null,
                                method: null,
                                backend: null,
                                selective_source: null,
                                placement_label: null,
                                placement_region: null,
                                placement_by: null,
                                sweep_order: null,
                                center_res_ids: null,
                                center_protonation_types: null,
                                selective_energies: null,
                                energy_trajectory: null,
                            },
                        }],
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (url.includes('/api/execution-targets')) return { data: [], status: 200, statusText: 'OK', headers: {}, config };
            return { data: { id: 'protenix', modes: [], params: [] }, status: 200, statusText: 'OK', headers: {}, config };
        };
        setBrowserUrl('/designs/job-pp?target_state=pH7');
        await mount(<ProtonPottsResultsView job={{ id: 'job-pp', status: 'completed' }} launchContextId='lc-pp' />, '/designs/job-pp?target_state=pH7');
        const seqNav = tree!.root.findAll((n) => n.props?.['aria-label'] === 'Continue exact native sequence');
        expect(seqNav).toHaveLength(1);
        const seqHref = new URL(seqNav[0].findByType('a').props.href, 'http://localhost');
        expect(seqHref.searchParams.get('launch_context_id')).toBe('lc-pp');
        expect(JSON.parse(seqHref.searchParams.get('source_sequence')!).sequence).toBe('GAVLIMFW');
    });

    it('D11: deriveActiveSourceStructure tracks active slot edits/clears & withModel never injects model into CandidateDocument', () => {
        const orig: StructureSourceSelection = {
            job_id: 'job-1',
            document: { artifact_id: 'art-1', target_state: 'holo', model: 1 },
            model_number: 1,
        };
        const updated = withModel(orig, 2);
        expect(updated.model_number).toBe(2);
        expect(updated.document).toEqual({ artifact_id: 'art-1', target_state: 'holo' });
        expect((updated.document as any).model).toBeUndefined();

        const candSrc: StructureSourceSelection = {
            candidate: { kind: 'native_document', job_id: 'job-1', artifact_id: 'art-1', model: 1 },
            model_number: 1,
        };
        const candUpdated = withModel(candSrc, 3);
        expect(candUpdated.model_number).toBe(3);
        expect((candUpdated.candidate as any).model).toBe(3);

        // Active source follows slot change
        const active2 = deriveActiveSourceStructure(
            'rfd4_proteina',
            { input: { kind: 'annotated', slots: ['selected'] } },
            { selected: candUpdated, resume: { kind: 'file', path: 'ckpt.pt' } },
            { source_structure: candSrc, native_sources: { selected: candSrc } },
        );
        expect(active2).toEqual(candUpdated);

        // Removing slot or switching to unconditional clears source_structure
        expect(deriveActiveSourceStructure(
            'rfd4_proteina',
            { input: { kind: 'unconditional', name: 'x', chains: [] } },
            { selected: candUpdated },
            { source_structure: candSrc },
        )).toBeUndefined();
        expect(deriveActiveSourceStructure(
            'rfd4_proteina',
            { input: { kind: 'annotated', slots: ['selected'] } },
            { resume: { kind: 'file', path: 'ckpt.pt' } },
            { source_structure: candSrc },
        )).toBeUndefined();
    });

    it('D12: applyClonedJobDataAction and repeatDeNovoSettings preserve source_structure and launch/project query context', async () => {
        const src: StructureSourceSelection = { candidate: { kind: 'native_document', job_id: 'j-src', artifact_id: 'a-src', model: 2 }, model_number: 2 };
        for (const spec of [
            { model_id: 'boltz2', mode: 'predict', expectTemplate: 'structure_prediction' },
            { model_id: 'protenix', mode: 'complex', expectTemplate: 'structure_prediction' },
            { model_id: 'esmfold2', mode: 'predict', expectTemplate: 'structure_prediction' },
            { model_id: 'boltz_cp_experimental', mode: 'predict', expectTemplate: 'structure_prediction' },
            { model_id: 'opendde', mode: 'design_backbone', expectTemplate: null },
            { model_id: 'ligandmpnn', mode: 'ligand_aware', expectTemplate: null },
        ]) {
            let cloned: any = null;
            let bumped = 0;
            applyClonedJobDataAction(
                { name: 'Clone', model_id: spec.model_id, mode: spec.mode, source_structure: src, params: { sequence: 'ACDEF' } },
                {
                    setWizardMode: vi.fn(),
                    setSelectedTemplateId: vi.fn(),
                    setSelectedTemplateIdInternal: vi.fn(),
                    pendingTemplateRoute: { current: null },
                    setSelectedModelId: vi.fn(),
                    setSelectedModeId: vi.fn(),
                    setJobName: vi.fn(),
                    setClonedValues: (val: any) => { cloned = val; },
                    setParams: vi.fn(),
                    setDedicatedTemplateVersion: (fn: any) => { bumped = fn(bumped); },
                    setInitialReturnPolicy: vi.fn(),
                    setDraftExecutionPolicy: vi.fn(),
                    navigateDeNovo: vi.fn(),
                    setBinderInitialDraft: vi.fn(),
                    binderDraftRef: { current: undefined },
                    binderNativeDrafts: { current: {} },
                },
            );
            expect(cloned.source_structure).toEqual(src);
            if (spec.expectTemplate === 'structure_prediction') {
                expect(bumped).toBe(1);
            }
        }

        // repeatDeNovoSettings preserves launch_context_id, project_id, setup_context_id
        api.defaults.adapter = async (config) => ({
            data: { id: 'job-rep', name: 'RFD4 Run', model_id: 'rfd4_proteina', mode: 'generate', source_structure: src, params: { rfd4_request: {} } },
            status: 200, statusText: 'OK', headers: {}, config,
        });
        setBrowserUrl('/bms/designs/job-rep?project_id=p1&setup_context_id=s1');
        const repeatHref = await repeatDeNovoSettings('job-rep', { launch_context_id: 'lc-rep' });
        const u = new URL(repeatHref, 'http://localhost');
        expect(u.pathname).toBe('/bms/submit');
        expect(u.searchParams.get('launch_context_id')).toBe('lc-rep');
        expect(u.searchParams.get('project_id')).toBe('p1');
        expect(u.searchParams.get('setup_context_id')).toBe('s1');
        expect(u.searchParams.get('return_to')).toBe('/designs/job-rep?project_id=p1&setup_context_id=s1');
        expect(JSON.parse(localStorage.getItem('clonedJobData')!).source_structure).toEqual(src);
    });

    it('D13 + D14: Rfd4RetainedStateContinuation deletes stale model_number, preserves artifact_id/source_job_id, and SequenceContinuationWorkbenchHeader formats candidate labels', async () => {
        setBrowserUrl('/bms/designs/job-rfd4?model_number=9&native_candidate=old');
        await mount(
            <Rfd4RetainedStateContinuation
                jobId='job-rfd4'
                launchContextId='lc-rfd4'
                nativeScope='rfd4_proteina'
                candidate='cand-1'
                source={{ job_id: 'job-rfd4', document: { artifact_id: 'art-doc' } }}
                page={{
                    receipt: {},
                    publication: {},
                    total: 1,
                    offset: 0,
                    limit: 10,
                    records: [{ candidate_key: 'cand-1', relations: [{ artifact_id: 'state-art-1', scope: 'batch' }] }],
                    artifacts: [{ path: 'state_0.pt', role: 'sampling_state', artifact_id: 'state-art-1', source_path: 'bms_results/job-rfd4/state_0.pt', sha256: 'abc123' }],
                }}
            />,
            '/bms/designs/job-rfd4?model_number=9&native_candidate=old',
        );
        const select = tree!.root.findByType('select');
        await act(async () => {
            select.props.onChange({ target: { value: 'state-art-1' } });
        });
        const link = tree!.root.findByType('a');
        const href = new URL(link.props.href, 'http://localhost');
        const rfd4State = JSON.parse(href.searchParams.get('rfd4_state')!);
        expect(rfd4State.artifact_id).toBe('state-art-1');
        expect(rfd4State.source_job_id).toBe('job-rfd4');
        expect(href.searchParams.get('launch_context_id')).toBe('lc-rfd4');
        const retUrl = new URL(href.searchParams.get('return_to')!, 'http://localhost');
        expect(retUrl.pathname).toBe('/designs/job-rfd4');
        expect(retUrl.searchParams.get('model_number')).toBeNull();
        expect(retUrl.searchParams.get('launch_context_id')).toBe('lc-rfd4');
        expect(retUrl.searchParams.get('native_scope')).toBe('rfd4_proteina');

        // prepareDeNovoContinuation preserves artifact_id and source_job_id on rfd4_state resume slot
        const mat = mockMaterialization();
        api.defaults.adapter = async (config) => ({ data: mat, status: 200, statusText: 'OK', headers: {}, config });
        const preparedState = await prepareDeNovoContinuation(
            { candidate: { kind: 'native_document', job_id: 'job-rfd4', artifact_id: 'art-doc' } },
            'rfd4_state',
            rfd4State,
        );
        expect((preparedState as any).native_sources.resume).toMatchObject({
            kind: 'file',
            path: 'bms_results/job-rfd4/state_0.pt',
            artifact_id: 'state-art-1',
            source_job_id: 'job-rfd4',
            expected_sha256: 'abc123',
        });

        // SequenceContinuationWorkbenchHeader reads candidate artifact_id + model cleanly
        await act(async () => { tree?.unmount(); tree = undefined; });
        await mount(
            <SequenceContinuationWorkbenchHeader
                selectedModelId='ligandmpnn'
                selectedModeId='ligand_aware'
                onSelectModelMode={vi.fn()}
                sourceStructure={{ candidate: { kind: 'native_document', job_id: 'j1', artifact_id: 'art-badge-42', model: 3 } }}
            />,
        );
        expect(textOf(tree!.toJSON())).toContain('art-badge-42 · Model 3');
    });
});
