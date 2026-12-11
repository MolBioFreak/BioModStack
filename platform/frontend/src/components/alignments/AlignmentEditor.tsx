import { useContext, useEffect, useRef, useState } from 'react';
import { QueryClientContext } from '@tanstack/react-query';
import { Link, useNavigate, useSearchParams } from 'react-router-dom';
import { fastaRoster, type Molecule } from '../../lib/fastaRoster';
export { fastaRoster } from '../../lib/fastaRoster';
import { api, submitJob } from '../../lib/api';
import { ExecutionTargetPicker } from '../ExecutionTargetPicker';
import { ModelDocumentationLinks } from '../ModelDocumentationLinks';
import { getLaunchContext } from '../../lib/projectManager';
import { consumeAlignmentsFastaHandoff } from '../../lib/ngsResultRouting';
import { errorText } from './alignmentText';
import type { JsonObject } from '../../lib/projectManager';
import { useProjectWorkflowSetup } from '../project-manager/ProjectWorkflowSetup';
import ProjectDatasetPicker, { type DatasetRow } from './ProjectDatasetPicker';
import { MOLECULAR_ALIGNMENT_PARAM, MolecularAlignmentSourceList, useMolecularAlignmentSources } from './MolecularAlignmentSources';
import requestSchema from './alignment-request.schema.json';
import { engineHelp, engineLabels, fieldHelp, fieldLabel, nullLabel, optionLabel, plasmidPreset, primaryFieldsFor } from './alignmentFieldPresentation';

type Engine = 'mafft' | 'famsa' | 'muscle' | 'twilight';

