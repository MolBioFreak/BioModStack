import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { focusManager, QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { describe, expect, it, vi } from 'vitest';
import AlignmentEditor from '../../src/components/alignments/AlignmentEditor';
import AlignmentPage from '../../src/components/alignments/AlignmentPage';
import { stageAlignmentsFastaHandoff } from '../../src/lib/ngsResultRouting';
import { parseFamilyAlignmentCapabilities, parseProteinProjectCapabilityInventory } from '../../src/lib/projectManager';
import { api } from '../../src/lib/api';

const getSetup = vi.hoisted(() => vi.fn());
vi.mock('../../src/lib/projectManager', async original => ({ ...(await original<Record<string, unknown>>()), getProjectWorkflowSetup: getSetup }));
const row = (id: string, domain: string) => ({ capability_id: id, label: id, domain_kind: domain, project_setup_state: 'ready', project_setup_adapter_id: 'adapter', project_native_owner_id: `${id}:family_msa`, safe_setup_destination: `/alignments?model=${id}&mode=family_msa`, launch_mode: 'typed_launcher_handoff', product_taxonomy: { family: 'family_alignment' }, scientific_capabilities: { mafft: ['protein', 'dna', 'rna'], muscle: ['protein', 'dna', 'rna'], famsa: ['protein'], twilight: ['dna', 'rna'] }, result_adapter_ids: [`bms.family-msa.${id}.adapter.v1`] });

describe('alignment route receiver', () => {
    it.each(['export', 'compare', 'ensemble-support'])('reopens managed %s without requiring an alignment artifact', async operation => {
        const get = vi.spyOn(api, 'get').mockImplementation(async url => {
            if (String(url) === '/api/jobs/op') return {data: {status: 'completed', params: {managed_operation: {project_id: 'p', request: {operation}}}}};
            if (String(url) === '/api/family-msa/projects/p/operations/op') return {data: {status: 'completed', artifact_url: '/api/family-msa/projects/p/operations/op/artifact', error_message: null}};
            throw new Error('No alignment manifest for analysis Job');
        });
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient({defaultOptions: {queries: {retry: false}}});
        try {
            await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments/jobs/op']}><Routes><Route path="/alignments/jobs/:jobId" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>));
            for (let i = 0; i < 5; i++) await act(async () => { await new Promise(r => setTimeout(r, 30)); });
            expect(div.querySelector('section[aria-label="Alignment job"]')).not.toBeNull();
            expect(div.querySelector('a[href="/api/family-msa/projects/p/operations/op/artifact"]')).not.toBeNull();
            expect(div.textContent).not.toContain('Alignment result unavailable');
            expect(div.textContent).not.toContain('has no alignment file');
        } finally { await act(async () => root.unmount()); client.clear(); get.mockRestore(); }
    });
    it('polls a running Job through publication and opens its document', async () => {
        vi.useFakeTimers();
        focusManager.setFocused(true);
        let published = false;
        const get = vi.spyOn(api, 'get').mockImplementation(async url => {
            const path = String(url);
            if (path === '/api/jobs/live') return {data: {status: 'running'}};
            if (path.includes('/documents/')) return {data: {result_id: 'a', rows: [{row_id: 'r', label: 'one', aligned: 'AC'}]}};
            if (!published) throw new Error('manifest pending (409)');
            return {data: {artifacts: [{id: 'a', role: 'alignment'}]}};
        });
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient();
        try {
            await act(async () => { root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments/jobs/live']}><Routes><Route path="/alignments/jobs/:jobId" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>); await vi.advanceTimersByTimeAsync(50); });
            await act(async () => { await vi.advanceTimersByTimeAsync(50); });
            expect(div.textContent).toContain('manifest pending');
            published = true;
            await act(async () => { await vi.advanceTimersByTimeAsync(6200); });
            await act(async () => { await vi.advanceTimersByTimeAsync(100); });
            expect(div.querySelector('h2[title="a"]')).not.toBeNull();
            expect(div.textContent).not.toContain('manifest pending');
        } finally {
            await act(async () => root.unmount());
            client.clear();
            get.mockRestore();
            focusManager.setFocused(undefined);
            vi.useRealTimers();
        }
    });
    it('cancels the old Job request on identity switch and permits retry after terminal failure', async () => {
        let oldSignal: AbortSignal | undefined; let available = false;
        const get = vi.spyOn(api, 'get').mockImplementation(async (url, config) => {
            const path = String(url);
            if (path === '/api/jobs/old') return {data: {status: 'running'}};
            if (path === '/api/family-msa/jobs/old') { oldSignal = config?.signal as AbortSignal; return await new Promise(() => {}); }
            if (path === '/api/jobs/new') return {data: {status: 'failed'}};
            if (path.includes('/documents/')) return {data: {result_id: 'b', rows: []}};
            if (!available) throw new Error('missing manifest');
            return {data: {artifacts: [{id: 'b', role: 'alignment'}]}};
        });
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient();
        const render = (id: string) => <QueryClientProvider client={client}><MemoryRouter key={id} initialEntries={[`/alignments/jobs/${id}`]}><Routes><Route path="/alignments/jobs/:jobId" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>;
        await act(async () => { root.render(render('old')); await new Promise(r => setTimeout(r, 30)); });
        await act(async () => { root.render(render('new')); await new Promise(r => setTimeout(r, 50)); });
        expect(oldSignal?.aborted).toBe(true);
        expect(div.textContent).toContain('missing manifest');
        available = true;
        await act(async () => { div.querySelector('button')!.click(); await new Promise(r => setTimeout(r, 60)); });
        await act(async () => { await new Promise(r => setTimeout(r, 60)); });
        expect(div.querySelector('h2[title="b"]')).not.toBeNull();
        await act(async () => root.unmount()); client.clear(); get.mockRestore();
    });
    it('parses both server capability domains and rejects mismatched routes', () => {
        const inventory = { schema: 'bms.family-msa-project-workflow-picker.v1', capabilities: [row('family_msa_protein', 'protein_in_silico'), row('family_msa_nucleic', 'ngs_molbio')] };
        expect(parseFamilyAlignmentCapabilities(inventory).map(x => x.domain_kind)).toEqual(['protein_in_silico', 'ngs_molbio']);
        expect(() => parseFamilyAlignmentCapabilities({ ...inventory, capabilities: [row('family_msa_nucleic', 'protein_in_silico')] })).toThrow();
    });
    it('accepts a model/mode native setup only when it matches its owner', () => {
        const capability = { capability_id: 'protein.native.laproteina.evaluate', label: 'evaluate', state: 'ready', adapter_id: 'adapter', native_owner_id: 'laproteina:evaluate', setup_destination: '/submit?model=laproteina&mode=evaluate', source_requirements: [], follow_up_compatible_capability_ids: [] };
        const inventory = {schema: 'bms.protein-project-workflow-picker.v1', capabilities: [capability]};
        expect(parseProteinProjectCapabilityInventory(inventory).capabilities).toHaveLength(1);
        expect(() => parseProteinProjectCapabilityInventory({...inventory, capabilities: [{...capability, setup_destination: '/submit?model=laproteina&mode=generate'}]})).toThrow();
        expect(() => parseProteinProjectCapabilityInventory({...inventory, capabilities: [{...capability, setup_destination: '/submit?model=laproteina&mode=evaluate&mode=generate'}]})).toThrow();
    });
    it('shows retained source observations beside the first-record document', async () => {
        const get = vi.spyOn(api, 'get').mockImplementation(async url => {
            const path = String(url);
            if (path.includes('/documents/')) return {data: {result_id:'a', rows:[{row_id:'r', label:'x', aligned:'AC'}]}};
            if (path.includes('/artifacts/meta')) return {data: {format_observations:['Stockholm contains 2 records; only the first is displayed. Additional records and annotations remain in the original file.']}};
            return {data: {artifacts:[{id:'a', role:'alignment'}, {id:'meta', role:'source_metadata'}, {id:'raw', role:'source'}]}};
        });
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient();
        await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments?project_id=p&receipt_id=r']}><Routes><Route path="/alignments" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>));
        for (let i = 0; i < 5; i++) await act(async () => { await new Promise(r => setTimeout(r, 30)); });
        expect(div.textContent).toContain('only the first is displayed');
        expect(div.querySelector('h2[title="a"]')).not.toBeNull();
        expect(div.querySelector('a[href="/api/family-msa/projects/p/receipts/r/artifacts/raw"]')).not.toBeNull();
        await act(async () => root.unmount()); client.clear(); get.mockRestore();
    });
    it('opens the pinned member and duplicate row by ID, never by label', async()=>{
        const get=vi.spyOn(api,'get').mockImplementation(async url=>({data:String(url).includes('/documents/')?
            {result_id:'b',rows:[{row_id:'r1',label:'duplicate',aligned:'AC'},{row_id:'r2',label:'duplicate',aligned:'AC'}]}:
            {artifacts:[{id:'a',role:'alignment'},{id:'b',role:'alignment'}]}}));
        const div=document.createElement('div');const root=createRoot(div);const client=new QueryClient();
        try {
            await act(async()=>root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments?project_id=p&receipt_id=r&artifact_id=b&row_id=r2']}>
                <Routes><Route path="/alignments" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>));
            await vi.waitFor(()=>expect(div.querySelector('option[value="r2"]')?.closest('select')?.value).toBe('r2'));
            expect(get).toHaveBeenCalledWith('/api/family-msa/projects/p/receipts/r/documents/b',expect.anything());
            expect(get).not.toHaveBeenCalledWith('/api/family-msa/projects/p/receipts/r/documents/a',expect.anything());
        } finally {await act(async()=>root.unmount());get.mockRestore();client.clear();}
    });
    it('reopens exact retained Project documents and downloads', async () => {
        const get = vi.spyOn(api, 'get').mockImplementation(async (url) => ({data: String(url).includes('/documents/') ? {result_id:'a', rows:[{row_id:'r', label:'one', aligned:'AC'}]} : {artifacts:[{id:'a', role:'alignment'}]}}));
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient();
        await act(async () => { root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments?project_id=p&receipt_id=r']}><Routes><Route path="/alignments" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>); });
        for (let i = 0; i < 20 && !div.querySelector('iframe[title="JBrowseMSA"]'); i++) {
            await act(async () => { await new Promise(r => setTimeout(r, 25)); });
        }
        expect(div.querySelector('h2[title="a"]')).not.toBeNull();
        expect(div.textContent).toContain('Project: p');
        expect(div.textContent).not.toContain('No project selected');
        expect(div.querySelector('iframe[title="JBrowseMSA"]')?.getAttribute('sandbox')).toBe('allow-scripts');
        expect(div.textContent).not.toContain('JBrowseMSA is not available');
        expect(div.querySelector('a[href="/api/family-msa/projects/p/receipts/r/artifacts/a"]')).not.toBeNull();
        expect(get).toHaveBeenCalledWith('/api/family-msa/projects/p/receipts/r/documents/a', expect.anything());
        await act(async () => root.unmount()); client.clear(); get.mockRestore();
    });
    it('receives the workspace_id Project Results continuation', async () => {
        const get = vi.spyOn(api, 'get').mockImplementation(async url => ({data: String(url).includes('/documents/') ? {result_id:'a', rows:[{row_id:'r', label:'one', aligned:'AC'}]} : {artifacts:[{id:'a', role:'alignment'}]}}));
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient();
        await act(async () => { root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments?workspace_id=p&receipt_id=r']}><Routes><Route path="/alignments" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>); });
        await act(async () => { await new Promise(r => setTimeout(r, 30)); });
        expect(div.querySelector('h2[title="a"]')).not.toBeNull();
        expect(get).toHaveBeenCalledWith('/api/family-msa/projects/p/receipts/r/documents/a', expect.anything());
        await act(async () => root.unmount()); client.clear(); get.mockRestore();
    });
    it('receives the Job query used by existing Project receipts', async () => {
        const get = vi.spyOn(api, 'get').mockResolvedValue({data:{artifacts:[]}});
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient();
        await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments?job_id=job-1']}><Routes><Route path="/alignments" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>));
        expect(get).toHaveBeenCalledWith('/api/family-msa/jobs/job-1', expect.anything());
        expect(div.textContent).not.toContain('Alignment library is not connected yet.');
        await act(async () => root.unmount()); client.clear(); get.mockRestore();
    });
    it('loads Project setup then offers its exact return link', async () => {
        const get = vi.spyOn(api, 'get').mockRejectedValue(new Error('Authoring API excluded from route fixture'));
        let resolve!: (value: unknown) => void;
        getSetup.mockReturnValueOnce(new Promise(r => { resolve = r; }));
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments?model=family_msa_protein&setup_context_id=s&project_id=p']}><AlignmentPage/></MemoryRouter></QueryClientProvider>));
        expect(div.textContent).toContain('Loading Project workflow setup');
        await act(async () => { resolve({ project_label: 'Project P', experiment_label: 'Experiment E', workflow_label: 'Alignment', state: 'open', return_uri: '/projects/p?focus=e', field_errors: {} }); await new Promise(r => setTimeout(r, 10)); });
        expect(div.textContent).toContain('Project P');
        expect(div.querySelector('a[ href="/projects/p?focus=e" ]')).not.toBeNull();
        await act(async () => root.unmount()); client.clear(); get.mockRestore();
    });
    it('loads per-reference similarity on large alignments and caches switches', async () => {
        const rows = Array.from({ length: 25 }, (_, i) => ({ row_id: `r${i}`, label: `Seq_${i}`, aligned: i % 2 === 0 ? 'AC-GT' : 'AT-GT' }));
        const makeRefPairs = (refId: string) => rows.filter(r => r.row_id !== refId).map(other => ({
            left_row_id: refId, right_row_id: other.row_id, identical: 3, compared: 4, identity_percent: 75,
            left_length: 4, right_length: 4, left_aligned_percent: 100, right_aligned_percent: 100,
            left_map: [[1, 0, 0], [0, 1, 0], [1, 0, 0], [1, 0, 0]],
        }));
        const simCalls: string[] = [];
        const get = vi.spyOn(api, 'get').mockImplementation(async (url, config) => {
            const u = String(url);
            if (u === '/api/jobs/big-job') return { data: { id: 'big-job', status: 'completed', model_id: 'family_msa_protein' } };
            if (u === '/api/family-msa/jobs/big-job') return { data: { artifacts: [{ id: 'aln-1', role: 'alignment', logical_path: 'alignment.fasta' }] } };
            if (u === '/api/family-msa/jobs/big-job/documents/aln-1') {
                return { data: { result_id: 'aln-1', molecule: 'protein', rows, similarity: { policy: 'exact', pairs_complete: false, pair_count: 300, pair_count_limit: 200, pair_cell_limit: 5000000, mean_pairwise_identity_percent: null, identical_columns: 3, compared_columns: 4, conserved_column_percent: 75, pairs: [] } } };
            }
            if (u === '/api/family-msa/jobs/big-job/documents/aln-1/similarity') {
                const refId = String((config as { params?: { reference_row_id?: string } } | undefined)?.params?.reference_row_id ?? '');
                simCalls.push(refId);
                return { data: { result_id: 'aln-1', policy: 'exact', reference_row_id: refId, pairs_complete: true, pair_count: 24, pair_count_limit: 5000, pair_cell_limit: 20000000, pairs: makeRefPairs(refId) } };
            }
            throw new Error(`Unexpected GET ${u}`);
        });
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        try {
            await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments?job_id=big-job']}><Routes><Route path="/alignments" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>));
            for (let i = 0; i < 15 && !div.querySelector('.alignment-comparison-table tbody tr'); i++) {
                await act(async () => { await new Promise(r => setTimeout(r, 10)); });
            }
            expect(simCalls).toEqual(['r0']);
            expect(div.querySelectorAll('.alignment-comparison-table tbody tr').length).toBe(24);
            expect(div.querySelector('.alignment-similarity h4')?.textContent).toContain('Seq_0');
            const btns = Array.from(div.querySelectorAll<HTMLButtonElement>('.alignment-reference-list button'));
            expect(btns.length).toBe(25);
            await act(async () => { btns[1].click(); });
            for (let i = 0; i < 15 && !div.querySelector('.alignment-similarity h4')?.textContent?.includes('Seq_1'); i++) {
                await act(async () => { await new Promise(r => setTimeout(r, 10)); });
            }
            await act(async () => { await new Promise(r => setTimeout(r, 20)); });
            expect(simCalls).toEqual(['r0', 'r1']);
            expect(div.querySelectorAll('.alignment-comparison-table tbody tr').length).toBe(24);
            // Switching back to r0 hits the cache without a duplicate request.
            await act(async () => { btns[0].click(); await new Promise(r => setTimeout(r, 20)); });
            expect(simCalls).toEqual(['r0', 'r1']);
            expect(div.querySelector('.alignment-similarity h4')?.textContent).toContain('Seq_0');
            // Filter input narrows the reference button list.
            const filter = div.querySelector<HTMLInputElement>('.alignment-reference-filter input');
            expect(filter).not.toBeNull();
            const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!;
            await act(async () => { setter.call(filter, 'Seq_24'); filter!.dispatchEvent(new Event('input', { bubbles: true })); });
            expect(div.querySelectorAll('.alignment-reference-list button').length).toBe(1);
        } finally {
            await act(async () => root.unmount()); client.clear(); get.mockRestore();
        }
    });
    it('hides the reference picker when even per-reference similarity exceeds limits', async () => {
        const rows = Array.from({ length: 25 }, (_, i) => ({ row_id: `r${i}`, label: `Seq_${i}`, aligned: 'ACGT' }));
        const get = vi.spyOn(api, 'get').mockImplementation(async url => {
            const u = String(url);
            if (u === '/api/jobs/huge-job') return { data: { id: 'huge-job', status: 'completed', model_id: 'family_msa_protein' } };
            if (u === '/api/family-msa/jobs/huge-job') return { data: { artifacts: [{ id: 'aln-1', role: 'alignment', logical_path: 'alignment.fasta' }] } };
            if (u === '/api/family-msa/jobs/huge-job/documents/aln-1') {
                return { data: { result_id: 'aln-1', molecule: 'protein', rows, similarity: { policy: 'exact', pairs_complete: false, pair_count: 300, pair_count_limit: 200, pair_cell_limit: 5000000, mean_pairwise_identity_percent: null, identical_columns: 4, compared_columns: 4, conserved_column_percent: 100, pairs: [] } } };
            }
            if (u === '/api/family-msa/jobs/huge-job/documents/aln-1/similarity') {
                return { data: { result_id: 'aln-1', policy: 'exact', reference_row_id: 'r0', pairs_complete: false, pair_count: 24, pair_count_limit: 10, pair_cell_limit: 100, pairs: [] } };
            }
            throw new Error(`Unexpected GET ${u}`);
        });
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        try {
            await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments?job_id=huge-job']}><Routes><Route path="/alignments" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>));
            for (let i = 0; i < 15 && !div.textContent?.includes('Reference comparisons omitted'); i++) {
                await act(async () => { await new Promise(r => setTimeout(r, 10)); });
            }
            expect(div.textContent).toContain('Reference comparisons omitted');
            expect(div.querySelector('.alignment-reference-list')).toBeNull();
            expect(div.querySelector('.alignment-similarity h4')).toBeNull();
        } finally {
            await act(async () => root.unmount()); client.clear(); get.mockRestore();
        }
    });
    it('reports per-reference similarity errors without fabricating rows', async () => {
        const rows = Array.from({ length: 25 }, (_, i) => ({ row_id: `r${i}`, label: `Seq_${i}`, aligned: 'ACGT' }));
        const get = vi.spyOn(api, 'get').mockImplementation(async url => {
            const u = String(url);
            if (u === '/api/jobs/err-job') return { data: { id: 'err-job', status: 'completed', model_id: 'family_msa_protein' } };
            if (u === '/api/family-msa/jobs/err-job') return { data: { artifacts: [{ id: 'aln-1', role: 'alignment', logical_path: 'alignment.fasta' }] } };
            if (u === '/api/family-msa/jobs/err-job/documents/aln-1') {
                return { data: { result_id: 'aln-1', molecule: 'protein', rows, similarity: { policy: 'exact', pairs_complete: false, pair_count: 300, pair_count_limit: 200, pair_cell_limit: 5000000, mean_pairwise_identity_percent: null, identical_columns: 4, compared_columns: 4, conserved_column_percent: 100, pairs: [] } } };
            }
            if (u === '/api/family-msa/jobs/err-job/documents/aln-1/similarity') {
                throw new Error('backend unavailable');
            }
            throw new Error(`Unexpected GET ${u}`);
        });
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        try {
            await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter initialEntries={['/alignments?job_id=err-job']}><Routes><Route path="/alignments" element={<AlignmentPage/>}/></Routes></MemoryRouter></QueryClientProvider>));
            for (let i = 0; i < 15 && !div.querySelector('.alignment-similarity [role="alert"]'); i++) {
                await act(async () => { await new Promise(r => setTimeout(r, 10)); });
            }
            expect(div.querySelector('.alignment-similarity [role="alert"]')?.textContent).toContain('Reference comparisons unavailable');
            expect(div.querySelector('.alignment-comparison-table')).toBeNull();
        } finally {
            await act(async () => root.unmount()); client.clear(); get.mockRestore();
        }
    });
    it('prefills AlignmentEditor FASTA roster from an NGS consensus handoff', async () => {
        const href = stageAlignmentsFastaHandoff({
            fasta: '>consensus_1\nATGCGTACGT\n',
            molecule: 'dna',
            sourceLabel: 'Plasmid consensus (pTest)',
            jobId: 'job-ngs-1',
            plasmidPreset: true,
            projectId: 'proj-1',
        });
        expect(href).toContain('/alignments?');
        expect(href).toContain('model=family_msa_nucleic');
        expect(href).toContain('project_id=proj-1');
        const get = vi.spyOn(api, 'get').mockRejectedValue(new Error('skip schema check'));
        const div = document.createElement('div'); const root = createRoot(div);
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        try {
            await act(async () => {
                root.render(
                    <QueryClientProvider client={client}>
                        <MemoryRouter initialEntries={[href]}>
                            <AlignmentEditor model="family_msa_nucleic" initialMolecule="dna" />
                        </MemoryRouter>
                    </QueryClientProvider>,
                );
            });
            const textarea = div.querySelector<HTMLTextAreaElement>('textarea[aria-label="FASTA roster"]');
            expect(textarea?.value).toContain('>consensus_1');
            expect(textarea?.value).toContain('ATGCGTACGT');
            expect(div.textContent).toContain('Loaded sequences from Plasmid consensus (pTest)');
        } finally {
            await act(async () => root.unmount());
            client.clear();
            get.mockRestore();
        }
    });
});
