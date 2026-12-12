import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';

vi.mock('../../src/components/MolstarViewer', () => ({
    default: ({ structureUrl, format }: { structureUrl: string; format: string }) => (
        <div data-mock-molstar={format} data-structure-url={structureUrl}>Mock Mol*</div>
    ),
}));

import {
    buildMolecularDynamicsCmCandidateRoute,
    buildMolecularDynamicsHandoffInitialValues,
    parseMolecularDynamicsHandoffRoute,
} from '../../src/components/gen2StartingStructureState';
import {
    molecularDynamicsSourceKey,
    parseMolecularDynamicsSourceRef,
} from '../../src/components/molecularDynamicsUiState';
import { MolecularDynamicsTemplate } from '../../src/components/MolecularDynamicsTemplate';
import { api } from '../../src/lib/api';

const REQ_UUID = '11111111-1111-4111-8111-111111111111';
const JOB_UUID = '22222222-2222-4222-8222-222222222222';
const SHA_HEX = 'a'.repeat(64);
const CATALOG_DIGEST = 'b'.repeat(64);
const PROFILE_SHA = 'c'.repeat(64);

let activeRoot: Root | null = null;
let activeHost: HTMLDivElement | null = null;

function mount(element: React.ReactElement): HTMLDivElement {
    activeHost = document.createElement('div');
    document.body.appendChild(activeHost);
    activeRoot = createRoot(activeHost);
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });
    act(() => {
        activeRoot!.render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>{element}</MemoryRouter>
            </QueryClientProvider>,
        );
    });
    return activeHost;
}

async function flushAsync(turns = 5): Promise<void> {
    for (let i = 0; i < turns; i += 1) {
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 10));
        });
    }
}

function makeCatalogResponse() {
    return {
        schema: 'bms.md.chemistry-profile-inventory.v1',
        catalog_digest: CATALOG_DIGEST,
        selectable_profile_ids: ['amber_ff19sb_opc_protein_v1'],
        count: 1,
        bounded: true,
        profiles: [
            {
                schema: 'bms.md.chemistry-profile.v1',
                id: 'amber_ff19sb_opc_protein_v1',
                version: '1.0.0',
                profile_sha256: PROFILE_SHA,
                display_name: 'AMBER ff19SB + OPC (Protein)',
                family: 'amber',
                assurance: 'curated_profile',
                legacy: false,
                automatic_preparation: true,
                inventory_class: 'selectable',
                availability_explanation: 'Ready',
                supported_engines: ['gromacs'],
                v1_preparation: { force_field: 'ff19SB', water_model: 'OPC' },
                launch_constraints: {
                    input_mode: 'structure',
                    replicas: 4,
                    engine: 'gromacs',
                    force_field: 'ff19SB',
                    water_model: 'OPC',
                    timestep_fs: 2,
                    temperature_k: 300,
                    pressure_bar: 1,
                    salt_molar: 0.15,
                    padding_nm: 1,
                    max_production_steps: 50_000_000,
                    max_minimization_steps: 500_000,
                    max_nvt_steps: 5_000_000,
                    max_npt_steps: 5_000_000,
                },
                scientific_validation: {
                    validated: true,
                    lane: 'protein',
                    version: '1',
                    scope: { launch_scope: 'protein_aqueous', system_classes: ['protein'] },
                },
                states: {
                    installed: true,
                    runtime_validated: true,
                    scientifically_validated: true,
                    operator_enabled: true,
                    asset_probe_success: true,
                    selectable: true,
                },
                explicit_exclusions: [],
                runtime_identity: { runtime_id: 'gromacs-2026.2', runtime_version: '2026.2', sif_sha256: 'd'.repeat(64) },
            },
        ],
    };
}

function makeInspectResponse(requestId: string, candidateId: string, label: string) {
    return {
        schema_version: 'bms.md.starting-structure-inspection.v1',
        source_ref: { kind: 'cm_candidate', id: requestId, cm_candidate_id: candidateId },
        identity: {
            label,
            format: 'cif',
            size_bytes: 2048,
            sha256: SHA_HEX,
            pdb_id: null,
            producer_job_id: JOB_UUID,
            design_id: null,
        },
        viewer: {
            url: `/api/molecular-dynamics/starting-structures/cm_candidate/${requestId}/content?expected_sha256=${SHA_HEX}&selection=%7B%7D`,
            format: 'cif',
            sha256: SHA_HEX,
        },
        inspection: {
            model_count: 1,
            chains: ['A'],
            atom_count: 602,
            hetero_components: [],
            parser: { name: 'biopython', version: '1.84' },
        },
        admission: {
            state: 'profile_required',
            profile_id: null,
            code: 'MD_CHEMISTRY_PROFILE_REQUIRED',
            message: 'Select a chemistry profile for this starting structure.',
        },
    };
}

afterEach(() => {
    if (activeRoot) {
        act(() => {
            activeRoot!.unmount();
        });
        activeRoot = null;
    }
    if (activeHost) {
        activeHost.remove();
        activeHost = null;
    }
    vi.restoreAllMocks();
});