type Value = string | number | boolean | null | Record<string, string>;
type Settings = Record<string, Value> & { engine: Engine };
type Field = { key: string; label: string; kind: 'number' | 'integer' | 'boolean' | 'select' | 'text' | 'mapping'; options?: (string | number)[]; min?: number; nullable?: boolean; description?: string; format?: string };
type PropertySchema = { type?: string; enum?: (string | number)[]; default?: Value; minimum?: number; anyOf?: PropertySchema[]; description?: string; format?: string };
type SettingsSchema = { $defs: Record<string, {properties: Record<string, PropertySchema>}> };
const schemaNames: Record<Engine,string> = {mafft:'MafftSettings',famsa:'FamsaSettings',muscle:'MuscleSettings',twilight:'TwilightSettings'};
export function settingsInventory(schema: SettingsSchema, engine: Engine): {fields: Field[]; defaults: Settings} {
    const properties = schema.$defs[schemaNames[engine]].properties;
    const settings: Settings = {engine};
    const result: Field[] = [];
    for (const [key, property] of Object.entries(properties)) {
        if (key === 'engine') continue;
        const shape = property.anyOf?.find(x => x.type !== 'null') ?? property;
        settings[key] = property.default ?? (key === 'leaf_mapping' ? {} : null);
        if (key === 'threads') continue;
        const kind: Field['kind'] = shape.enum ? 'select' : shape.type === 'boolean' ? 'boolean' : shape.type === 'integer' ? 'integer' : shape.type === 'number' ? 'number' : shape.type === 'object' ? 'mapping' : 'text';
        result.push({key, label:fieldLabel(key), kind, options:shape.enum, min:shape.minimum, nullable:property.anyOf?.some(x=>x.type === 'null'), description:property.description, format:property.format ?? shape.format});
    }
    return {fields:result,defaults:settings};
}
const inventory = Object.fromEntries((Object.keys(schemaNames) as Engine[]).map(engine => [engine, settingsInventory(requestSchema as SettingsSchema, engine)])) as Record<Engine,ReturnType<typeof settingsInventory>>;
const defaults = Object.fromEntries((Object.keys(schemaNames) as Engine[]).map(engine => [engine, inventory[engine].defaults])) as Record<Engine,Settings>;
const nucleotideIdentityHmm = requestSchema.$defs.MuscleSettings.properties.hmmin['x-nucleotide-identity-hmm'];
/** Initial authoring choices only; saved settings are merged over these. */
function initialDrafts(molecule: Molecule, plasmid = false): Record<Engine,Settings> {
    const next = structuredClone(defaults);
    if (molecule !== 'protein') next.muscle.hmmin = nucleotideIdentityHmm;
    if (plasmid) next.mafft = {...next.mafft, strategy: plasmidPreset.strategy, reorder: plasmidPreset.reorder};
    return next;
}
const inputClass = 'rounded border border-slate-500 bg-slate-900 p-1 text-white';
function NativeFileInput({field, value, onChange, identityPreset}: {field: Field; value: Value; onChange: (value: Value) => void; identityPreset?: string}) {
    const [error, setError] = useState('');
    const generation = useRef(0);
    useEffect(() => () => { generation.current++; }, []);
    return <span className="block">
        <span className="block text-sm">{field.description}</span>
        {identityPreset && <select aria-label="Nucleotide scoring" className={inputClass}
            value={value === identityPreset ? 'identity' : value === null ? 'native' : 'custom'}
            onChange={e=>{generation.current++; onChange(e.target.value === 'identity' ? identityPreset : e.target.value === 'native' ? null : '');}}>
            <option value="identity">Sequence identity (99% match model)</option>
            <option value="native">MUSCLE default model</option>
            <option value="custom">Custom HMM file</option>
        </select>}
        <input type="file" aria-label={`Load ${field.key.replaceAll('_',' ')} file`} onChange={e=>{
            const file = e.target.files?.[0];
            const current = ++generation.current;
            if (file) void file.text().then(text=>{if (current === generation.current) { onChange(text); setError(''); }}).catch(reason=>{if (current === generation.current) setError(String(reason));});
            e.target.value = '';
        }}/>
        <textarea aria-label={`${field.key.replaceAll('_',' ')} contents`} className={`${inputClass} block w-full font-mono`} rows={5} value={String(value ?? '')} onChange={e=>{generation.current++; onChange(e.target.value);}}/>
        <button type="button" className={inputClass} onClick={()=>{generation.current++; onChange(null);}}>Clear file</button>
        <span className="block text-sm">{value === null ? 'No file.' : 'File loaded.'}</span>
        {error && <span role="alert">{error}</span>}
    </span>;
}
function MappingInput({value, onChange}: {value: Record<string,string>; onChange: (value: Record<string,string>) => void}) {
    const serialize = (mapping: Record<string,string>) => Object.entries(mapping).map(([a,b])=>`${a}\t${b}`).join('\n');
    const [text, setText] = useState(() => serialize(value));
    const emitted = useRef(JSON.stringify(value));
    useEffect(() => {
        const incoming = JSON.stringify(value);
        if (incoming !== emitted.current) { emitted.current = incoming; setText(serialize(value)); }
    }, [value]);
    return <textarea className={`${inputClass} block w-full`} aria-label="Leaf mapping" placeholder="One leaf and row ID per line, separated by a tab" value={text} onChange={e=>{ const next=e.target.value; setText(next); const mapping = Object.fromEntries(next.split('\n').filter(line=>line.includes('\t')).map(line=>{const [a,...rest]=line.split('\t'); return [a,rest.join('\t')];})); emitted.current = JSON.stringify(mapping); onChange(mapping); }}/>;
}
function requestIdentityWarning(rows: DatasetRow[]) {
    return rows.some(({selection:s,resolved:r}) => {
        const m=s.members[0];
        return Object.entries({project_id:s.project_id,dataset_id:s.dataset_id,revision_id:s.revision_id,revision_sha256:s.revision_sha256,ordinal:m.ordinal,member_identity:m.member_identity,member_sha256:m.member_sha256}).some(([k,v])=>r[k as keyof typeof r] !== v) || Boolean((m.receipt?.entity_id && r.source_identity && m.receipt.entity_id !== r.source_identity) || (m.receipt?.content_digest && r.source_digest && m.receipt.content_digest !== r.source_digest));
    });
}
export default function AlignmentEditor({ model, initialMolecule, onModelChange }: { model: string; initialMolecule?: Molecule; onModelChange?: (model: string, molecule: Molecule) => void }) {
    const hasQueryClient = Boolean(useContext(QueryClientContext));
    const setup = useProjectWorkflowSetup();
    const navigate = useNavigate();
    const [searchParams, setSearchParams] = useSearchParams();
    const [executionTargetId, setExecutionTargetId] = useState<string | null>(null);
    const urlContext = searchParams.get('launch_context_id');
    const urlJob = searchParams.get('alignment_job_id');
    const [molecule,setMolecule] = useState<Molecule>(initialMolecule ?? (model === 'family_msa_nucleic' ? 'dna' : 'protein'));
    // Saved DNA sequences sent from the MolBio shelf get the standard plasmid settings.
    const shelfDna = searchParams.getAll(MOLECULAR_ALIGNMENT_PARAM).length > 0 && (initialMolecule ?? searchParams.get('molecule')) === 'dna';
    const [plasmidPresetOn, setPlasmidPresetOn] = useState(shelfDna);
    const [engine,setEngine] = useState<Engine>('mafft');
    const [drafts,setDrafts] = useState<Record<Engine,Settings>>(() => initialDrafts(molecule, shelfDna));
    const [schemaWarning,setSchemaWarning] = useState('');
    useEffect(() => {
        let cancelled = false;
        void Promise.resolve().then(() => api.get<SettingsSchema>('/api/family-msa/settings-schema')).then(({data}) => {
            if (!cancelled && JSON.stringify(data.$defs) !== JSON.stringify(requestSchema.$defs)) {
                // Key ordering is immaterial to JSON schemas.
                const canonical = (value: unknown): string => JSON.stringify(value, (_key, item) => item && !Array.isArray(item) && typeof item === 'object' ? Object.fromEntries(Object.entries(item).sort(([a],[b]) => a.localeCompare(b))) : item);
                if (canonical(data.$defs) !== canonical(requestSchema.$defs)) setSchemaWarning('Settings may be out of date; reload the page.');
            }
        }).catch(() => { if (!cancelled) console.warn('Could not compare the editor settings schema with the server.'); });
        return () => { cancelled = true; };
    }, []);
    const [ngsPrefill] = useState(() => consumeAlignmentsFastaHandoff());
    const [fasta,setFasta] = useState(() => ngsPrefill?.fasta ?? ''); const [busy,setBusy] = useState(false); const [error,setError] = useState(''); const [job,setJob] = useState(urlJob ?? '');
    const [ngsPrefillNotice, setNgsPrefillNotice] = useState(() => ngsPrefill ? (ngsPrefill.sourceLabel || (ngsPrefill.jobId ? `NGS run ${ngsPrefill.jobId}` : 'NGS sequencing result')) : '');
    useEffect(() => {
        if (!ngsPrefill) return;
        if (ngsPrefill.molecule && ngsPrefill.molecule !== molecule) {
            setMolecule(ngsPrefill.molecule);
        }
        if (ngsPrefill.plasmidPreset) {
            setPlasmidPresetOn(true);
            setDrafts((previous) => ({
                ...previous,
                mafft: { ...previous.mafft, strategy: plasmidPreset.strategy, reorder: plasmidPreset.reorder },
            }));
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);
    const [datasetRows,setDatasetRows] = useState<DatasetRow[]>([]);
    const [molecularSources, setMolecularSources] = useState<string[]>(() => searchParams.getAll(MOLECULAR_ALIGNMENT_PARAM));
    const molecularQuery = useMolecularAlignmentSources(molecularSources);
    // Removals must survive a reload, so drop them from the URL too.
    const dropMolecularParam = (source?: string) => setSearchParams(previous => {
        const next = new URLSearchParams(previous);
        const kept = source === undefined ? [] : next.getAll(MOLECULAR_ALIGNMENT_PARAM).filter(value => value !== source);
        next.delete(MOLECULAR_ALIGNMENT_PARAM);
        kept.forEach(value => next.append(MOLECULAR_ALIGNMENT_PARAM, value));
        return next;
    }, {replace: true});
    const molecularRows = molecularSources.length ? molecularQuery.data ?? [] : [];
    const molecularMismatch = molecularRows.some(row => row.molecule !== molecule);
    const molecularBlocked = molecularSources.length > 0 && (molecularQuery.isPending || Boolean(molecularQuery.error) || molecularMismatch);
    const [contextId,setContextId] = useState(urlContext ?? '');
    const [returnUri,setReturnUri] = useState('');
    useEffect(() => {
        if (!urlContext) return;
        let cancelled = false;
        setContextId(urlContext);
        if (urlJob) setJob(urlJob);
        void getLaunchContext(urlContext).then(context => {
            if (!cancelled && (context.canonical_job_id || context.recovery_job_id)) setJob((context.canonical_job_id || context.recovery_job_id)!);
        }).catch(() => {});
        return () => { cancelled = true; };
    }, [urlContext, urlJob]);
    const hydrated = useRef('');
    useEffect(() => {
        if (!setup.setup) return;
        const id = `${setup.setup.project_id}:${setup.setup.setup_context_id}`;
        if (hydrated.current === id) return;
        hydrated.current = id;
        const editor = (setup.setup.draft?.editor_state ?? setup.setup.draft) as {molecule?:Molecule;engine?:Engine;drafts?:Record<Engine,Settings>;fasta?:string;datasetRows?:DatasetRow[];molecularSources?:string[]} | undefined;
        setMolecule(editor?.molecule ?? (model === 'family_msa_nucleic' ? 'dna' : 'protein')); setEngine(editor?.engine && defaults[editor.engine] ? editor.engine : 'mafft');
        const base = editor?.drafts ? defaults : initialDrafts(editor?.molecule ?? (model === 'family_msa_nucleic' ? 'dna' : 'protein'), shelfDna);
        if (editor?.drafts) setPlasmidPresetOn(false);
        setDrafts(Object.fromEntries((Object.keys(schemaNames) as Engine[]).map(name => [name,{...structuredClone(base[name]),...editor?.drafts?.[name]}])) as Record<Engine,Settings>); setFasta(typeof editor?.fasta === 'string' ? editor.fasta : '');
        setDatasetRows(Array.isArray(editor?.datasetRows) ? editor.datasetRows : []);
        // Keep sequences sent from the shelf alongside any saved in the draft.
        setMolecularSources([...new Set([...(Array.isArray(editor?.molecularSources) ? editor.molecularSources : []), ...searchParams.getAll(MOLECULAR_ALIGNMENT_PARAM)])]);
    }, [setup.setup]);
    const settings = drafts[engine];
    const update = (key:string,value:Value) => setDrafts(previous=>({...previous,[engine]:{...previous[engine],[key]:value}}));
    const request = () => {
        if (molecularBlocked) throw new Error('Selected saved sequences must load and match the selected molecule before starting.');
        const roster = fastaRoster(fasta,molecule);
        const source_evidence = datasetRows.map(x => {
            const member=x.selection.members[0]; const expected={project_id:x.selection.project_id,dataset_id:x.selection.dataset_id,revision_id:x.selection.revision_id,revision_sha256:x.selection.revision_sha256,ordinal:member.ordinal,member_identity:member.member_identity,member_sha256:member.member_sha256};
            const mismatches=Object.entries(expected).filter(([key,value]) => x.resolved[key as keyof typeof x.resolved] != null && x.resolved[key as keyof typeof x.resolved] !== value).map(([key])=>key);
            const missing=Object.keys(expected).filter(key=>x.resolved[key as keyof typeof x.resolved] == null);
            if (member.receipt?.entity_id && x.resolved.source_identity && member.receipt.entity_id !== x.resolved.source_identity) mismatches.push('source_identity');
            if (member.receipt?.content_digest && x.resolved.source_digest && member.receipt.content_digest !== x.resolved.source_digest) mismatches.push('source_digest');
            const freeze_mismatches:string[] = x.freeze_requested ? (['project_id','dataset_id','revision_id'] as const).filter(key=>x.freeze_requested![key] !== x.selection[key]) : [];
            if (x.freeze_requested && !x.freeze_requested.ordinals.includes(member.ordinal)) freeze_mismatches.push('ordinal');
            return {selection:x.selection, freeze_requested:x.freeze_requested, freeze_mismatches, resolution:x.resolved, included:x.resolved.status === 'resolved' && typeof x.resolved.sequence === 'string', identity_mismatches:mismatches, identity_missing:missing};
        });
        const rows = [...roster.rows, ...datasetRows.filter(x=>x.resolved.status === 'resolved' && typeof x.resolved.sequence === 'string').map((x,i)=>({
            row_id:`dataset_${String(i+1).padStart(8,'0')}`, header:x.resolved.label || x.selection.members[0].member_identity,
            sequence:x.resolved.sequence!, source_member_id:x.resolved.chain === undefined
                ? x.selection.members[0].member_identity
                : JSON.stringify([x.selection.members[0].member_identity,'observed_chain',x.resolved.chain]),
            occurrence_id:x.selection.members[0].ancestry?.status === 'resolved' && x.selection.members[0].ancestry?.occurrence ? JSON.stringify([x.selection.project_id,x.selection.members[0].ancestry.occurrence.dataset_id,x.selection.members[0].ancestry.occurrence.revision_id,x.selection.members[0].ancestry.occurrence.revision_sha256,x.selection.members[0].ancestry.occurrence.ordinal,x.selection.members[0].ancestry.occurrence.member_sha256]) : null,
            source_offset:x.resolved.start, source_positions:x.resolved.source_positions ?? null,
            transformation_provenance:JSON.stringify({source_identity:x.resolved.source_identity,source_digest:x.resolved.source_digest,chain:x.resolved.chain,start:x.resolved.start,end:x.resolved.end,structure_residue_map:x.resolved.structure_residue_map ?? null,operation:'forward_slice'})
        }))];
        rows.push(...molecularRows.map(item => item.row));
        return {name:'Family alignment',model_id:model,mode:'family_msa',params:{roster:{...roster,rows,source_evidence:[...source_evidence,...molecularRows.map(item => item.evidence)],source_text:rows.length === roster.rows.length ? roster.source_text : null},settings}};
    };
    const draft = (allowIncomplete = false) => {
        const editor_state = {molecule,engine,drafts,fasta,datasetRows,molecularSources};
        try { return {native_job_request:request(),editor_state} as unknown as JsonObject; }
        catch (error) { if (!allowIncomplete) throw error; return {editor_state} as unknown as JsonObject; }
    };
    const bind = async (context: string, id: string) => {
        const binding = await api.post<{return_uri:string}>(`/api/launch-contexts/${encodeURIComponent(context)}/bind`, {job_id:id});
        const uri = binding.data.return_uri;
        if (typeof uri === 'string' && uri.startsWith('/') && !uri.startsWith('//')) setReturnUri(uri);
    };
    const remember = (context: string, id: string) => {
        setContextId(context); setJob(id);
        const next = new URLSearchParams(searchParams);
        next.set('launch_context_id', context); if (id) next.set('alignment_job_id', id); else next.delete('alignment_job_id');
        navigate({search:`?${next.toString()}`}, {replace:true});
    };
    const retryBinding = async () => {
        setBusy(true); setError('');
        try { await bind(contextId, job); }
        catch (e) { setError(`Couldn't link the run to the project: ${errorText(e)}`); }
        finally { setBusy(false); }
    };
    const recover = async () => {
        setBusy(true); setError('');
        try {
            const context = await getLaunchContext(contextId);
            const id = context.canonical_job_id || context.recovery_job_id;
            if (id) remember(contextId, id);
            else setError('No run found yet. Check again before starting another run.');
        } catch (e) { setError(`Couldn't look up the run: ${errorText(e)}`); }
        finally { setBusy(false); }
    };
    const run = async (action:'save'|'launch') => {
        setBusy(true); setError('');
        try {
            if (setup.active) {
                if (action === 'save') await setup.saveDraft(draft(true));
                else {
                    const prepared = await setup.startRun(draft(), {stayInEditor:true});
                    const contextId = prepared.launch_context_id;
                    if (!contextId) throw new Error('The Project workflow did not return a launch context.');
                    remember(contextId, '');
                    const context = await getLaunchContext(contextId);
                    const scheduler = context.pinned_scheduler;
                    if (!scheduler) throw new Error('The Project workflow did not return a pinned scheduler.');
                    const response = await submitJob({
                        ...scheduler,
                        launch_context_id: contextId,
                        ...(hasQueryClient || executionTargetId != null ? { execution_target_id: executionTargetId } : {}),
                    }, { launchContext: true });
                    const id = response.data?.id;
                    if (typeof id !== 'string') throw new Error('Job API returned no Job ID');
                    remember(contextId, id);
                    await bind(contextId, id);
                }
            }
            else if (action === 'launch') {
                const response = await submitJob({
                    ...request(),
                    ...(urlContext ? { launch_context_id: urlContext } : {}),
                    execution_target_id: executionTargetId,
                }); const id = response.data?.id;
                if (typeof id !== 'string') throw new Error('Job API returned no Job ID');
                if (urlContext) { remember(urlContext, id); await bind(urlContext, id); }
                else setJob(id);
            }
        } catch (e) { setError(`Couldn't confirm the run started: ${errorText(e)}. Check Jobs before trying again.`); } finally { setBusy(false); }
    };
    const moleculeOptions: Molecule[] = onModelChange ? ['protein','dna','rna'] : model === 'family_msa_nucleic' ? ['dna','rna'] : ['protein'];
    const unavailable = (x: Engine) => (molecule === 'protein' && x === 'twilight') || (molecule !== 'protein' && x === 'famsa');
    const chooseMolecule = (next: Molecule) => {
        const nextModel = next === 'protein' ? 'family_msa_protein' : 'family_msa_nucleic';
        if (onModelChange && nextModel !== model) { onModelChange(nextModel, next); return; }
        setMolecule(next); if ((next === 'protein' && engine === 'twilight') || (next !== 'protein' && engine === 'famsa')) setEngine('mafft');
    };
    const primary = primaryFieldsFor(engine, molecule);
    const fields = inventory[engine].fields;
    const renderField = (field: Field) => {
        const label = field.label;
        const tip = field.description ? `${field.key}: ${field.description}` : field.key;
        const checkHelp = primary.has(field.key) ? fieldHelp(engine, field.key) : undefined;
        if (field.kind === 'boolean' && !field.format) return <label key={field.key} data-setting={field.key} className="alignment-setting alignment-setting-check" title={tip}>
            <span className="alignment-setting-name">{label}</span><input type="checkbox" checked={Boolean(settings[field.key])} onChange={e=>update(field.key,e.target.checked)}/>{checkHelp && <span className="alignment-setting-help">{checkHelp}</span>}</label>;
        const control = field.format ? <NativeFileInput key={`${setup.setup?.project_id}:${setup.setup?.setup_context_id}:${engine}:${field.key}`} field={field} value={settings[field.key]} onChange={value=>update(field.key,value)} identityPreset={field.format === 'muscle-hmm' && molecule !== 'protein' ? nucleotideIdentityHmm : undefined}/>
            : field.kind === 'select' ? <select className={inputClass} value={String(settings[field.key] ?? '')} onChange={e=>update(field.key,e.target.value === '' && field.nullable ? null : field.options?.find(option => String(option) === e.target.value) ?? e.target.value)}>{field.nullable && <option value="">{nullLabel(field.key, settings)}</option>}{field.options?.map(x=><option key={x} value={x}>{optionLabel(field.key, x)}</option>)}</select>
            : field.kind === 'mapping' ? <MappingInput value={(settings[field.key] || {}) as Record<string,string>} onChange={value=>update(field.key,value)}/>
            : field.kind === 'text' ? <textarea className={`${inputClass} block w-full`} value={String(settings[field.key] ?? '')} onChange={e=>update(field.key,e.target.value || null)}/>
            : <input className={inputClass} type="number" step={field.kind === 'integer' ? 1 : 'any'} min={field.min} placeholder={field.nullable ? nullLabel(field.key, settings) : undefined} value={settings[field.key] == null ? '' : String(settings[field.key])} onChange={e=>update(field.key,e.target.value === '' ? null : Number(e.target.value))}/>;
        const wide = Boolean(field.format) || field.kind === 'mapping' || field.kind === 'text';
        const explainer = primary.has(field.key) ? fieldHelp(engine, field.key) : undefined;
        return <label key={field.key} data-setting={field.key} className={`alignment-setting${wide ? ' alignment-setting-wide' : ''}`} title={tip}>
            <span className="alignment-setting-name">{label}</span>{control}{explainer && <span className="alignment-setting-help">{explainer}</span>}</label>;
    };
    return <section aria-label="New family alignment" className="alignment-editor">
        {schemaWarning && <p role="status">{schemaWarning}</p>}
        {ngsPrefillNotice && (
            <p role="status" className="alignment-preset">
                Loaded sequences from {ngsPrefillNotice}. Add additional sequences below or start alignment.{' '}
                <button type="button" className={inputClass} onClick={() => setNgsPrefillNotice('')}>Dismiss</button>
            </p>
        )}
        {setup.active && !setup.setup && <p role="status">Project setup must load before editing.</p>}
        <details className="alignment-guide" open={!shelfDna}>
            <summary>How alignment works</summary>
            <ul>
                <li>An alignment lines up two or more sequences so matching positions sit in the same column. Gaps (-) are added where one sequence has extra or missing bases.</li>
                <li>Add sequences below: paste FASTA, pick saved sequences in MolBio Viewer (tick them, then Align selected), or add them from a Project.</li>
                <li>Choose the molecule and an engine. The defaults are fine for most work; you rarely need the expert settings.</li>
                <li>Start run. The result opens in a viewer where you can scroll, inspect columns, and see percent identity.</li>
            </ul>
        </details>
        <ModelDocumentationLinks
            topics={molecule === 'protein' ? ['mafft', 'muscle', 'famsa'] : ['mafft', 'muscle', 'twilight']}
            title="Alignment engine documentation"
            compact
        />
        {plasmidPresetOn && engine === 'mafft' && <div role="status" className="alignment-preset">
            <p><strong>Plasmid settings applied:</strong> MAFFT, Auto strategy (MAFFT picks the most accurate method your set size allows), output in the order you picked.</p>
            <p>Plasmids are circular, so make sure they all start at the same position and point the same way before aligning, or matching regions will appear split.</p>
            <button type="button" className={inputClass} onClick={() => { setDrafts(previous => ({...previous, mafft: structuredClone(defaults.mafft)})); setPlasmidPresetOn(false); }}>Use plain MAFFT defaults instead</button>
        </div>}
        {hasQueryClient && <ExecutionTargetPicker value={executionTargetId} onChange={setExecutionTargetId} disabled={busy || (setup.active && !setup.setup)} />}
        <fieldset disabled={busy || (setup.active && !setup.setup)}>
            <legend>Input</legend>
            <div className="alignment-settings-grid">
                <label data-setting="molecule" className="alignment-setting"><span className="alignment-setting-name">Molecule</span><select aria-label="Molecule" className={inputClass} value={molecule} onChange={e=>chooseMolecule(e.target.value as Molecule)}>{moleculeOptions.map(x=><option key={x} value={x}>{x === 'protein' ? 'Protein' : x.toUpperCase()}</option>)}</select></label>
                <label data-setting="engine" className="alignment-setting"><span className="alignment-setting-name">Engine</span><select aria-label="Engine" className={inputClass} value={engine} onChange={e=>setEngine(e.target.value as Engine)}>{(['mafft','famsa','muscle','twilight'] as Engine[]).map(x=><option key={x} value={x} disabled={unavailable(x)}>{engineLabels[x]}{unavailable(x) ? ' — not for this molecule' : ''}</option>)}</select><span className="alignment-setting-help">{engineHelp[engine]}</span></label>
            </div>
            <label data-setting="fasta" className="alignment-setting alignment-setting-wide"><span className="alignment-setting-name">Sequences (FASTA)</span><textarea aria-label="FASTA roster" className={`${inputClass} block w-full font-mono`} rows={8} placeholder={'>sequence_1\nMKV...\n>sequence_2\nMKI...'} value={fasta} onChange={e=>setFasta(e.target.value)}/></label>
            <p className="alignment-hint">One sequence per FASTA record: a line starting with &gt; and a name, then the sequence. Duplicates are kept as separate rows.</p>
            <MolecularAlignmentSourceList sources={molecularSources} query={molecularQuery}
                onRemove={source => { setMolecularSources(previous => previous.filter(value => value !== source)); dropMolecularParam(source); }}
                onClear={() => { setMolecularSources([]); dropMolecularParam(); }} />
            {molecularMismatch && <p role="alert">The selected saved sequences do not match the molecule setting. Choose the matching molecule or remove those sequences.</p>}
            {setup.active && setup.setup && <ProjectDatasetPicker key={`${setup.setup.project_id}:${setup.setup.setup_context_id}`} projectId={setup.setup.project_id} globalId={setup.setup.global_experiment_id} domainId={setup.setup.domain_experiment_id} rows={datasetRows} onChange={setDatasetRows}/>}
            {requestIdentityWarning(datasetRows) && <p role="status">Some selected sequences changed since you picked them.</p>}
            {datasetRows.some(x=>x.resolved.status === 'resolved' && x.resolved.molecule && x.resolved.molecule !== molecule) && <p role="status">Some selected sequences are a different molecule type. Check the Molecule setting.</p>}
        </fieldset>
        <fieldset disabled={busy || (setup.active && !setup.setup)}>
            <legend>{engineLabels[engine]} settings</legend>
            <div className="alignment-settings-grid">
                <label data-setting="threads" className="alignment-setting" title="threads"><span className="alignment-setting-name">Threads</span><input aria-label="Threads" className={inputClass} type="number" min={1} step={1} value={String(settings.threads)} onChange={e=>update('threads',e.target.value === '' ? null : Number(e.target.value))}/><span className="alignment-setting-help">CPU cores to use. More is faster.</span></label>
                {fields.filter(field => primary.has(field.key)).map(renderField)}
            </div>
            <details className="alignment-expert">
                <summary>Expert settings ({fields.filter(field => !primary.has(field.key)).length})</summary>
                <p className="alignment-hint">Only change these if you know you need to. Blank means the engine's own default. Hover a setting for a short description.</p>
                <div className="alignment-settings-grid">{fields.filter(field => !primary.has(field.key)).map(renderField)}</div>
                {engine === 'mafft' && <p className="alignment-hint">Some settings only apply to certain strategies. Conflicts are reported in the engine log.</p>}
                {engine === 'muscle' && <p className="alignment-hint">Some MUSCLE settings can't be combined. Conflicts are reported in the engine log.</p>}
            </details>
            {engine === 'muscle' && settings.mode === 'align' && <p className="alignment-hint">MUSCLE Align decides for itself whether the sequences are DNA or protein; it does not use the molecule chosen here.</p>}
            {engine === 'muscle' && molecule !== 'protein' && <p className="alignment-hint">Scoring: {settings.hmmin === nucleotideIdentityHmm ? 'Sequence identity — for near-identical DNA/RNA.' : settings.hmmin === null ? 'MUSCLE default — may misplace gaps in near-identical sequences.' : 'Custom HMM.'} Change it under Expert settings → HMM parameters file.</p>}
            <div className="alignment-actions">
                <button type="button" disabled={molecularBlocked} onClick={()=>void run('launch')} className={`${inputClass} alignment-action`}>Start run</button>
                {setup.active && <button type="button" onClick={()=>void run('save')} className={inputClass}>Save Project draft</button>}
            </div>
        </fieldset>
        {error && <p role="alert">{error}</p>}{contextId && !job && <div title={`Launch context ${contextId}`}><p>Waiting for the run to start.</p><button type="button" disabled={busy} onClick={()=>void recover()} className={inputClass}>Find my run</button></div>}{job && <div role="status"><p>Run submitted. <Link to={`/alignments/jobs/${encodeURIComponent(job)}`} title={job}>Open run</Link></p>
            {contextId && <><button type="button" disabled={busy} onClick={()=>void retryBinding()} className={inputClass} title={`Launch context ${contextId}`}>Link to project again</button>{returnUri && <> <Link to={returnUri}>Return to Project</Link></>}</>}
        </div>}
    </section>;
}
