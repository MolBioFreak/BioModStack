import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { expect, it, vi } from 'vitest';
import Library from '../../src/features/subjects/SubjectLibrary';
import { api } from '../../src/lib/api/http';

it('opens the exact structure and offers its prior Frustration result without submitting', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: {
        source: {id:'structure:did',kind:'structure',name:'Sample 2',job_id:'parent',design_id:'did',href:'/designs/parent?design_id=did&include_children=false'},
        frustration:[{job_id:'fr',name:'Existing analysis',status:'completed',summary_ids:['r'],href:'/designs/fr'}],
        inputs:[{id:'input:parent:0:hash',name:'Construct X',copies:['A','C'],component:'A',copy_count:2,records:[]}],
        links:[],analyses:[{run_id:'stored',role:'participant',kind:'cohort_structural_compare_v1',status:'completed',scope:'A:B'}],
    }});
    const post = vi.spyOn(api, 'post');
    const rootNode = document.createElement('div');
    const root = createRoot(rootNode);
    const cache = new QueryClient();
    try {
        await act(async()=>root.render(<QueryClientProvider client={cache}><MemoryRouter initialEntries={['/subjects/structure:did']}>
            <Routes><Route path="/subjects/:id" element={<Library/>}/></Routes></MemoryRouter></QueryClientProvider>));
        await vi.waitFor(()=>expect(rootNode.textContent).toContain('Sample 2'));
        expect(rootNode.querySelector('a[href="/designs/fr"]')?.textContent).toContain('Existing analysis');
        expect(rootNode.querySelector('a[href*="design_id=did"]')).toBeTruthy();
        expect(rootNode.querySelector('a[href*="job%3Aparent"]')?.textContent).toContain('Job records');
        expect(post).not.toHaveBeenCalled();
        expect(rootNode.querySelector('a[href*="/analysis/stored"]')).toBeTruthy();
        expect(rootNode.textContent).toContain('Analyze this exact model');
        expect(rootNode.textContent).toContain('Used in analyses');
        expect(rootNode.querySelector('a[href*="input%3Aparent"]')?.textContent).toContain('Construct X');
        expect(rootNode.textContent).toContain('A, C');
        const choose=Array.from(rootNode.querySelectorAll('button')).find(b=>b.textContent==='Link a record or model');
        await act(async()=>choose?.click());
        expect(rootNode.textContent).toContain('Protein sequences');
        expect(rootNode.textContent).toContain('Molecular revisions');
        expect(rootNode.textContent).toContain('Sequencing evidence');
    } finally { await act(async()=>root.unmount()); get.mockRestore(); post.mockRestore(); cache.clear(); }
});

import {prepareTable} from '../../src/features/projectAnalytics/analyticsDataset';

it('retains exact model provenance and nonmissing metric keys when averaging',()=>{
    const tab='job_id\tdesign_id\tgroup\tmatch\tm1\tm2\nj1\td1\tA\tx\t4\tNA\nj1\td2\tA\tx\t6\t5';
    const {rows}=prepareTable(tab,{label:'',group:'group',pair:'match',block:'',metrics:['m1','m2'],collapse:true},['j1']);
    expect(rows[0].metrics).toEqual({m1:5,m2:5});
    expect(rows[0]).toMatchObject({source_models:[{design_id:'d1',job_id:'j1',row:2,metrics:['m1']},{design_id:'d2',job_id:'j1',row:3,metrics:['m1','m2']}]});
});

it('finds existing models from a name search with no curated records and retains project scope',async()=>{
    const get=vi.spyOn(api,'get').mockImplementation(async path=>({data:{items:[],total:path==='/api/subjects/models'?5:0}}));
    const rootNode=document.createElement('div');
    const root=createRoot(rootNode);
    const cache=new QueryClient({defaultOptions:{queries:{retry:false}}});
    try {
        await act(async()=>root.render(<QueryClientProvider client={cache}><MemoryRouter initialEntries={['/subjects?project=study&q=Myo&offset=25']}>
            <Routes><Route path="/subjects" element={<Library/>}/></Routes></MemoryRouter></QueryClientProvider>));
        await vi.waitFor(()=>expect(rootNode.textContent).toContain('5 matching models'));
        const target=new URL(rootNode.querySelector('a[href*="view=models"]')!.getAttribute('href')!, 'http://test');
        expect(target.searchParams.get('q')).toBe('Myo');
        expect(target.searchParams.get('project')).toBe('study');
        expect(target.searchParams.has('offset')).toBe(false);
        expect(rootNode.textContent).toContain('Archived records');
    } finally { await act(async()=>root.unmount()); get.mockRestore(); cache.clear(); }
});