describe('CM candidate -> MD handoff route helpers and sourceRef validation', () => {
    it('builds and parses CM candidate MD handoff routes with optional label and validated relative return_to', () => {
        const route = buildMolecularDynamicsCmCandidateRoute(REQ_UUID, 'x0_s42_r0_f1', {
            label: 'Cluster 2 medoid',
            returnTo: `/designs/${JOB_UUID}?cm_candidate_id=x0_s42_r0_f1`,
        });
        expect(route.startsWith('/submit?')).toBe(true);
        const url = new URL(route, 'https://bms.local');
        expect(url.searchParams.get('template')).toBe('molecular_dynamics');
        expect(url.searchParams.get('source_cm_request_id')).toBe(REQ_UUID);
        expect(url.searchParams.get('source_cm_candidate_id')).toBe('x0_s42_r0_f1');
        expect(url.searchParams.get('source_cm_label')).toBe('Cluster 2 medoid');
        expect(url.searchParams.get('return_to')).toBe(`/designs/${JOB_UUID}?cm_candidate_id=x0_s42_r0_f1`);

        const parsed = parseMolecularDynamicsHandoffRoute(url.search);
        expect(parsed.sourceCmRequestId).toBe(REQ_UUID);
        expect(parsed.sourceCmCandidateId).toBe('x0_s42_r0_f1');
        expect(parsed.sourceCmLabel).toBe('Cluster 2 medoid');
        expect(parsed.returnTo).toBe(`/designs/${JOB_UUID}?cm_candidate_id=x0_s42_r0_f1`);

        const initialValues = buildMolecularDynamicsHandoffInitialValues(parsed, null);
        expect(initialValues.source_cm_request_id).toBe(REQ_UUID);
        expect(initialValues.source_cm_candidate_id).toBe('x0_s42_r0_f1');
        expect(initialValues.source_cm_label).toBe('Cluster 2 medoid');
        expect(initialValues.md_return_to).toBe(`/designs/${JOB_UUID}?cm_candidate_id=x0_s42_r0_f1`);
        expect(initialValues.source_ref).toEqual({
            kind: 'cm_candidate',
            id: REQ_UUID,
            cm_candidate_id: 'x0_s42_r0_f1',
        });
    });

    it('strips unsafe returnTo in builder and rejects malformed CM handoff routes and sourceRefs', () => {
        const unsafeUrl = buildMolecularDynamicsCmCandidateRoute(REQ_UUID, 'cand_1', {
            returnTo: 'https://evil.example/phish',
        });
        expect(new URL(unsafeUrl, 'https://bms.local').searchParams.get('return_to')).toBeNull();

        const protoRel = buildMolecularDynamicsCmCandidateRoute(REQ_UUID, 'cand_1', {
            returnTo: '//evil.example/phish',
        });
        expect(new URL(protoRel, 'https://bms.local').searchParams.get('return_to')).toBeNull();

        const jobReturn = buildMolecularDynamicsCmCandidateRoute(REQ_UUID, 'cand_1', {
            returnTo: `/jobs/${JOB_UUID}`,
        });
        expect(parseMolecularDynamicsHandoffRoute(new URL(jobReturn, 'https://bms.local').search).returnTo).toBe(`/jobs/${JOB_UUID}`);

        expect(() => buildMolecularDynamicsCmCandidateRoute('not-a-uuid', 'cand_1')).toThrow();
        expect(() => buildMolecularDynamicsCmCandidateRoute(REQ_UUID, '   ')).toThrow();
        expect(() => parseMolecularDynamicsHandoffRoute(`?template=molecular_dynamics&source_cm_request_id=${REQ_UUID}`)).toThrow();
        expect(() => parseMolecularDynamicsHandoffRoute(`?template=molecular_dynamics&source_cm_candidate_id=cand_1`)).toThrow();
        expect(() => parseMolecularDynamicsHandoffRoute(`?template=molecular_dynamics&source_cm_request_id=${REQ_UUID}&source_cm_candidate_id=cand_1&return_to=https://evil.example`)).toThrow();

        expect(parseMolecularDynamicsSourceRef({ kind: 'cm_candidate', id: REQ_UUID, cm_candidate_id: 'cand_1' }, 'test')).toEqual({
            kind: 'cm_candidate',
            id: REQ_UUID,
            cm_candidate_id: 'cand_1',
        });
        expect(molecularDynamicsSourceKey({ kind: 'cm_candidate', id: REQ_UUID, cm_candidate_id: 'cand_1' }))
            .not.toBe(molecularDynamicsSourceKey({ kind: 'cm_candidate', id: REQ_UUID, cm_candidate_id: 'cand_2' }));
        expect(() => parseMolecularDynamicsSourceRef({ kind: 'cm_candidate', id: REQ_UUID }, 'test')).toThrow();
        expect(() => parseMolecularDynamicsSourceRef({ kind: 'rcsb', id: '1AKI', cm_candidate_id: 'cand_1' }, 'test')).toThrow();
    });
});

