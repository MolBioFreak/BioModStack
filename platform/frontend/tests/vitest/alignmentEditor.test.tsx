import React, { act } from 'react';
import { createRoot } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import AlignmentEditor, { fastaRoster } from '../../src/components/alignments/AlignmentEditor';
import schema from '../../src/components/alignments/alignment-request.schema.json';
import { api, EXECUTION_TARGET_STORAGE_KEY } from '../../src/lib/api';

const submit = vi.hoisted(() => vi.fn());
const realSubmitRef = vi.hoisted(() => ({ fn: null as null | ((...args: any[]) => any) }));
vi.mock('../../src/lib/api', async original => {
    const mod = await original<Record<string, any>>();
    realSubmitRef.fn = mod.submitJob;
    return { ...mod, submitJob: submit };
});
const defaultAdapter = api.defaults.adapter;

afterEach(() => {
    api.defaults.adapter = defaultAdapter;
    window.sessionStorage.clear();
    window.history.replaceState({}, '', '/');
    submit.mockReset();
});

describe('family alignment authoring', () => {
    it('retains duplicate headers and sequence bytes with unique local row ids', () => {
        const roster = fastaRoster('>same\nAa\n>same\nAa\n', 'protein');
        expect(roster.rows).toEqual([{row_id:'row_00000001',header:'same',sequence:'Aa'},{row_id:'row_00000002',header:'same',sequence:'Aa'}]);
        expect(() => fastaRoster('ABC', 'protein')).toThrow('Sequence before FASTA header');
    });
    it('sends actual job API payload and shows the returned id', async () => {
        submit.mockResolvedValueOnce({data:{id:'job-real'}});
        const div = document.createElement('div'); const root = createRoot(div); const client = new QueryClient();
        await act(async()=>root.render(<QueryClientProvider client={client}><MemoryRouter><AlignmentEditor model="family_msa_protein"/></MemoryRouter></QueryClientProvider>));
        const textarea = div.querySelector('textarea[aria-label="FASTA roster"]') as HTMLTextAreaElement;
        await act(async()=>{Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value')!.set!.call(textarea, '>a\nAA\n>b\nBB'); textarea.dispatchEvent(new Event('input',{bubbles:true}));});
        const button = [...div.querySelectorAll('button')].find(x=>x.textContent === 'Start run')!;
        await act(async()=>{button.click();});
        expect(submit).toHaveBeenCalledWith(expect.objectContaining({model_id:'family_msa_protein',mode:'family_msa',params:expect.objectContaining({roster:expect.objectContaining({rows:expect.arrayContaining([expect.objectContaining({header:'a',sequence:'AA'})])}),settings:expect.objectContaining({engine:'mafft',threads:1})})}));
        expect(div.querySelector('a[href="/alignments/jobs/job-real"]')?.getAttribute('title')).toBe('job-real');
        await act(async()=>root.unmount()); client.clear();
    });
    it('explicitly sends execution_target_id: null for Local even when sessionStorage holds a remote target on /submit', async () => {
        window.history.replaceState({}, '', '/submit');
        window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, 'colab:m-s-hard1');
        const postedJobs: Array<Record<string, unknown>> = [];
        submit.mockImplementationOnce((...args) => realSubmitRef.fn!(...args));
        api.defaults.adapter = async (config) => {
            const ok = (data: unknown) => ({ data, status: 200, statusText: 'OK', headers: {}, config });
            if (config.method === 'get' && config.url === '/api/execution-targets') {
                return ok([{
                    id: 'colab:m-s-hard1', provider: 'colab', provider_instance_id: 'm-s-hard1', name: 'Colab L4',
                    state: 'ready', active: true, host: 'proxy.colab.googleusercontent.com', port: 443, username: 'root',
                    remote_root: '/content/biomodstack', host_key_sha256: 'a'.repeat(64), capabilities: { gpu_count: 1, gpu_name: 'L4' },
                    pricing: {}, last_error: null, last_seen_at: '2026-11-30T00:00:00Z', activated_at: '2026-11-30T00:00:00Z',
                }]);
            }
            if (config.method === 'get' && config.url === '/api/family-msa/settings-schema') return ok({ $defs: {} });
            if (config.method === 'post' && config.url === '/api/jobs') {
                postedJobs.push(JSON.parse(String(config.data)) as Record<string, unknown>);
                return ok({ id: 'align-local-1' });
            }
            throw new Error(`Unexpected request: ${config.method} ${config.url}`);
        };
        const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const div = document.createElement('div');
        document.body.appendChild(div);
        const root = createRoot(div);
        try {
            await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter><AlignmentEditor model="family_msa_protein" /></MemoryRouter></QueryClientProvider>));
            await act(async () => { await new Promise((resolve) => setTimeout(resolve, 25)); });
            const textarea = div.querySelector<HTMLTextAreaElement>('textarea[aria-label="FASTA roster"]')!;
            await act(async () => {
                Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value')!.set!.call(textarea, '>seq1\nMKTII\n>seq2\nMKTIL');
                textarea.dispatchEvent(new Event('input', { bubbles: true }));
            });
            const startBtn = [...div.querySelectorAll('button')].find((b) => b.textContent === 'Start run')!;
            await act(async () => {
                startBtn.click();
                await new Promise((resolve) => setTimeout(resolve, 25));
            });
            expect(postedJobs).toHaveLength(1);
            expect(postedJobs[0]).toHaveProperty('execution_target_id', null);
        } finally {
            await act(async () => root.unmount());
            div.remove();
            client.clear();
        }
    });
});
it.each(['dna', 'rna'] as const)('uses explicit identity scoring for new %s MUSCLE jobs and keeps native/custom choices runnable', async molecule => {
 submit.mockResolvedValue({data:{id:'identity-job'}});
 const preset = schema.$defs.MuscleSettings.properties.hmmin['x-nucleotide-identity-hmm'];
 const div = document.createElement('div'), root = createRoot(div), client = new QueryClient();
 await act(async () => root.render(<QueryClientProvider client={client}><MemoryRouter><AlignmentEditor model="family_msa_nucleic" initialMolecule={molecule}/></MemoryRouter></QueryClientProvider>));
 try {
  const engine = div.querySelector('[aria-label="Engine"]') as HTMLSelectElement;
  await act(async () => { engine.value='muscle'; engine.dispatchEvent(new Event('change', {bubbles:true})); });
  const mode = div.querySelector('[data-setting="mode"] select') as HTMLSelectElement;
  expect(mode.value).toBe('align');
  expect(div.textContent).toContain('decides for itself whether the sequences are DNA or protein');
  expect(div.textContent).toContain('Scoring: Sequence identity');
  const scoring = div.querySelector('[aria-label="Nucleotide scoring"]') as HTMLSelectElement;
  const hmm = div.querySelector('[aria-label="hmmin contents"]') as HTMLTextAreaElement;
  expect(scoring.value).toBe('identity');
  expect(hmm.value).toBe(preset);
  const start = [...div.querySelectorAll('button')].find(b => b.textContent === 'Start run')!;
  expect(start.disabled).toBe(false);
  await act(async () => { start.click(); });
  expect(submit.mock.lastCall![0].params.settings).toMatchObject({engine:'muscle',mode:'align',hmmin:preset});
  await act(async () => { mode.value='super5'; mode.dispatchEvent(new Event('change', {bubbles:true})); });
  expect(start.disabled).toBe(false);
  expect(div.textContent).not.toContain('decides for itself');
  await act(async () => { start.click(); });
  expect(submit.mock.lastCall![0].params.settings).toMatchObject({mode:'super5',hmmin:preset});
  await act(async () => { scoring.value='native'; scoring.dispatchEvent(new Event('change', {bubbles:true})); });
  expect(hmm.value).toBe('');
  expect(start.disabled).toBe(false);
  await act(async () => { start.click(); });
  expect(submit.mock.lastCall![0].params.settings.hmmin).toBeNull();
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value')!.set!.call(hmm, 'custom\n'); hmm.dispatchEvent(new Event('input',{bubbles:true})); });
  expect(scoring.value).toBe('custom');
  await act(async () => { start.click(); });
  expect(submit.mock.lastCall![0].params.settings.hmmin).toBe('custom\n');
 } finally { await act(async () => root.unmount()); client.clear(); }
});