it('counts biological units separately from complete numeric pairs, keeping duplicate and excluded rows visible',()=>{
    const tab=['job_id\tdesign_id\tgroup\tpair\tspecies_taxid\tmetric',
        'ja\tx\tA\tp\t7\t1','jb\ty\tB\tp\t7\t2','ja\tz\tA\tq\t7\t3','jb\tu\tB\tq\t7\tNA',
        'ja\tv\tA\tp\t7\tNA','other\tw\tA\tr\t1\t10'].join('\n');
    const settings={label:'',group:'group',pair:'pair',block:'',metrics:['metric'],collapse:true};
    const result=prepareTable(tab,settings,['ja','jb']);
    expect(result).toMatchObject({requested:6,excluded:1,species:1,measured:{metric:3},excludedRows:[7],
        metricPairs:{metric:1},repeated:1});
    expect(prepareTable(tab,{...settings,collapse:false},['ja','jb'])).toMatchObject({metricPairs:{metric:0}});
    const [header,...rows]=tab.split('\n');
    expect(prepareTable([header,...rows.reverse()].join('\n'),settings,['ja','jb'])).toMatchObject({metricPairs:{metric:1}});
});

it('recovers sibling parts and discloses missing comparisons from saved data', async()=>{
    const {default:Parts}=await import('../../src/features/projectAnalytics/StructuralParts');
    const get=vi.spyOn(api,'get').mockImplementation(async url=>({data:String(url).includes('/by-run/')?
        {batches:[{batch_id:'x',parts:[{run_id:'first',status:'completed'},{run_id:'second',status:'completed'}]}]}:
        {models:3,selected:3,pairs:2,missing_pairs:1,unavailable:[],missing_examples:[['ma','mb']],rows:[
            {reference:true,design_id:'mr',data:{job_name:'Shared reference',whole_domain:{sasa:44}}}]}}));
    const node=document.createElement('div');const root=createRoot(node);const cache=new QueryClient();const open=vi.fn();
    try {
        await act(async()=>root.render(<QueryClientProvider client={cache}><MemoryRouter><Parts runId="second" open={open}/></MemoryRouter></QueryClientProvider>));
        await vi.waitFor(()=>expect(node.textContent).toContain('Part 1'));
        const click=async(label:string)=>act(async()=>Array.from(node.querySelectorAll('button')).find(b=>b.textContent?.includes(label))!.click());
        await click('Combined rows');
        await vi.waitFor(()=>expect(node.textContent).toContain('1 missing'));
        expect(node.textContent).toContain('ma / mb');expect(node.textContent).toContain('Shared reference');
        await click('Part 1');expect(open).toHaveBeenCalledWith('first');
    }finally{await act(async()=>root.unmount());cache.clear();get.mockRestore();}
});


it('shows relink action for a previously adopted unlinked input and renders link context', async () => {
    const get = vi.spyOn(api, 'get').mockResolvedValue({ data: {
        source: {
            id: 'input:job1:0:hash', kind: 'protein input', name: 'zf_MyoVAb_MD_IQ1',
            job_id: 'job1', producer: '05_t4b_autoinhib', copies: ['A'], copy_count: 1,
            has_component_link: false, adopted_record: { id: 'rec-1', name: 'zf_MyoVAb_MD_IQ1', archived: false },
        },
        frustration: [], analyses: [],
        links: [{
            id: 'lnk-1', subject_id: 'rec-2', ref: 'input:job1:0:hash', other_id: 'rec-2',
            name: 'zf_MyoVAb_MD_IQ1', other_kind: 'construct', other_context: 'Danio rerio',
            role: 'related', scope: '', outgoing: false,
        }],
    }});
    const post = vi.spyOn(api, 'post').mockResolvedValue({ data: { id: 'lnk-2', withdrawn: false } });
    const node = document.createElement('div'); const root = createRoot(node); const cache = new QueryClient();
    try {
        await act(async () => root.render(<QueryClientProvider client={cache}><MemoryRouter initialEntries={['/subjects/input%3Ajob1%3A0%3Ahash']}>
            <Routes><Route path="/subjects/:id" element={<Library/>}/></Routes></MemoryRouter></QueryClientProvider>));
        await vi.waitFor(() => expect(node.textContent).toContain('Relink to zf_MyoVAb_MD_IQ1'));
        expect(node.textContent).not.toContain('Save as named construct');
        expect(node.textContent).toContain('construct · Danio rerio');
        const relink = Array.from(node.querySelectorAll('button')).find(b => b.textContent?.includes('Relink to'));
        await act(async () => relink!.click());
        expect(post).toHaveBeenCalledWith('/api/subjects/rec-1/links', { ref: 'input:job1:0:hash', role: 'component', scope: '' });
    } finally { await act(async () => root.unmount()); cache.clear(); get.mockRestore(); post.mockRestore(); }
});

