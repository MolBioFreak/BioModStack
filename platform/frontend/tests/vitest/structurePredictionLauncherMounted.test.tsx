import React from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { act } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import { JobSubmission } from '../../src/components/JobSubmission';
import { StructurePredictionTemplate } from '../../src/components/StructurePredictionTemplate';
import type { ResidueRef } from '../../src/structureViewer/contracts/structureIdentity.js';

const viewerState = vi.hoisted(() => ({
    lastProps: null as null | {
        structureUrl?: string;
        format?: string;
        sourceLabel?: string;
        selectedResidueRefs?: readonly ResidueRef[];
        onResidueRefClick?: (ref: ResidueRef) => void;
    },
}));

vi.mock('../../src/components/MolstarViewer', () => ({ default: () => null }));
vi.mock('../../src/components/EpitopeMolstarViewer', () => ({
    default: (props: any) => {
        viewerState.lastProps = props;
        return (
            <div
                data-testid="mock-epitope-viewer"
                data-format={props.format}
                data-selected-count={String(props.selectedResidueRefs?.length ?? 0)}
            />
        );
    },
}));
vi.mock('../../src/components/TargetAntigenSelector', () => ({
    TargetAntigenSelector: ({ onSelect }: { onSelect: (target: any) => void }) => (
        <button
            type="button"
            data-testid="mock-select-protenix-cif"
            onClick={() => onSelect({
                type: 'run',
                name: 'protenix_pred',
                url: '/api/jobs/job-protenix-1/structure-sources/file?artifact=0',
                document: { format: 'cif' },
            })}
        >
            Pick Protenix CIF
        </button>
    ),
}));
vi.mock('../../src/components/dashboard/IndependentProvisionPanel', () => ({
    WorkflowProvisionPanel: () => null,
    CatalogProvisionPanel: () => null,
}));
vi.mock('../../src/components/ModelIntegrationControl', () => ({
    ModelIntegrationControl: () => null,
    useModelIntegrationConfig: () => ({
        data: { workflows: { structure_prediction: { default_enabled: false } } },
        isFetching: false,
        isError: false,
    }),
}));
vi.mock('../../src/lib/useSystemStatus', () => ({
    useSystemStatus: () => ({
        data: { data: { gpus: [{ index: 0, name: 'RTX 5090', memory_total_mb: 32768 }] } },
        dataUpdatedAt: Date.now(),
        isError: false,
        isLoading: false,
    }),
}));

const SAMPLE_MMCIF = [
    'data_protenix_pred',
    'loop_',
    '_atom_site.group_PDB',
    '_atom_site.id',
    '_atom_site.label_atom_id',
    '_atom_site.label_alt_id',
    '_atom_site.label_comp_id',
    '_atom_site.label_asym_id',
    '_atom_site.label_seq_id',
    '_atom_site.pdbx_PDB_ins_code',
    '_atom_site.Cartn_x',
    '_atom_site.Cartn_y',
    '_atom_site.Cartn_z',
    '_atom_site.auth_seq_id',
    '_atom_site.auth_asym_id',
    '_atom_site.pdbx_PDB_model_num',
    'ATOM 1 CA . MET A 1 ? 1.0 2.0 3.0 10 AA 1',
    'ATOM 2 CA . CYS A 2 ? 2.0 3.0 4.0 11 AA 1',
    'ATOM 3 CA . ASP A 3 A 3.0 4.0 5.0 11 AA 1',
    'ATOM 4 CA . GLU A 4 ? 4.0 5.0 6.0 15 AA 1',
    '#',
].join(String.fromCharCode(10));

const oldAdapter = api.defaults.adapter;
const oldFetch = globalThis.fetch;
const oldCreateObjectURL = URL.createObjectURL;
const oldRevokeObjectURL = URL.revokeObjectURL;

let container: HTMLDivElement;
let root: Root;
let client: QueryClient;
let posts: any[] = [];
let colabfoldEndpointConfigurable = false;

async function settle(ms = 25) {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
}

function setInputValue(el: HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement, value: string) {
    const proto = el instanceof HTMLTextAreaElement
        ? HTMLTextAreaElement.prototype
        : el instanceof HTMLSelectElement
            ? HTMLSelectElement.prototype
            : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    setter?.call(el, value);
    el.dispatchEvent(new Event(el instanceof HTMLSelectElement ? 'change' : 'input', { bubbles: true }));
    if (!(el instanceof HTMLSelectElement)) {
        el.dispatchEvent(new Event('change', { bubbles: true }));
    }
}

