import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import { ProjectIndexTable } from '../../src/components/project-manager/ProjectIndexTable';
import { JobSubmission } from '../../src/components/JobSubmission';

const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {}, config: {} });
const settle = () => new Promise(resolve => setTimeout(resolve, 40));

const originalAdapter = api.defaults.adapter;
let container: HTMLDivElement;
let root: Root;
let client: QueryClient;

beforeEach(() => {
    client = new QueryClient({ defaultOptions: { queries: { retry: false, staleTime: 0 }, mutations: { retry: false } } });
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
    window.sessionStorage.clear();
    window.localStorage.clear();
});

afterEach(async () => {
    await act(async () => { root.unmount(); });
    client.clear();
    container.remove();
    api.defaults.adapter = originalAdapter;
});

describe('ProjectIndexTable landing refactor', () => {
    it('supports domain filters, sort, cleaned preview descriptions, and read-only quick preview switching', async () => {
        const hubCalls: string[] = [];
        const activeItems = [
            {
                id: 'proj-alpha',
                name: 'Alpha Sequence Study',
                description: '[Start here — clean label](/projects/proj-alpha) plasmid set.',
                status: 'active',
                lifecycle_state: 'active',
                project_scope: 'ngs_molbio_local',
                updated_at: '2026-11-25T10:00:00Z',
                head_generation: 1,
                counts: { in_silico: 0, molecular_sequences: 6, molecular_operations: 0, ngs_ont_and_alignments: 0 },
            },
            {
                id: 'proj-beta',
                name: 'Beta Binder Campaign',
                description: 'Complete TNF binder validation records.',
                status: 'active',
                lifecycle_state: 'active',
                project_scope: 'global',
                updated_at: '2026-10-17T10:00:00Z',
                head_generation: 2,
                counts: { in_silico: 88, molecular_sequences: 0, molecular_operations: 0, ngs_ont_and_alignments: 0 },
            },
        ];
        api.defaults.adapter = async config => {
            const url = String(config.url || '');
            if (url === '/api/projects' || url === '/api/projects/search') {
                const archive = config.params?.archive;
                if (archive === 'archived') {
                    return ok({ items: [{ ...activeItems[0], id: 'proj-old', lifecycle_state: 'archived', status: 'archived' }], next_cursor: null, capabilities: { has_in_silico: true, has_molbio: true, has_ngs_ont: true, has_stats: false } });
                }
                return ok({ items: activeItems, next_cursor: null, capabilities: { has_in_silico: true, has_molbio: true, has_ngs_ont: true, has_stats: false } });
            }
            if (url.endsWith('/hub')) {
                hubCalls.push(url);
                const isBeta = url.includes('proj-beta');
                return ok({
                    capabilities: { has_in_silico: true, has_molbio: true, has_ngs_ont: true, has_stats: false },
                    project: {
                        id: isBeta ? 'proj-beta' : 'proj-alpha',
                        name: isBeta ? 'Beta Binder Campaign' : 'Alpha Sequence Study',
                        description: isBeta ? 'Complete TNF binder validation records.' : 'Start here plasmid set.',
                        lifecycle_state: 'active',
                        project_scope: isBeta ? 'global' : 'ngs_molbio_local',
                        created_at: null,
                        updated_at: '2026-11-25T10:00:00Z',
                        experiments: [{ id: 'exp-1', name: isBeta ? '00 · Campaign guide' : 'Plasmids', status: 'active', item_count: 1 }],
                        linked_local_projects: [],
                    },
                    counts: isBeta
                        ? { in_silico: 88, molecular_sequences: 0, molecular_operations: 0, ngs_ont: 0, alignments: 0 }
                        : { in_silico: 0, molecular_sequences: 6, molecular_operations: 0, ngs_ont: 0, alignments: 0 },
                    sections: {
                        in_silico: isBeta ? [{ id: 'rec-1', title: 'tnf-cand-01', subtitle: 'complex', kind: 'in_silico', badges: [], status: 'completed', experiment_id: 'exp-1', updated_at: null, open_href: '/designs/rec-1', detach: null }] : [],
                        molecular_sequences: isBeta ? [] : [{ id: 'seq-1', title: 'pTest1', subtitle: 'DNA', kind: 'sequence', badges: [], status: 'active', experiment_id: 'exp-1', updated_at: null, open_href: null, detach: null }],
                        molecular_operations: [],
                        ngs_ont_and_alignments: [],
                    },
                });
            }
            return ok(null);
        };

        await act(async () => {
            root.render(
                <QueryClientProvider client={client}>
                    <MemoryRouter initialEntries={['/projects']}>
                        <ProjectIndexTable />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
            await settle();
        });

        await vi.waitFor(() => {
            expect(container.textContent).toContain('Alpha Sequence Study');
            expect(container.textContent).toContain('Archived1');
        });

        expect(container.textContent).toContain('Active2');
        expect(container.textContent).toContain('Archived1');
        expect(container.textContent).toContain('Start here — clean label plasmid set.');
        expect(container.textContent).not.toContain('(/projects/proj-alpha)');
        expect(container.querySelector('[aria-label="Selected project preview"]')?.textContent).toContain('Alpha Sequence Study');

        // Click second row to switch Quick Preview
        const rows = [...container.querySelectorAll('tbody tr')];
        await act(async () => { (rows[1] as HTMLTableRowElement).click(); await settle(); });
        expect(container.querySelector('[aria-label="Selected project preview"]')?.textContent).toContain('Beta Binder Campaign');
        expect(hubCalls.some(url => url.includes('proj-beta'))).toBe(true);

        // Filter by In Silico
        const inSilicoFilter = [...container.querySelectorAll('button')].find(b => b.textContent?.startsWith('In Silico'))!;
        await act(async () => { inSilicoFilter.click(); await settle(); });
        expect(container.querySelectorAll('tbody tr')).toHaveLength(1);
        expect(container.querySelector('tbody')?.textContent).toContain('Beta Binder Campaign');

        // Hide preview
        const hideBtn = [...container.querySelectorAll('button')].find(b => b.textContent === 'Hide preview')!;
        await act(async () => { hideBtn.click(); await settle(); });
        expect(container.querySelector('[aria-label="Selected project preview"]')).toBeNull();
    });
});

describe('JobSubmission landing refactor', () => {
    it('renders compact execution defaults, 6 workflow cards with MD badge, saved templates rail, recent clone strip, and hides dead Launch button on chooser', async () => {
        api.defaults.adapter = async config => {
            const url = String(config.url || '');
            if (url === '/api/models') return ok([]);
            if (url === '/api/templates') {
                return ok([
                    { id: 'conformational_mapping', name: 'Conformational Mapping', description: 'Protenix v2 ensembles', icon: 'route', color: '#F97316', experimental: false, stages: [{ tool: 'Protenix v2' }] },
                    { id: 'molecular_dynamics', name: 'Molecular Dynamics', description: 'GROMACS MD contracts', icon: 'activity', color: '#22C55E', experimental: false, stages: [{ tool: 'GROMACS Adapter' }] },
                ]);
            }
            if (url === '/api/execution-targets') return ok([]);
            if (url === '/api/user-templates') {
                return ok([
                    { id: 'tpl-1', name: 'EGFR VHH repeat', description: null, icon: 'bookmark', color: '#6B7280', base_template_id: 'antibody_denovo', model_id: 'bindcraft2', mode: 'campaign', params: {}, created_at: '2026-10-02T00:00:00Z', updated_at: '2026-10-02T00:00:00Z' },
                    { id: 'tpl-bioxp', name: 'Deck sweep', description: null, icon: 'bookmark', color: '#6B7280', base_template_id: null, model_id: null, mode: 'bioxp_workflow', params: {}, created_at: '2026-11-19T00:00:00Z', updated_at: null },
                    { id: 'tpl-gg', name: 'GG preset', description: null, icon: 'bookmark', color: '#6B7280', base_template_id: null, model_id: null, mode: 'golden_gate_design', params: {}, created_at: '2026-11-19T00:00:00Z', updated_at: null },
                ]);
            }
            if (url === '/api/jobs') {
                return ok({
                    jobs: [
                        { id: 'job-1', name: 'Ubiquitin 1UBQ smoke', model_id: 'rfd4_proteina', mode: 'generate', status: 'completed', params: {}, created_at: '2026-11-25T17:52:00Z' },
                        { id: 'job-ngs', name: 'Nanopore run', model_id: 'nanopore', mode: 'qc', status: 'completed', params: {}, created_at: '2026-11-22T15:00:00Z' },
                    ],
                    total: 2,
                });
            }
            return ok(null);
        };

        await act(async () => {
            root.render(
                <QueryClientProvider client={client}>
                    <MemoryRouter initialEntries={['/submit']}>
                        <JobSubmission />
                    </MemoryRouter>
                </QueryClientProvider>,
            );
            await settle();
        });

        await vi.waitFor(() => {
            expect([...container.querySelectorAll('h3')].map(el => el.textContent?.trim())).toHaveLength(5);
        });

        expect(container.querySelector('[aria-label="Execution defaults"]')).not.toBeNull();
        expect(container.querySelector('select[aria-label="Successful remote results"]')).not.toBeNull();
        expect([...container.querySelectorAll('button')].some(b => b.textContent === 'Local')).toBe(true);
        expect([...container.querySelectorAll('button')].some(b => b.textContent === 'Launch Experiment')).toBe(false);

        const cardTitles = [...container.querySelectorAll('h3')].map(el => el.textContent?.trim());
        expect(cardTitles).toEqual([
            'Structure Prediction',
            'De Novo Binder Design',
            'De Novo Design',
            'Conformational Mapping',
            'Molecular Dynamics',
        ]);
        expect(cardTitles).not.toContain('Mutagenesis Library');
        expect(container.textContent).toContain('MD');
        expect(container.textContent).not.toContain('BNS keeps jobs');

        // Saved templates rail filters out bioxp_workflow & golden_gate_design
        const savedRail = container.querySelector('[aria-label="Saved templates"]')!;
        expect(savedRail.textContent).toContain('EGFR VHH repeat');
        expect(savedRail.textContent).not.toContain('Deck sweep');
        expect(savedRail.textContent).not.toContain('GG preset');

        // Recent runs strip filters out nanopore
        const recentStrip = container.querySelector('[aria-label="Clone recent run"]')!;
        expect(recentStrip.textContent).toContain('Ubiquitin 1UBQ smoke');
        expect(recentStrip.textContent).not.toContain('Nanopore run');
    });
});