it('recovers sibling structural parts from a failed child run and updates the analysis URL', async () => {
    const { SubjectAnalysis } = await import('../../src/features/projectAnalytics/ProjectAnalyticsPage');
    const get = vi.spyOn(api, 'get').mockImplementation(async url => {
        const path = String(url);
        if (path.includes('/analyses/part-fail') || path.includes('/analysis-runs/part-fail')) {
            return { data: { run_id: 'part-fail', analysis_type: 'structural_surface_v1', status: 'failed', error_message: 'OOM', params: {}, result: null } };
        }
        if (path.includes('/analyses/part-ok') || path.includes('/analysis-runs/part-ok')) {
            return { data: { run_id: 'part-ok', analysis_type: 'structural_surface_v1', status: 'completed', params: {}, result: {} } };
        }
        if (path.includes('/structural-batch/by-run/')) {
            return { data: { batches: [{ batch_id: 'b1', parts: [{ run_id: 'part-fail', status: 'failed' }, { run_id: 'part-ok', status: 'completed' }] }] } };
        }
        return { data: { run_id: 'part-ok', status: 'completed', jobs: [], pairwise_charge_diffs: [], residue_surface: [], config: {}, physics: {}, patch_definitions: {}, parquet_artifacts: {}, stats_toolkit_status: 'unavailable', stats_toolkit: {} } };
    });
    const node = document.createElement('div'); const root = createRoot(node); const cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    try {
        await act(async () => root.render(<QueryClientProvider client={cache}>
            <MemoryRouter initialEntries={['/subjects/structure%3Ad1/analysis/part-fail?project=p1']}>
                <Routes><Route path="/subjects/:id/analysis/:runId" element={<SubjectAnalysis/>}/></Routes>
            </MemoryRouter></QueryClientProvider>));
        await vi.waitFor(() => expect(node.textContent).toContain('Part 2 · completed'));
        expect(node.textContent).toContain('OOM');
        const part2 = Array.from(node.querySelectorAll('button')).find(b => b.textContent?.includes('Part 2 · completed'));
        await act(async () => part2!.click());
        await vi.waitFor(() => expect(node.textContent).toContain('structural surface v1 · completed'));
    } finally { await act(async () => root.unmount()); cache.clear(); get.mockRestore(); }
});