function findButton(label: string, exact = false): HTMLButtonElement {
    const btn = Array.from(container.querySelectorAll('button')).find((b) => {
        const txt = (b.textContent || '').trim();
        return exact ? txt === label : txt.includes(label);
    });
    if (!btn) throw new Error(`Button not found: ${label}`);
    return btn as HTMLButtonElement;
}

async function mountElement(element: React.ReactElement, initialEntries: string[] = ['/submit']) {
    client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    await act(async () => {
        root.render(
            <QueryClientProvider client={client}>
                <MemoryRouter initialEntries={initialEntries}>
                    {element}
                </MemoryRouter>
            </QueryClientProvider>,
        );
    });
    await settle();
}

describe('StructurePredictionTemplate integrated launcher', () => {
    beforeEach(() => {
        posts = [];
        viewerState.lastProps = null;
        colabfoldEndpointConfigurable = false;
        localStorage.clear();
        sessionStorage.clear();
        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
        vi.spyOn(window, 'alert').mockImplementation(() => {});
        URL.createObjectURL = vi.fn(() => 'blob:mock-cif-preview');
        URL.revokeObjectURL = vi.fn();
        globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
            const url = String(input);
            if (url.includes('/api/user-sequences')) {
                return new Response('[]', { status: 200, headers: { 'Content-Type': 'application/json' } });
            }
            return new Response(SAMPLE_MMCIF, {
                status: 200,
                headers: {
                    'Content-Type': 'chemical/x-mmcif',
                    'Content-Disposition': 'attachment; filename="protenix_pred.cif"',
                },
            });
        }) as unknown as typeof fetch;
        api.defaults.adapter = async (config) => {
            const url = String(config.url || '');
            if (config.method === 'post' && url === '/api/jobs') {
                const body = JSON.parse(config.data);
                posts.push(body);
                return { data: { id: 'job-created-1' }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (url === '/api/msa/providers') {
                return {
                    data: {
                        items: [
                            { id: 'colabfold_api', label: 'ColabFold API', needs_key: false, configured: true, source: null, endpoint_configurable: colabfoldEndpointConfigurable, needs_controller: false, controller_enabled: false, ready: true, message: '' },
                            { id: 'neurosnap_api', label: 'Neurosnap API', needs_key: true, configured: true, source: 'saved', endpoint_configurable: false, needs_controller: false, controller_enabled: false, ready: true, message: '' },
                        ],
                    },
                    status: 200, statusText: 'OK', headers: {}, config,
                };
            }
            if (url === '/api/execution-targets') {
                return { data: [], status: 200, statusText: 'OK', headers: {}, config };
            }
            if (url === '/api/gpu/status') {
                return { data: { gpus: [{ index: 0, name: 'RTX 5090', memory_total_mb: 32768 }] }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (url === '/api/models/boltz2') {
                return { data: { params: [] }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (url === '/api/templates' || url === '/api/jobs' || url === '/api/models' || url.startsWith('/api/user-sequences')) {
                return { data: [], status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: { providers: {}, state: 'ready' }, status: 200, statusText: 'OK', headers: {}, config };
        };
    });

    afterEach(async () => {
        await act(async () => {
            root.unmount();
        });
        client?.clear();
        container.remove();
        api.defaults.adapter = oldAdapter;
        globalThis.fetch = oldFetch;
        URL.createObjectURL = oldCreateObjectURL;
        URL.revokeObjectURL = oldRevokeObjectURL;
        vi.restoreAllMocks();
    });

    it('imports extensionless mmCIF, syncs 2D/3D author residues, feeds Mutagenesis into batch without synthetic binder chain', async () => {
        await mountElement(<StructurePredictionTemplate onBack={() => {}} initialValues={{ boltz_use_msa: false, run_frustratometer: false }} />);

        // Open modal and import extensionless chemical/x-mmcif structure
        await act(async () => { findButton('Select Input / Import').click(); });
        await settle();
        await act(async () => { findButton('Import from PDB / mmCIF').click(); });
        await settle();
        await act(async () => {
            (container.querySelector('[data-testid="mock-select-protenix-cif"]') as HTMLButtonElement).click();
        });
        await settle(50);

        // Viewer gets format=cif and 2D strip shows author numbering including insertion code 11A
        expect(viewerState.lastProps?.format).toBe('cif');
        const btn11A = container.querySelector('button[data-author-res="11A"]') as HTMLButtonElement;
        expect(btn11A).not.toBeNull();
        expect(btn11A.dataset.seqIndex).toBe('3');

        // 2D click highlights in 3D viewer refs
        await act(async () => { btn11A.click(); });
        await settle();
        expect(viewerState.lastProps?.selectedResidueRefs).toEqual([
            expect.objectContaining({ authAsymId: 'AA', authSeqId: 11, insertionCode: 'A' }),
        ]);

        // 3D click highlights residue 15 (seqIndex 4) in 2D strip
        await act(async () => {
            viewerState.lastProps?.onResidueRefClick?.({ documentId: 'primary', authAsymId: 'AA', authSeqId: 15 });
        });
        await settle();
        const btn15 = container.querySelector('button[data-author-res="15"]') as HTMLButtonElement;
        expect(btn15.getAttribute('aria-pressed')).toBe('true');
        expect(viewerState.lastProps?.selectedResidueRefs).toHaveLength(2);

        // Mutagenesis panel starts collapsed; expand and generate Alanine Scan for selected positions
        const mutPanel = container.querySelector('[data-testid="structure-mutagenesis-panel"]')!;
        expect(mutPanel.querySelector('[aria-label="Mutagenesis modes"]')).toBeNull();
        await act(async () => {
            (mutPanel.querySelector('summary') as HTMLElement).click();
        });
        await settle();
        await act(async () => { findButton('Alanine Scan', true).click(); });
        await settle();
        await act(async () => { findButton('Generate Alanine Scan').click(); });
        await settle();
        await act(async () => { findButton('Replace Sequence Batch').click(); });
        await settle();

        // Submit stays in single-chain predict mode (no synthetic Batch Binder chain B)
        await act(async () => { findButton('Launch Prediction', true).click(); });
        await settle();
        expect(posts).toHaveLength(1);
        expect(posts[0].mode).toBe('predict');
        expect(posts[0].params.complex_components).toBeUndefined();
        expect(posts[0].params.binder_chains).toBeUndefined();
        expect(posts[0].params.sequence_batch_entries).toHaveLength(2);
        expect(window.alert).not.toHaveBeenCalled();
    });

    it('routes /submit?template=mutagenesis and legacy mutagenesis_variants clones into StructurePredictionTemplate with panel open', async () => {
        await mountElement(<JobSubmission />, ['/submit?template=mutagenesis']);
        await settle(40);
        const mutPanel = container.querySelector('[data-testid="structure-mutagenesis-panel"]');
        expect(mutPanel).not.toBeNull();
        expect(mutPanel!.querySelector('[aria-label="Mutagenesis modes"]')).not.toBeNull();

        // Now test cloning a legacy mutagenesis job with mutagenesis_variants
        await act(async () => { root.unmount(); });
        root = createRoot(container);
        localStorage.setItem('clonedJobData', JSON.stringify({
            name: 'Legacy Mut Job',
            model_id: 'esmfold2',
            mode: 'predict',
            params: {
                sequence: 'ACDEFGHIK',
                mutagenesis_variants: [
                    { name: 'C2A', sequence: 'AADEFGHIK', mutations: ['C2A'] },
                    { name: 'D3A', sequence: 'ACAEFGHIK', mutations: ['D3A'] },
                ],
            },
        }));
        await mountElement(<JobSubmission />, ['/submit']);
        await settle(50);
        const mutPanelClone = container.querySelector('[data-testid="structure-mutagenesis-panel"]');
        expect(mutPanelClone).not.toBeNull();
        expect(mutPanelClone!.querySelector('[aria-label="Mutagenesis modes"]')).not.toBeNull();
        expect(container.textContent).toContain('First: C2A');
    });

    it('keeps all 6 predictor cards stable in predict mode, supports Fold-CP batch/single Seed/bounds, and avoids No-MSA clamping', async () => {
        await mountElement(<StructurePredictionTemplate onBack={() => {}} initialValues={{ sequence: 'ACDEFGHIK', boltz_use_msa: false, run_frustratometer: false }} />);

        for (const label of ['Boltz-2', 'Protenix', 'ESMFold2', 'NVIDIA Fold-CP', 'Boltz API', 'Boltz + Protenix']) {
            const btn = findButton(label);
            expect(btn.disabled).toBe(false);
        }
        expect(container.textContent).not.toContain('Template-guided');

        // No-MSA explicit low recycling/sampling steps are preserved untouched (R11)
        const recyclingInput = container.querySelector('input[aria-label="Recycling Steps"]') as HTMLInputElement;
        const samplingInput = container.querySelector('input[aria-label="Sampling Steps"]') as HTMLInputElement;
        await act(async () => {
            setInputValue(recyclingInput, '1');
            setInputValue(samplingInput, '20');
        });
        await settle();
        await act(async () => { findButton('Launch Prediction', true).click(); });
        await settle();
        expect(posts).toHaveLength(1);
        expect(posts[0].params.boltz_recycling_steps).toBe(1);
        expect(posts[0].params.boltz_sampling_steps).toBe(20);

        // Switch to Boltz + Protenix in single-chain predict mode (R8)
        await act(async () => { findButton('Boltz + Protenix').click(); });
        await settle();
        expect(container.querySelector('[aria-label="Use native Protenix templates"]')).toBeNull();
        await act(async () => { findButton('Launch Prediction', true).click(); });
        await settle();
        expect(posts).toHaveLength(2);
        expect(posts[1].mode).toBe('predict');
        expect(posts[1].params.pred_method).toBe('boltz_protenix');

        // Switch to NVIDIA Fold-CP: batch visible, single Seed, bounds 1..16 & 1..500 (R9)
        await act(async () => { findButton('NVIDIA Fold-CP').click(); });
        await settle();
        expect(container.textContent).toContain('Sequence Matrix Batch');
        expect(container.querySelector('[data-testid="structure-mutagenesis-panel"]')).not.toBeNull();
        expect(container.querySelector('[aria-label="Boltz random seed"]')).toBeNull();
        const foldRecycling = container.querySelector('input[aria-label="Recycling Steps"]') as HTMLInputElement;
        const foldSampling = container.querySelector('input[aria-label="Sampling Steps"]') as HTMLInputElement;
        expect(foldRecycling.max).toBe('16');
        expect(foldSampling.max).toBe('500');
    });

    it('enforces MSA policy cleanup, endpoint_configurable gating, auto parallel-job guard, and geometry reset on sequence edit', async () => {
        await mountElement(<StructurePredictionTemplate onBack={() => {}} initialValues={{ sequence: 'ACDEFGHIK', boltz_use_msa: true, msa_provider: 'auto', num_parallel_jobs: 2, run_frustratometer: false }} />);

        // Expand MSA Quality Options: no dead local fieldset, no EnvDB sharding, host gated off
        await act(async () => { findButton('MSA Quality Options').click(); });
        await settle();
        expect(container.querySelector('fieldset[disabled]')).toBeNull();
        expect(container.textContent).not.toContain('Legacy local-search controls');
        expect(container.textContent).not.toContain('EnvDB Target Sharding');
        expect(container.textContent).not.toContain('ColabFold API Host');

        // Submitting auto + parallel jobs > 1 blocks with inline role=alert and zero window.alert
        await act(async () => { findButton('Launch Prediction', true).click(); });
        await settle();
        expect(posts).toHaveLength(0);
        expect(window.alert).not.toHaveBeenCalled();
        const alerts = Array.from(container.querySelectorAll('[role="alert"]')).map((el) => el.textContent || '');
        expect(alerts.some((msg) => msg.includes('single-job submissions'))).toBe(true);

        // Re-mount with endpoint_configurable=true -> ColabFold API Host appears
        colabfoldEndpointConfigurable = true;
        await act(async () => { root.unmount(); });
        root = createRoot(container);
        await mountElement(<StructurePredictionTemplate onBack={() => {}} initialValues={{ sequence: 'ACDEFGHIK', boltz_use_msa: true, msa_provider: 'auto', run_frustratometer: false }} />);
        await act(async () => { findButton('MSA Quality Options').click(); });
        await settle();
        expect(container.textContent).toContain('ColabFold API Host');

        // Editing primary sequence after importing a frozen target resets geometry to Flexible with inline status
        await act(async () => { root.unmount(); });
        root = createRoot(container);
        await mountElement(<StructurePredictionTemplate onBack={() => {}} initialValues={{
            sequence: 'MCDE',
            target_source: { type: 'upload', name: 'target.cif' },
            fixed_target_source_chains: 'AA',
            fixed_target_source_sequence: 'MCDE',
            boltz_target_geometry_mode: 'frozen',
            boltz_use_msa: false,
            run_frustratometer: false,
            complex_components: [
                { id: 'AA', type: 'protein', sequence: 'MCDE' },
                { id: 'B', type: 'ligand', ccd: 'ATP' },
            ],
        }} />);
        const primaryTextarea = container.querySelector('textarea') as HTMLTextAreaElement;
        await act(async () => { setInputValue(primaryTextarea, 'MCDA'); });
        await settle();
        const statusText = Array.from(container.querySelectorAll('[role="status"]')).map((el) => el.textContent || '').join(' ');
        expect(statusText).toContain('reset to Flexible');
    });
});
