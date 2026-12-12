import { lazy, Suspense, useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { NativeBinderGenerationResults, type NativeWorkbenchAdapter } from './NativeBinderGenerationResults';
import { BindCraft2SettingsReadback } from './BindCraft2NativeResults';
import { SequenceDesignerSettings } from './SequenceDesignerSettings';
import { ParamField } from './ModelParameterField';
import { ExecutionTargetPicker } from './ExecutionTargetPicker';
import { StructuralSourceFiles } from './StructuralSourceFiles';
import { SequenceManager } from './SequenceManager';
import { fetchModelById, type Job } from '../lib/api';
import { fetchProtonPottsResults, predictProtonPottsSelected, type PHDesignOutput } from '../lib/protonPottsResults';
import type { NativeGenerationPage, NativeGenerationRecord } from '../lib/nativeBinderResults';
import { readBinderSelection, writeBinderSelection } from '../lib/binderContinuation';
import { candidateKey, readRoundStorage, type CandidateRef } from '../lib/binderSelectedRound';
const CohortPlot = lazy(() => import('./CohortAnalytics').then(m => ({ default: m.CohortPlot })));

function NativeDesign({ value }: { value: PHDesignOutput }) {
    return <section aria-label="Native protonation design"><p>Canonical binder sequence</p><code>{value.canonical_sequence}</code><p>Protonation tokens</p><code>{value.extended_tokens.join(' ')}</code>
        <BindCraft2SettingsReadback value={value} />
        {value.energy_trajectory?.length ? <details className="rounded-lg border border-[var(--border-color)] bg-[var(--bg-primary)]/40 px-3 py-2"><summary className="cursor-pointer text-xs font-medium">Native optimization trajectory</summary><div className="mt-2 space-y-2"><Suspense fallback={<p className="text-xs text-[var(--text-secondary)]">Loading native trajectory chart…</p>}><CohortPlot label="Native optimization energies" data={(['selective_energy', 'global_protonation_dH', 'potts_energy'] as const).map(key => {
            const points = value.energy_trajectory!.filter(point => typeof point[key] === 'number' && Number.isFinite(point[key]));
            return { type: 'scatter', mode: 'lines+markers', name: key, x: points.map(point => point.step), y: points.map(point => point[key] as number) };
        })} layout={{ xaxis: { title: { text: 'Native step' } }, yaxis: { title: { text: 'Native energy (uncalibrated)' } } }} /></Suspense><BindCraft2SettingsReadback value={value.energy_trajectory} /></div></details> : <p className="text-xs text-[var(--text-secondary)]">Trajectory not reported.</p>}
    </section>;
}
const systemInputs = new Set(['input_pdb', 'pdb_paths', 'target_pdb', 'sequence', 'sequence_name', 'source_identity_json', 'selected_input_dir', 'selected_input_manifest']);
export default function ProtonPottsResultsView({ job, launchContextId, onOpenJob }: { job: Pick<Job, 'id' | 'status'> & Partial<Pick<Job, 'params'>>; launchContextId?: string | null; onOpenJob?: (id: string) => void }) {
    const query = useQuery({ queryKey: ['protonpottsmpnn-results', job.id], queryFn: ({ signal }) => fetchProtonPottsResults(job.id, signal), retry: false, refetchInterval: ['queued', 'running'].includes(job.status) ? 2000 : false });
    const [selected, setSelected] = useState<string[]>(() => readBinderSelection(`${job.id}:records:protonpottsmpnn`));
    useEffect(() => {
        const receive = (refs: CandidateRef[], replace = false) => setSelected(previous => {
            const rows = query.data?.designs;
            if (!rows) return previous;
            const keys = new Set(refs.map(candidateKey));
            const next = [...(replace ? [] : previous.filter(id => !rows.some(row => row.design_id === id && row.candidate_ref))),
                ...rows.filter(row => row.candidate_ref && keys.has(candidateKey(row.candidate_ref))).map(row => row.design_id)];
            writeBinderSelection(`${job.id}:records:protonpottsmpnn`, next);
            return next;
        });
        receive(readRoundStorage<CandidateRef[]>(job.id, 'selection', []));
        const sync = (event: Event) => { const detail = (event as CustomEvent).detail; if (detail.jobId === job.id) receive(detail.refs, detail.replace); };
        window.addEventListener('bms:binder-round-selection', sync);
        return () => window.removeEventListener('bms:binder-round-selection', sync);
    }, [job.id, query.data]);
    const [predictor, setPredictor] = useState<'protenix' | 'boltz2'>('protenix');
    const [drafts, setDrafts] = useState<Record<string, Record<string, unknown>>>({});
    const [target, setTarget] = useState<string | null>(null);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string>();
    const [children, setChildren] = useState<Job[]>([]);
    const [fileField, setFileField] = useState<string | null>(null);
    const [sequenceField, setSequenceField] = useState('');
    const [showSequences, setShowSequences] = useState(false);
    const modelQuery = useQuery({ queryKey: ['model', predictor], queryFn: () => fetchModelById(predictor).then(response => response.data) });
    const model = modelQuery.data;
    const fields = useMemo(() => {
        const mode = model?.modes?.find((m: UntypedApiValue) => m.id === 'complex');
        return (model?.params ?? []).filter((p: UntypedApiValue) => !p.hidden && !systemInputs.has(p.name) && (!mode?.params?.length || mode.params.includes(p.name)));
    }, [model]);
    useEffect(() => { if (model) setDrafts(previous => ({ ...previous, [predictor]: { ...Object.fromEntries(fields.filter((p: UntypedApiValue) => p.default !== undefined).map((p: UntypedApiValue) => [p.name, p.default])), ...previous[predictor] } })); }, [model, predictor, fields]);
    const params = drafts[predictor] ?? {};
    const updateParam = (key: string, value: unknown) => setDrafts(previous => ({ ...previous, [predictor]: { ...previous[predictor], [key]: value } }));
    const adapter = useMemo<NativeWorkbenchAdapter | undefined>(() => {
        const data = query.data;
        if (!data) return undefined;
        const records: NativeGenerationRecord[] = data.designs.map(row => ({ candidate_key: row.design_id, candidate_ref: row.candidate_ref, native_record: row, native: row.native, ...(typeof row.native?.canonical_sequence === 'string' && row.native?.canonical_sequence.trim() ? { sequence: row.native?.canonical_sequence.trim() } : {}), metrics: { ...row.native, criteria_index: row.criteria_index }, structures: [] }));
        return { key: 'protonpottsmpnn', title: 'ProtonPottsMPNN native redesign results', recordLabel: 'native designs', label: row => String(row.candidate_key),
            preferredColumns: ['canonical_sequence', 'extended_tokens', 'center_res_ids', 'center_protonation_types', 'final_potts_energy', 'selective_energy', 'global_protonation_dH', 'criteria_index'],
            initialMetrics: () => ({ x: 'final_potts_energy', y: 'selective_energy', distribution: 'global_protonation_dH' }),
            fetchPage: async offset => ({ receipt: { request: data.request, runtime: data.runtime }, publication: { contract: data.contract, source: data.source }, records: records.slice(offset, offset + 100), total: records.length, offset, limit: 100, artifacts: data.artifacts.map(path => ({ path })) } satisfies NativeGenerationPage),
            inspect: row => <NativeDesign value={row.native as PHDesignOutput} />,
        };
    }, [query.data]);
    const run = async () => {
        setBusy(true); setError(undefined);
        try { const response = await predictProtonPottsSelected(job.id, { design_ids: [...selected], model_id: predictor, params: { ...params }, execution_target_id: target, ...(launchContextId ? { launch_context_id: launchContextId } : {}) }); setChildren(response.launched_jobs); }
        catch (reason) { setError(reason instanceof Error ? reason.message : String(reason)); }
        finally { setBusy(false); }
    };
    return <section aria-label="ProtonPottsMPNN results" className="space-y-3">
        <div className="rounded-xl border border-[var(--border-color)] bg-[var(--bg-secondary)]/70 px-4 py-3">
            <h2 className="text-base font-semibold text-[var(--text-primary)]">ProtonPottsMPNN pH-selective redesign</h2>
            <p className="mt-1 text-xs text-[var(--text-secondary)]">Native protonation-aware sequences, Boltzmann-weighted pH states, and optimization trajectories. Fixed target residues remain outside redesigned chains.</p>
        </div>
        {query.isPending && <p role="status" className="rounded-lg border border-[var(--border-color)] bg-[var(--bg-secondary)]/50 px-3 py-2 text-sm text-[var(--text-secondary)]">Loading native redesign results…</p>}
        {query.isError && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-950/30 px-3 py-2 text-sm text-red-200">{String(query.error)} <button type="button" className="ml-2 underline" onClick={() => void query.refetch()}>Retry native redesign results</button></p>}
        {adapter && (() => { const selectionParams = new URLSearchParams(window.location.search); return <NativeBinderGenerationResults jobId={job.id} status={job.status} launchContextId={launchContextId} artifactId={selectionParams.get('artifact_id')} targetState={selectionParams.get('target_state')} adapter={adapter} selectedRecordIds={selected} onSelectedRecordIdsChange={setSelected} />; })()}
        <details className="rounded-xl border border-[var(--border-color)] bg-[var(--bg-secondary)]/70 px-3 py-2.5"><summary className="cursor-pointer text-sm font-medium">Saved ProtonPottsMPNN scientific request</summary><div className="mt-2"><BindCraft2SettingsReadback value={job.params ?? query.data?.request} /></div></details>
        <details className="rounded-xl border border-[var(--border-color)] bg-[var(--bg-secondary)]/70 px-3 py-2.5"><summary className="cursor-pointer text-sm font-medium">Predict selected redesigned sequences</summary>
            <div className="mt-3 space-y-3 text-sm">
                <p className="text-xs text-[var(--text-secondary)]">Optional prediction uses canonical redesigned binder sequences and retained fixed target sequences. No generated structure is substituted; protonation tokens remain in native results.</p>
                <p className="text-xs text-[var(--text-secondary)]">Destination: {launchContextId ? `Project launch context ${launchContextId}` : 'standalone'}.</p>
                <label className="block text-xs text-[var(--text-secondary)]">Prediction model<select className="mt-1 block rounded-lg border border-[var(--border-color)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-sm text-[var(--text-primary)]" aria-label="Redesign prediction model" value={predictor} onChange={event => setPredictor(event.target.value as typeof predictor)}><option value="protenix">Protenix</option><option value="boltz2">Boltz-2</option></select></label>
                {modelQuery.isPending && <p className="text-xs text-[var(--text-secondary)]">Loading prediction settings…</p>}{modelQuery.isError && <p role="alert" className="text-xs text-red-300">{String(modelQuery.error)}</p>}
                <SequenceDesignerSettings fields={fields} renderField={param => <ParamField key={param.name} param={param} params={params} updateParam={updateParam} setShowFileBrowser={setFileField} setActiveSequenceField={setSequenceField} setShowSequenceManager={setShowSequences} ligandPresets={[]} />} />
                {fileField && <section aria-label="Prediction input file browser" className="space-y-2 rounded-lg border border-[var(--border-color)] p-3"><StructuralSourceFiles allowSequence onSelect={source => { updateParam(fileField, source.path); setFileField(null); }} /><button type="button" className="rounded border border-[var(--border-color)] px-2.5 py-1 text-xs" onClick={() => setFileField(null)}>Close prediction file browser</button></section>}
                {showSequences && <SequenceManager onClose={() => setShowSequences(false)} onSelect={sequence => { updateParam(sequenceField, sequence.sequence); setShowSequences(false); }} />}
                <ExecutionTargetPicker value={target} onChange={setTarget} disabled={busy} />
                <BindCraft2SettingsReadback value={{ design_ids: selected, model_id: predictor, params, execution_target_id: target, launch_context_id: launchContextId }} />
                <button type="button" className="rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-cyan-500 disabled:opacity-50" disabled={busy || !selected.length || !model} onClick={() => void run()}>Predict selected redesigned sequences</button>
                {error && <p role="alert" className="text-xs text-red-300">{error}</p>}{children.map(child => <p key={child.id} className="text-xs text-[var(--text-secondary)]">{child.name} · {child.status} {onOpenJob ? <button type="button" className="ml-1 text-accent underline" onClick={() => onOpenJob(child.id)}>Open prediction Job</button> : <a className="ml-1 text-accent underline" href={`/designs/${encodeURIComponent(child.id)}`}>Open prediction Job</a>}</p>)}
            </div>
        </details>
    </section>;
}