it('filters named records by kind and batch-adopts unadopted protein inputs', async () => {
    let adopted = false;
    const get = vi.spyOn(api, 'get').mockImplementation(async (url, cfg) => {
        const path = String(url);
        if (path === '/api/subjects/inputs') {
            return { data: { total: 2, items: [
                { id: 'input:j1:0:h1', name: 'MyoA', kind: 'protein input', copies: ['A'], output_count: 5, records: adopted ? [{ id: 'new-1', name: 'MyoA', scope: '' }] : [] },
                { id: 'input:j2:0:h2', name: 'MyoB', kind: 'protein input', copies: ['A'], output_count: 5, records: [{ id: 'r2', name: 'MyoB', scope: '' }] },
            ] } };
        }
        if (path === '/api/subjects/models') return { data: { total: 0, items: [] } };
        const kind = (cfg as { params?: { kind?: string } } | undefined)?.params?.kind;
        return { data: { total: kind === 'construct' ? 1 : 2, items: [{ id: 'r1', name: 'GTD', kind: kind || 'protein', revision: 1 }] } };
    });
    const post = vi.spyOn(api, 'post').mockImplementation(async () => { adopted = true; return { data: { items: [{ id: 'new-1', ref: 'input:j1:0:h1' }], created: 1 } }; });
    const node = document.createElement('div'); const root = createRoot(node); const cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    try {
        await act(async () => root.render(<QueryClientProvider client={cache}>
            <MemoryRouter initialEntries={['/subjects']}><Routes><Route path="/subjects" element={<Library/>}/></Routes></MemoryRouter>
        </QueryClientProvider>));
        await vi.waitFor(() => expect(node.querySelector('select[aria-label="Record kind"]')).toBeTruthy());
        const kindSel = node.querySelector('select[aria-label="Record kind"]') as HTMLSelectElement;
        await act(async () => { kindSel.value = 'construct'; kindSel.dispatchEvent(new Event('change', { bubbles: true })); });
        await vi.waitFor(() => expect(get).toHaveBeenCalledWith('/api/subjects', expect.objectContaining({ params: expect.objectContaining({ kind: 'construct' }) })));

        const colSel = node.querySelector('select[aria-label="Collection"]') as HTMLSelectElement;
        await act(async () => { colSel.value = 'inputs'; colSel.dispatchEvent(new Event('change', { bubbles: true })); });
        await vi.waitFor(() => expect(node.textContent).toContain('Select unadopted on page'));
        expect(node.querySelectorAll('input[type="checkbox"]').length).toBe(1);
        expect(node.textContent).toContain('Construct: MyoB');
        const selBtn = Array.from(node.querySelectorAll('button')).find(b => b.textContent === 'Select unadopted on page')!;
        await act(async () => selBtn.click());
        const adoptBtn = Array.from(node.querySelectorAll('button')).find(b => b.textContent?.includes('Adopt 1 input'))!;
        await act(async () => adoptBtn.click());
        expect(post).toHaveBeenCalledWith('/api/subjects/adopt', { inputs: ['input:j1:0:h1'] });
        await vi.waitFor(() => expect(node.textContent).toContain('Adopted (1 new)'));
        expect(node.querySelectorAll('input[type="checkbox"]').length).toBe(0);
    } finally { await act(async () => root.unmount()); cache.clear(); get.mockRestore(); post.mockRestore(); }
});

it('hides empty cross-analysis and Mol* panels when reopening a standalone surface run from a structure', async () => {
    const { SubjectAnalysis } = await import('../../src/features/projectAnalytics/ProjectAnalyticsPage');
    const get = vi.spyOn(api, 'get').mockImplementation(async url => {
        const path = String(url);
        if (path.includes('/analyses/surf-only')) {
            return { data: { run_id: 'surf-only', analysis_type: 'structural_surface_v1', status: 'completed', params: {}, result: {} } };
        }
        if (path.includes('/structural-batch/by-run/')) return { data: { batches: [] } };
        return { data: {
            run_id: 'surf-only', status: 'completed', cache_hit: true, selection_signature: 'sig',
            config: {}, pairwise_mode: 'all_pairs', physics: { ionic_strength_mM: 150 }, patch_definitions: {},
            jobs: [{ job_id: 'j1', job_name: 'Myo5Ab', design_id: 'd1', design_name: 'sample_4.cif',
                     whole_domain: { sasa: 40912, exposed_net_charge: 2.9, total_net_charge: 1.0, mean_esp_kTe: 0.006 },
                     dipole_magnitude_debye: 2978, salt_bridge_count: 32, subdomains: {}, patches: {} }],
            pairwise_charge_diffs: [{ job_a_id: 'j1', job_b_id: 'j2', job_a_name: 'A', job_b_name: 'B',
                reversals: [{ canonical_pos: 42, canonical_label: 'K42', aa_a: 'K', aa_b: 'E', delta_esp_kTe: -1.4 }] }],
            residue_surface: [], interface_complementarity: null, parquet_artifacts: {},
            stats_toolkit_status: 'unavailable', stats_toolkit: {},
        } };
    });
    const node = document.createElement('div'); const root = createRoot(node); const cache = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    try {
        await act(async () => root.render(<QueryClientProvider client={cache}>
            <MemoryRouter initialEntries={['/subjects/structure%3Ad1/analysis/surf-only']}>
                <Routes><Route path="/subjects/:id/analysis/:runId" element={<SubjectAnalysis/>}/></Routes>
            </MemoryRouter></QueryClientProvider>));
        await vi.waitFor(() => expect(node.textContent).toContain('Selected · Myo5Ab'));
        expect(node.textContent).not.toContain('Aligned 3D Medoid Superposition (Mol*)');
        expect(node.textContent).not.toContain('Contact Persistence & Paralog Diff');
        expect(node.textContent).not.toContain('3D comparison: none selected');
        expect(node.textContent).not.toContain('Exposed Charge Reversals');
    } finally { await act(async () => root.unmount()); cache.clear(); get.mockRestore(); }
});