describe('MolecularDynamicsTemplate CM candidate handoff hydration', () => {
    it('pre-binds cm_candidate sourceRef, inspects it, pre-fills default job name, and renders emerald pinned-conformer banner with SHA-256 and Back link', async () => {
        vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
            if (url === '/api/molecular-dynamics/chemistry-profiles') {
                return { data: makeCatalogResponse() } as never;
            }
            return { data: [] } as never;
        });
        const postSpy = vi.spyOn(api, 'post').mockImplementation(async (url: string) => {
            if (url === '/api/molecular-dynamics/starting-structures/inspect') {
                return { data: makeInspectResponse(REQ_UUID, 'x0_s42_r0_f1', 'Ubiquitin BioEmu2 - x0_s42_r0_f1') } as never;
            }
            throw new Error(`Unexpected POST ${url}`);
        });

        const route = buildMolecularDynamicsCmCandidateRoute(REQ_UUID, 'x0_s42_r0_f1', {
            label: 'Cluster 2 medoid',
            returnTo: `/designs/${JOB_UUID}?cm_candidate_id=x0_s42_r0_f1`,
        });
        const initialValues = buildMolecularDynamicsHandoffInitialValues(
            parseMolecularDynamicsHandoffRoute(new URL(route, 'https://bms.local').search),
            null,
        );

        const host = mount(<MolecularDynamicsTemplate onBack={vi.fn()} initialValues={initialValues} />);
        await flushAsync();

        expect(postSpy).toHaveBeenCalledWith('/api/molecular-dynamics/starting-structures/inspect', {
            source_ref: {
                kind: 'cm_candidate',
                id: REQ_UUID,
                cm_candidate_id: 'x0_s42_r0_f1',
            },
            chemistry_profile_id: null,
        });

        const banner = host.querySelector('[data-bms-cm-candidate-banner="true"]');
        expect(banner).not.toBeNull();
        expect(banner!.className).toContain('emerald');
        expect(banner!.textContent).toContain('Pinned conformer');
        expect(banner!.textContent).toContain('Cluster 2 medoid');
        expect(banner!.textContent).toContain('x0_s42_r0_f1');
        expect(banner!.textContent).toContain('SHA-256 verified');
        expect(banner!.textContent).toContain(SHA_HEX);

        const backLink = banner!.querySelector('a');
        expect(backLink).not.toBeNull();
        expect(backLink!.getAttribute('href')).toBe(`/designs/${JOB_UUID}?cm_candidate_id=x0_s42_r0_f1`);

        const jobNameInput = Array.from(host.querySelectorAll('label'))
            .find((el) => el.textContent?.startsWith('Job name'))
            ?.querySelector('input') as HTMLInputElement | null;
        expect(jobNameInput?.value).toBe('MD - Cluster 2 medoid');
    });

    it('preserves user-edited job name across inspection completion and omits Back link when return_to is absent', async () => {
        let resolveInspect!: (value: unknown) => void;
        const inspectPromise = new Promise((resolve) => {
            resolveInspect = resolve;
        });
        vi.spyOn(api, 'get').mockImplementation(async (url: string) => {
            if (url === '/api/molecular-dynamics/chemistry-profiles') {
                return { data: makeCatalogResponse() } as never;
            }
            return { data: [] } as never;
        });
        vi.spyOn(api, 'post').mockImplementation(async (url: string) => {
            if (url === '/api/molecular-dynamics/starting-structures/inspect') {
                return inspectPromise as never;
            }
            throw new Error(`Unexpected POST ${url}`);
        });

        const route = buildMolecularDynamicsCmCandidateRoute(REQ_UUID, 'cand_9');
        const initialValues = buildMolecularDynamicsHandoffInitialValues(
            parseMolecularDynamicsHandoffRoute(new URL(route, 'https://bms.local').search),
            null,
        );

        const host = mount(<MolecularDynamicsTemplate onBack={vi.fn()} initialValues={initialValues} />);
        await flushAsync(2);

        const jobNameInput = Array.from(host.querySelectorAll('label'))
            .find((el) => el.textContent?.startsWith('Job name'))
            ?.querySelector('input') as HTMLInputElement;
        expect(jobNameInput.value).toBe('MD - cand_9');

        const nativeSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!;
        act(() => {
            nativeSetter.call(jobNameInput, 'My custom MD run');
            jobNameInput.dispatchEvent(new Event('input', { bubbles: true }));
        });
        expect(jobNameInput.value).toBe('My custom MD run');

        resolveInspect({ data: makeInspectResponse(REQ_UUID, 'cand_9', 'Server Label - cand_9') });
        await flushAsync();

        expect(jobNameInput.value).toBe('My custom MD run');
        const banner = host.querySelector('[data-bms-cm-candidate-banner="true"]');
        expect(banner).not.toBeNull();
        expect(banner!.textContent).toContain('SHA-256 verified');
        expect(banner!.querySelector('a')).toBeNull();
    });
});
