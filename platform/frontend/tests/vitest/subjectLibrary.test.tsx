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
        await act(async()=>root.render(<QueryClientProvider client={cache}><Parts runId="second" open={open}/></QueryClientProvider>));
        await vi.waitFor(()=>expect(node.textContent).toContain('Part 1'));
        const click=async(label:string)=>act(async()=>Array.from(node.querySelectorAll('button')).find(b=>b.textContent?.includes(label))!.click());
        await click('Combined rows');
        await vi.waitFor(()=>expect(node.textContent).toContain('1 missing'));
        expect(node.textContent).toContain('ma / mb');expect(node.textContent).toContain('Shared reference');
        await click('Part 1');expect(open).toHaveBeenCalledWith('first');
    }finally{await act(async()=>root.unmount());cache.clear();get.mockRestore();}
});
