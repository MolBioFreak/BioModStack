import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const apiMocks = vi.hoisted(() => ({
    get: vi.fn(),
    post: vi.fn(),
}));

vi.mock('../../src/lib/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../src/lib/api')>();
    return {
        ...actual,
        api: { ...actual.api, get: apiMocks.get, post: apiMocks.post },
    };
});

import { MolecularDynamicsNativeSettings } from '../../src/components/MolecularDynamicsNativeSettings';
import { BinderMdInvocationEditor } from '../../src/components/BinderMdInvocationEditor';
import { BinderMdPreviewReview } from '../../src/components/BinderMdPreviewReview';
import type { MolecularDynamicsNativeDraft, MolecularDynamicsNativePreview } from '../../src/components/molecularDynamicsUiState';

let root: Root;
let container: HTMLDivElement;

function wrap(node: React.ReactNode) {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    return <QueryClientProvider client={qc}>{node}</QueryClientProvider>;
}

beforeEach(() => {
    apiMocks.get.mockReset();
    apiMocks.post.mockReset();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
});

afterEach(async () => {
    await act(async () => root.unmount());
    document.body.replaceChildren();
});

describe('MD native settings & binder handoff UI', () => {
    it('lazy-loads native-parameters from API and removes MDP key instead of writing empty string', async () => {
        apiMocks.get.mockResolvedValue({
            data: {
                manual_version: '2026.2',
                observed_runtime_version: '2026.2-dev',
                parameters: [
                    { key: 'integrator', section: 'Run control', type: 'enum', default: 'md', choices: ['md', 'steep'], description: 'Integrator' },
                    { key: 'nsteps', section: 'Run control', type: 'integer', default: '0', choices: [], description: 'Step count' },
                ],
            },
        });
        const updates: MolecularDynamicsNativeDraft[] = [];
        const draft: MolecularDynamicsNativeDraft = {
            schema_version: 'bms.md.launch-intent.v2',
            name: 'native',
            input: { kind: 'prepared', coordinates: 'a.gro', topology: 'a.top' },
            stages: [{ name: 'prod', mdp: { integrator: 'md', nsteps: 5000 } }],
            replicas: '1',
            random_seed: '7',
            execution: { ntmpi: 1, ntomp: 8, gpu_offload: 'auto', pin: 'on' },
        };
        await act(async () => {
            root.render(wrap(<MolecularDynamicsNativeSettings value={draft} onChange={(v) => updates.push(v)} />));
        });
        await vi.waitFor(() => {
            expect(apiMocks.get).toHaveBeenCalledWith('/api/molecular-dynamics/native-parameters');
            expect(container.textContent).toContain('2026.2');
        });

        // Clearing an MDP parameter input must unset the key rather than persisting ""
        const nstepsInput = Array.from(container.querySelectorAll('input')).find(
            (el) => el.value === '5000',
        ) as HTMLInputElement | undefined;
        expect(nstepsInput).toBeTruthy();
        await act(async () => {
            const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!;
            setter.call(nstepsInput, '');
            nstepsInput!.dispatchEvent(new Event('input', { bubbles: true }));
            nstepsInput!.dispatchEvent(new Event('change', { bubbles: true }));
        });
        expect(updates.length).toBeGreaterThan(0);
        expect(Object.hasOwn(updates[updates.length - 1].stages?.[0].mdp ?? {}, 'nsteps')).toBe(false);
    });

    it('BinderMdInvocationEditor renders display_name and disables non-selectable profiles', async () => {
        apiMocks.get.mockImplementation((url: string) => {
            if (url === '/api/molecular-dynamics/chemistry-profiles') {
                return Promise.resolve({
                    data: {
                        schema: 'bms.md.chemistry-profile-inventory.v1',
                        catalog_digest: 'a'.repeat(64),
                        selectable_profile_ids: ['amber_ff19sb_opc_protein_v1'],
                        count: 2,
                        bounded: true,
                        profiles: [
                            {
                                schema: 'bms.md.chemistry-profile.v1',
                                id: 'amber_ff19sb_opc_protein_v1',
                                profile_sha256: 'b'.repeat(64),
                                display_name: 'AMBER19SB + OPC (Protein)',
                                supported_engines: ['gromacs'],
                                launch_constraints: { replicas: 8, engine: 'gromacs' },
                                states: { selectable: true },
                                reasons: [],
                            },
                            {
                                schema: 'bms.md.chemistry-profile.v1',
                                id: 'disabled_profile',
                                profile_sha256: 'c'.repeat(64),
                                display_name: 'Unavailable Profile',
                                supported_engines: ['gromacs'],
                                launch_constraints: { replicas: 1, engine: 'gromacs' },
                                states: { selectable: false },
                                reasons: ['runtime_missing'],
                            },
                        ],
                    },
                });
            }
            return Promise.resolve({ data: { manual_version: '2026.2', parameters: [] } });
        });
        await act(async () => {
            root.render(wrap(
                <BinderMdInvocationEditor
                    call={{ invocation_id: 'inv-1', model_id: 'molecular_dynamics', mode: 'simulate', params: {} } as never}
                    onChange={() => undefined}
                    modeDrafts={{}}
                    onModeChange={() => undefined}
                />,
            ));
        });
        await vi.waitFor(() => {
            const select = container.querySelector('select[aria-label="MD invocation chemistry profile"]') as HTMLSelectElement;
            const options = Array.from(select.options);
            const good = options.find((o) => o.value === 'amber_ff19sb_opc_protein_v1');
            const bad = options.find((o) => o.value === 'disabled_profile');
            expect(good?.textContent).toBe('AMBER19SB + OPC (Protein)');
            expect(good?.disabled).toBe(false);
            expect(bad?.textContent).toContain('Unavailable Profile');
            expect(bad?.disabled).toBe(true);
        });
    });

    it('BinderMdPreviewReview blocks approval when blockers exist and surfaces Axios detail on failure', async () => {
        const blockedPreview = {
            blockers: [{ code: 'BAD', message: 'Missing topology' }],
            warnings: [],
        } as unknown as MolecularDynamicsNativePreview;
        await act(async () => {
            root.render(
                <BinderMdPreviewReview
                    rootId="r1"
                    roundId="rd1"
                    stepId="st1"
                    preview={blockedPreview}
                    digest={'d'.repeat(64)}
                    onApproved={async () => undefined}
                />,
            );
        });
        const btn = container.querySelector('button') as HTMLButtonElement;
        expect(btn.disabled).toBe(true);
        expect(container.textContent).toContain('Resolve preview blockers');

        // Without blockers, Axios error detail is extracted cleanly
        apiMocks.post.mockRejectedValue({ response: { data: { detail: 'Preview digest expired' } } });
        await act(async () => {
            root.render(
                <BinderMdPreviewReview
                    rootId="r1"
                    roundId="rd1"
                    stepId="st1"
                    preview={{ blockers: [], warnings: [] } as unknown as MolecularDynamicsNativePreview}
                    digest={'d'.repeat(64)}
                    onApproved={async () => undefined}
                />,
            );
        });
        const approveBtn = container.querySelector('button') as HTMLButtonElement;
        expect(approveBtn.disabled).toBe(false);
        await act(async () => {
            approveBtn.click();
            await new Promise((r) => setTimeout(r, 10));
        });
        expect(container.textContent).toContain('Preview digest expired');
    });
});
