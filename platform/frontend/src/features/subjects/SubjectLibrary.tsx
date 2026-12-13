import { useRef, useState, type FormEvent } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '../../lib/api/http';
import { listProjects } from '../../lib/projectManager';
import { FrustrationLinks, useEvidence, type Entry } from './StructureEvidence';

const field='rounded-md border border-border-primary bg-surface-secondary px-3 py-2 text-sm min-w-0';
const btn='rounded-md border border-accent/60 px-3 py-2 text-sm text-accent hover:bg-accent/10 disabled:opacity-50';
const card='rounded-xl border border-border-primary p-4 space-y-3';
const base='/api/subjects';
const itemPath=(id:string)=>'/subjects/'+encodeURIComponent(id);
const kinds=['protein','construct','variant','complex','structure','ensemble'];
type Page = {items:Entry[];total:number};
const keyFor=(e:Entry)=>e.design_id && e.filename && e.producer
    ? `${e.producer} · ${e.filename}`
    : [e.name,e.organism,e.accession,e.producer].filter(Boolean).join(' · ');
function problem(error:unknown){
    const detail=(error as {response?:{data?:{detail?:unknown}}})?.response?.data?.detail;
    return typeof detail==='string'?detail:'Could not save this change. Refresh to check the latest revision.';
}
function Editor({record,done}:{record?:Entry; done:(id:string)=>void}) {
    const key=useRef('');
    const save=useMutation({mutationFn:async (form:HTMLFormElement)=>{
        const body=Object.fromEntries(new FormData(form));
        const metadata={...body,aliases:String(body.aliases).split(',').map(x=>x.trim()).filter(Boolean)};
        if(record) return (await api.post<Entry>(`${base}/${record.id}/revisions`,{...metadata,archived:body.archived==='yes',expected_revision:record.revision})).data;
        key.current ||= crypto.randomUUID();
        return (await api.post<Entry>(base,metadata,{headers:{'Idempotency-Key':key.current}})).data;
    },onSuccess:r=>done(r.id)});
    return <form className="grid gap-3 sm:grid-cols-2" onSubmit={e=>{e.preventDefault();save.mutate(e.currentTarget);}}>
        {!record && <select className={field} name="kind" aria-label="Record type">{kinds.map(k=><option key={k}>{k}</option>)}</select>}
        <input className={field} name="name" required maxLength={255} defaultValue={record?.name} aria-label="Name" placeholder="Name"/>
        <input className={field} name="organism" defaultValue={record?.organism} aria-label="Organism" placeholder="Organism"/>
        <input className={field} name="accession" defaultValue={record?.accession} aria-label="Accession" placeholder="Accession"/>
        <input className={field} name="aliases" defaultValue={record?.aliases?.join(', ')} aria-label="Aliases" placeholder="Aliases, comma separated"/>
        {record && <label>Library visibility <select className={field} name="archived" defaultValue={record.archived?'yes':'no'}>
            <option value="no">Active</option><option value="yes">Archived</option></select></label>}
        <input className={field} name="notes" defaultValue={record?.notes} aria-label="Notes" placeholder="Notes"/>
        <button className={btn} disabled={save.isPending}>{record?'Save revision':'Create record'}</button>
        {save.error && <p role="alert">{problem(save.error)}</p>}
    </form>;
}
function Participants({run}:{run:string}) {
    const [offset,setOffset]=useState(0);
    const [open,setOpen]=useState(false);
    const query=useQuery({queryKey:['participant-page',run,offset],enabled:open,queryFn:async({signal})=>
        (await api.get<Page & {distinct:number}>(`${base}/participants/${encodeURIComponent(run)}`,{signal,params:{offset,limit:25}})).data});
    const [params]=useSearchParams();
    return <details onToggle={e=>setOpen(e.currentTarget.open)} className="my-1 text-sm">
        <summary className="cursor-pointer text-accent">Participating models</summary>
        {query.data?<><p>{query.data.distinct} models · {query.data.total} roles</p>
            {query.data.items.map(r=><p key={`${r.id}:${r.role}:${r.scope}`} className="break-words">{r.role} {r.scope} · <Link className="text-accent" to={itemPath(r.id)+'?'+params.toString()}>{r.name}</Link></p>)}
            {offset>0 && <button className={btn} onClick={()=>setOffset(offset-25)}>Previous</button>}
            {offset+25<query.data.total && <button className={btn} onClick={()=>setOffset(offset+25)}>Next</button>}
        </>:query.isError?'Participants unavailable.':'Loading…'}
    </details>;
}
function ExactSurface({entries}:{entries:Entry[]}) {
    const [params]=useSearchParams();
    const cache=useQueryClient();
    const jobs=[...new Set(entries.map(e=>e.job_id!))];
    const launch=useMutation({mutationFn:async(form:HTMLFormElement)=>{
        const {startStructuralBatch}=await import('../projectAnalytics/projectAnalyticsApi');
        const options=new FormData(form);
        return startStructuralBatch('surface',{job_ids:jobs,exact_design_ids:entries.map(e=>e.design_id),
            reference_job_id:jobs[0],anchor_chain:options.get('anchor'),ionic_strength_mM:Number(options.get('salt'))});
    },onSuccess:()=>{void cache.invalidateQueries({queryKey:['subject-evidence']});}});
    return <details className={card}><summary className="cursor-pointer text-accent">{entries.length===1?'Analyze this exact model':`Analyze ${entries.length} exact models`}</summary>
        <p>Surface SASA and screened ESP · {entries.length} models from {jobs.length} jobs</p>
        <p>First selection sets the reference job. Samples from the same job run in separate parts. Each additional reference sample starts another part. No comparisons between parts.</p>
        <ol className="max-h-52 overflow-auto break-all">{entries.map((r,i)=><li key={r.id}>{i+1}. {r.name}</li>)}</ol>
        {!launch.data && <form className="flex flex-wrap gap-2" onSubmit={e=>{e.preventDefault();launch.mutate(e.currentTarget);}}>
            <label>Chain <input className={field+' w-20'} name="anchor" defaultValue="A" required/></label>
            <label>Salt (mM) <input className={field+' w-24'} name="salt" required type="number" defaultValue="150" min="0.01" max="5000" step="any"/></label>
            <button className={btn} disabled={launch.isPending}>Run surface analysis</button></form>}
        {launch.error && <p role="alert">Submission not confirmed. Check the selected models before retrying.</p>}
        {launch.data?.map((part,i)=>{
            const reference=entries.find(e=>e.design_id===part.reference_design_id);
            return <p key={part.run_id}>{reference?
                <Link className="text-accent" to={`${itemPath(reference.id)}/analysis/${encodeURIComponent(part.run_id)}?${params}`}>Open part {i+1} · {reference.name}</Link>:
                `Part ${i+1} · reference not reported`} · {part.status} at submission</p>;
        })}
    </details>;
}
function Catalogue({pin}:{pin?:(row:Entry)=>void}) {
    const [params,setParams]=useSearchParams();
    const [local,setLocal]=useState(new URLSearchParams());
    const [selection,setSelection]=useState<Entry[]>([]);
    const [inputSelection,setInputSelection]=useState<string[]>([]);
    const cache=useQueryClient();
    const active=pin?local:params;
    const q=active.get('q')??''; const project=active.get('project')??'';
    const view=active.get('view')||'names';
    const archived=!pin && view==='archived';
    const native=view==='inputs';
    const models=view==='models'; const jobId=models?active.get('job')||'':'';
    const subjectId=models?active.get('subject')||'':''; const coverage=models?active.get('coverage')||'':'';
    const recordKind=(view==='names' || archived)?(active.get('kind')??''):'';
    const external=pin && !models && !native && view!=='names';
    const batchAdopt=useMutation({
        mutationFn:async(keys:string[])=>(await api.post<{items:{id:string;ref:string}[];created:number}>(`${base}/adopt`,{inputs:keys})).data,
        onSuccess:()=>{
            setInputSelection([]);
            void cache.invalidateQueries({queryKey:['subject-page']});
            void cache.invalidateQueries({queryKey:['subject-evidence']});
        },
    });
    const needsProject=external && !['job','protein_sequence','molecular'].includes(view);
    const ready=!needsProject || Boolean(project);
    const offset=Number(active.get('offset'))||0;
    const change=(updates:Record<string,string>)=>{
        batchAdopt.reset();
        const next=new URLSearchParams(active);next.delete('offset');
        Object.entries(updates).forEach(([k,v])=>v?next.set(k,v):next.delete(k));
        if(pin)setLocal(next);else setParams(next,{replace:true});
    };
    const projects=useQuery({queryKey:['subject-projects'],queryFn:({signal})=>listProjects(signal),enabled:!pin||Boolean(needsProject)});
    const matching=useQuery({queryKey:['subject-page','model-count',q,project],enabled:!pin && view==='names',
        queryFn:async({signal})=>(await api.get<Page>(base+'/models',{params:{q,project_id:project||undefined,limit:1},signal})).data.total});
    const modelSearch=new URLSearchParams({view:'models'});
    if(q)modelSearch.set('q',q);
    if(project)modelSearch.set('project',project);
    const page=useQuery({queryKey:['subject-page',view,q,project,offset,coverage,jobId,subjectId,recordKind],enabled:ready,queryFn:async({signal})=>
        (await api.get<Page>(base+(models?'/models':native?'/inputs':external?'/sources':''),{params:{q,offset,archived:archived||undefined,job_id:jobId||undefined,subject_id:subjectId||undefined,limit:25,coverage:coverage||undefined,kind:external?view:(recordKind||undefined),project_id:project||undefined},signal})).data});
    return <section className={card}>
        <div className="flex gap-2 flex-wrap">
            <select className={field} aria-label="Collection" value={view} onChange={e=>{setInputSelection([]);change({view:e.target.value,job:'',subject:'',coverage:'',kind:''});}}>
                <option value="names">Named records</option><option value="inputs">Protein inputs</option><option value="models">Structures by model</option>
                {!pin && <option value="archived">Archived records</option>}
                {pin && <><option value="job">Jobs</option><option value="protein_sequence">Protein sequences</option><option value="molecular">Molecular revisions</option>
                    <option value="alignment">Family alignments</option><option value="sequencing">Sequencing evidence</option>
                    <option value="statistics">Saved analyses and statistics</option><option value="molecular_evidence">Molecular evidence</option></>}
            </select>
            {(view==='names' || archived) && <select className={field} aria-label="Record kind" value={recordKind} onChange={e=>change({kind:e.target.value})}>
                <option value="">All types</option>{kinds.map(k=><option key={k} value={k}>{k}</option>)}
            </select>}
            {(!pin || needsProject) && <select className={field+' max-w-[16rem] truncate'} aria-label="Project" value={project} onChange={e=>{setSelection([]);setInputSelection([]);change({project:e.target.value,coverage:''});}}>
                <option value="">{needsProject?'Choose project':'All accessible records'}</option>{projects.data?.items.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}
            </select>}
            {models && <select className={field} aria-label="Coverage" value={coverage} onChange={e=>change({coverage:e.target.value})}>
                <option value="">All models</option><option value="unlinked">No named record</option>
                <option value="frustration">Saved Frustration</option><option value="no_frustration">No saved Frustration</option>
                <option value="surface">Surface result</option><option value="no_surface">No surface result</option>
                <option value="comparison">Pose comparison</option>{project && <option value="direct">Direct project members</option>}
            </select>}
            <input className={field+' flex-1 min-w-[14rem]'} type="search" aria-label="Search library" placeholder={models?'Model or prediction name':external?'Search sources':'Name, alias, organism, sequence or accession'} value={q} onChange={e=>change({q:e.target.value})}/>
        </div>
        {!pin && view==='names' && matching.data!==undefined && matching.data>0 &&
            <Link className="inline-block text-accent" to={'/subjects?'+modelSearch}>{matching.data} matching {matching.data===1?'model':'models'} · Browse structures</Link>}
        {!pin && view==='names' && <Link className="block text-accent" to={'/subjects?'+new URLSearchParams({...Object.fromEntries(modelSearch),view:'inputs'})}>Browse protein inputs by name</Link>}
        {subjectId && <p>Models linked to <Link className="text-accent" to={itemPath(subjectId)}>this record</Link> · <button onClick={()=>change({subject:''})}>Clear record filter</button></p>}
        {jobId && <p>Outputs of <Link className="text-accent" to={itemPath('job:'+jobId)}>this job</Link> · <button onClick={()=>change({job:''})}>Clear job filter</button></p>}
        {models && !pin && selection.length>0 && <><ExactSurface key={selection.map(x=>x.id).join()} entries={selection}/>
            <button className={btn} onClick={()=>setSelection([])}>Clear selection</button></>}
        {native && !pin && (inputSelection.length>0 || page.data?.items.some(r=>!r.records?.length) || batchAdopt.isSuccess || Boolean(batchAdopt.error)) && <div className="flex flex-wrap items-center gap-2 text-sm">
            {page.data?.items.some(r=>!r.records?.length) && <button type="button" className={btn} onClick={()=>{
                const unadopted=page.data!.items.filter(r=>!r.records?.length).map(r=>r.id);
                setInputSelection(prev=>[...new Set([...prev,...unadopted])].slice(0,200));
            }}>Select unadopted on page</button>}
            {inputSelection.length>0 && <>
                <button type="button" className={btn} disabled={batchAdopt.isPending} onClick={()=>batchAdopt.mutate(inputSelection)}>
                    Adopt {inputSelection.length} {inputSelection.length===1?'input':'inputs'} as named {inputSelection.length===1?'construct':'constructs'}
                </button>
                <button type="button" className={btn} onClick={()=>setInputSelection([])}>Clear selection</button>
            </>}
            {batchAdopt.isSuccess && <span role="status">Adopted ({batchAdopt.data.created} new)</span>}
            {batchAdopt.error && <span role="alert">{problem(batchAdopt.error)}</span>}
        </div>}
        {!ready?<p>Choose the source project.</p>:page.isPending?<p>Loading…</p>:page.isError?<p role="alert">Library unavailable.</p>:<>
            <p className="text-sm text-content-secondary">{page.data.total} {models?(page.data.total===1?'model':'models'):native?'protein inputs':external?'sources':'named records'}{project && !models && !native && !external?' · direct and from project predictions':''}</p>
            {page.data.items.map(row=><div key={row.id} className="border-t border-border-primary py-2 break-words">
                {models && !pin && <input type="checkbox" className="mr-2" aria-label={'Select '+row.name} checked={selection.some(r=>r.id===row.id)}
                    onChange={e=>setSelection(e.target.checked?[...selection,row]:selection.filter(r=>r.id!==row.id))}/>}
                {native && !pin && !row.records?.length && <input type="checkbox" className="mr-2" aria-label={'Select input '+row.name} checked={inputSelection.includes(row.id)}
                    onChange={e=>setInputSelection(e.target.checked?[...inputSelection,row.id].slice(0,200):inputSelection.filter(k=>k!==row.id))}/>}
                {pin?<button className="text-left text-accent" onClick={()=>pin({...row,family:view==='alignment'})}>{keyFor(row)}</button>:
                 <Link className="text-accent" to={itemPath(row.id)+'?'+active.toString()}>{keyFor(row)}</Link>}
                {!!row.input_count && <p>{row.input_count>1?`${row.input_count} linked inputs`:copies(row)}</p>}
                {native && <p>{copies(row)} · {row.output_count} models</p>}
                {native && !pin && row.records?.map(r=><Link className="block text-accent" key={r.id+':'+r.scope} to={itemPath(r.id)}>Construct: {r.name}{r.scope?` ${r.scope}`:''}</Link>)}
                <p className="text-xs text-content-secondary">{[external && row.kind && row.name.startsWith(row.kind)?view:row.kind, row.status, row.membership, row.length?`length ${row.length}`:'', row.revision?`revision ${row.revision}`:''].filter(Boolean).join(' · ')}</p></div>)}
            <div className="flex gap-3">{offset>0 && <button className={btn} onClick={()=>change({offset:String(Math.max(offset-25,0))})}>Previous</button>}
                {offset+25<page.data.total && <button className={btn} onClick={()=>change({offset:String(offset+25)})}>Next</button>}</div>
        </>}
    </section>;
}
function InputLinks({rows,query}:{rows:Entry[];query:URLSearchParams}) {
    return <section className={card}><h2>Protein inputs</h2>
        {rows.map(row=><div key={row.id} className="break-words">
            <Link className="text-accent" to={itemPath(row.id)+'?'+query}>{row.name}</Link>
            {' · '}{copies(row)}
            {row.records?.map(record=><p key={record.id+':'+record.scope}>Named record: <Link className="text-accent" to={itemPath(record.id)}>{record.name}</Link> {record.scope}</p>)}
        </div>)}
    </section>;
}

function copies(row:Entry) {
    return row.copies?.length ? `Input ${row.copies.join(', ')}` : `${row.copy_count??1} copies · chain mapping unavailable`;
}

function coverageLabel(frustration:number,surfaces:number,poses:number) {
    const count=(n:number,label:string)=>`${n} ${label}${n===1?'':'s'}`;
    return [count(frustration,'Frustration result'),count(surfaces,'surface run'),count(poses,'pose comparison')].join(' · ');
}

function OutputRoster({id}:{id:string}) {
    type Resolved = {design_id:string; summaries:Record<string,string[]>;analyses:{role:string;run_id:string;scope:string}[]};
    const [offset,setOffset]=useState(0);
    const models=useQuery({queryKey:['subject-page','outputs',id,offset],queryFn:async({signal})=>{
        const page=(await api.get<Page>(base+'/models',{params:{subject_id:id,offset,limit:25},signal})).data;
        if(!page.items.length)return {page,all:new Map<string,Resolved>()};
        const details=(await api.post<{items:Resolved[]}>(base+'/resolve',{design_ids:page.items.map(x=>x.design_id)},{signal})).data;
        return {page,all:new Map(details.items.map(item=>[item.design_id,item]))};
    }});
    if(models.isError)return <p role="alert">Model coverage unavailable.</p>;
    if(!models.data)return <p>Loading linked models…</p>;
    const {page,all}=models.data;
    if(!page.total)return null;
    return <section className={card}><h2>Linked structures ({page.total})</h2>
        {page.items.map(m=>{
            const row=all.get(m.design_id!);
            return <div className="break-words" key={m.id}>
                <Link className="text-accent" to={itemPath(m.id)+'?from='+encodeURIComponent(id)}>{keyFor(m)}</Link>
                {row?<p className="text-sm text-content-secondary">{coverageLabel(
                    Object.values(row.summaries).filter(v=>v.length).length,
                    new Set(row.analyses.filter(a=>a.role==='measured').map(a=>a.run_id)).size,
                    new Set(row.analyses.filter(a=>a.role==='participant').map(a=>a.run_id)).size)}</p>:<p>Coverage unavailable</p>}
            </div>;
        })}
        {offset>0 && <button className={btn} onClick={()=>setOffset(offset-25)}>Previous models</button>}
        {offset+25<page.total && <button className={btn} onClick={()=>setOffset(offset+25)}>More models</button>}
    </section>;
}

function AlignmentScope({entry}:{entry:Entry}) {
    const root=`/api/family-msa/projects/${encodeURIComponent(entry.project_id!)}/receipts/${encodeURIComponent(entry.receipt_id!)}`;
    const [choice,setChoice]=useState('');
    const manifest=useQuery({queryKey:['retained-members',root],retry:false,queryFn:async({signal})=>
        (await api.get<{artifacts:{id:string;role:string;logical_path:string}[]}>(root,{signal})).data.artifacts.filter(a=>a.role==='alignment')});
    const members=manifest.data??[];
    const artifact=choice||(members.length===1?members[0].id:'');
    const rows=useQuery({queryKey:['retained-rows',root,artifact],enabled:!!artifact,retry:false,queryFn:async({signal})=>
        (await api.get<{rows:{row_id:string;label:string}[]}>(root+'/documents/'+encodeURIComponent(artifact),{signal})).data.rows});
    return <>{members.length>1 && <select className={field} aria-label="Alignment member" value={choice} onChange={e=>setChoice(e.target.value)}>
        <option value="">Choose a member</option>{members.map(m=><option key={m.id} value={m.id}>{m.logical_path}</option>)}</select>}
        <select className={field} key={artifact} name="scope" aria-label="Alignment row">
            <option value="">Whole alignment</option>
            {rows.data?.map((r,i)=><option key={r.row_id} value={'row:'+JSON.stringify([artifact,r.row_id])}>{i+1}. {r.label} · {r.row_id}</option>)}
        </select>{(manifest.isError||rows.isError) && <p>Individual rows unavailable.</p>}</>;
}

function RecordView({id}:{id:string}) {
    const [params]=useSearchParams(); const project=params.get('project');
    const [offset,setOffset]=useState(0);
    const {data,isError,refetch}=useEvidence(id,offset);
    const [editing,setEditing]=useState(false);const [choosing,setChoosing]=useState(false);
    const [picked,setPicked]=useState<Entry>();const [organize,setOrganize]=useState(false);
    const projects=useQuery({queryKey:['subject-projects'],queryFn:({signal})=>listProjects(signal),enabled:organize});
    const memberships=useQuery({queryKey:['subject-memberships',id],enabled:organize,queryFn:async({signal})=>
        (await api.get<{project_ids:string[]}>(`${base}/${encodeURIComponent(id)}/memberships`,{signal})).data.project_ids});
    const cache=useQueryClient();
    const refresh=()=>{void cache.invalidateQueries({queryKey:['subject-page']});void cache.invalidateQueries({queryKey:['subject-evidence']});};
    const change=useMutation({mutationFn:({route,payload}:{route:string;payload:object})=>api.post(`${base}/${route}`,payload),
        onSuccess:()=>{refresh();void cache.invalidateQueries({queryKey:['subject-memberships']});setChoosing(false);setPicked(undefined);}});
    if(!data)return <p>{isError?'Record not available.':'Loading…'}</p>;
    const r=data.source;const native=id.startsWith('input:');const primary=Boolean(r.revision || r.design_id || native);
    const add=(e:FormEvent<HTMLFormElement>)=>{
        e.preventDefault();change.mutate({route:encodeURIComponent(id)+'/links',payload:{ref:picked?.id,...Object.fromEntries(new FormData(e.currentTarget))}});
    };
    return <>
        <Link className="text-accent" to={'/subjects?'+params.toString()}>Back to library</Link>
        {params.get('from') && <Link className="ml-4 text-accent" to={itemPath(params.get('from')!)}>Return to record</Link>}
        <section className={card}>
            <div className="text-sm text-content-secondary">{r.kind} {r.status}{r.revision?` · revision ${r.revision}`:''}</div>
            <h1 className="break-words text-2xl font-semibold">{r.design_id?keyFor(r):r.name}</h1>
            {r.design_id && r.filename && <details><summary>Original model name</summary><p className="break-all">{r.name}</p></details>}
            <p>{[r.organism,r.accession,...(r.aliases??[])].filter(Boolean).join(' · ')}</p>{r.notes && <p>{r.notes}</p>}
            <div className="flex gap-2 flex-wrap">
                {r.href && <Link className={btn} to={r.href}>{r.design_id?'Open exact model':'Open original record'}</Link>}
                {r.job_id && <Link className={btn} to={`/jobs/${encodeURIComponent(r.job_id)}`}>Prediction job</Link>}
                {r.job_id && <Link className={btn} to={itemPath('job:'+r.job_id)}>Job records</Link>}
                {r.input_model && <Link className={btn} to={itemPath(r.input_model.id)}>Source structure: {r.input_model.name}</Link>}
                {!native && !!r.output_count && <Link className={btn} to={'/subjects?view=models&job='+encodeURIComponent(id.slice(4))}>Output models ({r.output_count})</Link>}
                {native && !(r.has_component_link ?? data.links.some(l=>l.role==='component'&&!l.outgoing)) && (
                    r.adopted_record ? <>
                        <Link className={btn} to={itemPath(r.adopted_record.id)}>Open construct: {r.adopted_record.name}</Link>
                        <button className={btn} disabled={change.isPending} onClick={()=>change.mutate({route:encodeURIComponent(r.adopted_record!.id)+'/links',payload:{ref:id,role:'component',scope:''}})}>Relink to {r.adopted_record.name}</button>
                    </> : <button className={btn} disabled={change.isPending} onClick={()=>change.mutate({route:'adopt',payload:{inputs:[id]}})}>Save as named construct</button>
                )}
                {r.revision && <Link className={btn} to={'/subjects?view=models&subject='+encodeURIComponent(id)}>Browse linked models</Link>}
                {r.revision && <button className={btn} onClick={()=>setEditing(!editing)}>Edit record</button>}
                {primary && <><button className={btn} onClick={()=>setOrganize(!organize)}>Projects</button>
                <button className={btn} onClick={()=>{setChoosing(!choosing);setPicked(undefined);}}>Link a record or model</button></>}
            </div>
            {native && <p>{r.producer} · {copies(r)} · MSA: {r.msa_setting===false?'disabled':`retained input not verified${r.msa_provider?' (requested '+r.msa_provider+')':''}`}</p>}
            {r.sequence && <details><summary>Saved amino-acid sequence · {r.sequence.length} residues</summary><code className="break-all">{r.sequence}</code></details>}
            {editing && <Editor record={r} done={()=>{setEditing(false);refresh();}}/>}
            {organize && memberships.data && <p>Direct membership: {memberships.data.length ? projects.data?.items.filter(p=>memberships.data.includes(p.id)).map(p=>p.name).join(', ') : 'None'}</p>}
            {organize && <form className="flex flex-wrap gap-2" onSubmit={e=>{e.preventDefault();const d=new FormData(e.currentTarget);
                change.mutate({route:encodeURIComponent(id)+'/membership',payload:{project_id:d.get('project'),include:d.get('action')==='add'}});}}>
                <select required name="project" className={field} aria-label="Membership project" defaultValue={project??''}><option value="">Select project</option>{projects.data?.items.map(p=><option key={p.id} value={p.id}>{p.name}</option>)}</select>
                <select name="action" className={field} aria-label="Membership action"><option value="add">Add to project</option><option value="remove">Remove direct membership</option></select>
                <button className={btn} disabled={change.isPending}>Apply</button></form>}
            {change.isSuccess && <p role="status">Saved</p>}{change.error && <p role="alert">{problem(change.error)}</p>}
        </section>
        {choosing && (!picked?<Catalogue pin={setPicked}/>:<form onSubmit={add} className={card}><p>{picked.name}</p>
            <select name="role" className={field} aria-label="Relationship" defaultValue={picked.family?'alignment':picked.id.startsWith('input:')?'component':picked.id.startsWith('aa:')?'sequence':picked.id.startsWith('dna:')?'encoding':picked.id.startsWith('job:')?'input':picked.id.startsWith('receipt:')?'related':'model'}>{['model','component','variant','derived','reference','related','sequence','encoding','input','output','alignment','sample','observation','analysis','comparison'].map(k=><option key={k}>{k}</option>)}</select>
            {picked.family?<AlignmentScope entry={picked}/>:<input name="scope" className={field} placeholder="Chain, region, row or barcode" aria-label="Scope"/>}<div className="flex flex-wrap gap-2"><button disabled={change.isPending} className={btn}>Link</button><button type="button" className={btn} onClick={()=>setPicked(undefined)}>Change source</button></div></form>)}
        {data.frustration.length>0 && <section className={card}><h2>Frustration</h2><FrustrationLinks data={data}/></section>}
        {!!data.inputs?.length && <InputLinks rows={data.inputs} query={params}/>}
        {(r.revision || native) && <OutputRoster id={id}/>}
        {r.design_id && <ExactSurface entries={[r]}/> }
        {(data.links.length>0 || offset>0) && <section className={card}><h2>Related records</h2>{data.links.map(l=><div key={l.id} className="flex flex-wrap gap-3 items-center break-words">
            <span>{l.role} {l.row_href?<Link className="text-accent" to={l.row_href}>Open exact row</Link>:l.scope}</span>{l.name?<span className="flex-1 min-w-0 break-all"><Link className="text-accent" to={itemPath(l.other_id)+'?'+params.toString()}>{l.name}</Link>{(l.other_kind||l.other_context) && <span className="ml-2 text-xs text-content-secondary">{[l.other_kind,l.other_context].filter(Boolean).join(' · ')}</span>}</span>:<span>Unavailable</span>}
            {l.model_coverage && <span className="text-sm text-content-secondary">On this model: {coverageLabel(l.model_coverage.frustration,l.model_coverage.surface,l.model_coverage.comparison)}</span>}
            {l.outgoing && <button className={btn} disabled={change.isPending} onClick={()=>change.mutate({route:encodeURIComponent(id)+'/links',payload:{ref:l.ref,role:l.role,scope:l.scope,withdraw:true}})}>Unlink</button>}</div>)}
            {offset>0 && <button className={btn} onClick={()=>setOffset(offset-25)}>Previous records</button>}
            {data.has_more_links && <button className={btn} onClick={()=>setOffset(offset+25)}>More records</button>}
        </section>}
        {data.analyses.some(a=>a.role==='direct') && <details className={card}><summary>Direct model analyses</summary>
            {data.analyses.filter(a=>a.role==='direct').map(a=><p key={a.run_id}>{a.kind.replaceAll('_',' ')} · {a.status}</p>)}</details>}
        {data.analyses.some(a=>a.role!=='direct') && <section className={card}><h2>Used in analyses</h2>{data.analyses.filter(a=>a.role!=='direct').map(a=>{
            const label=[a.kind.replaceAll('_',' '),[a.role,a.scope].filter(Boolean).join(' '),a.status].filter(Boolean).join(' · ');
            return <div key={[a.run_id,a.role,a.scope].join(':')}>{<Link className="text-accent" to={`${itemPath(id)}/analysis/${encodeURIComponent(a.run_id)}?${params}`}>{label}</Link>}{a.role!=='selected' && <Participants run={a.run_id}/>}</div>;
        })}</section>}
        {isError && <button className={btn} onClick={()=>void refetch()}>Reload record</button>}
    </>;
}
export default function SubjectLibrary(){
    const {id}=useParams();const go=useNavigate(); const cache=useQueryClient();
    return <div className="mx-auto max-w-5xl space-y-4 p-5 text-content-primary">
        {id?<RecordView key={id} id={id}/>:<><h1 className="text-2xl font-semibold">Proteins & structures</h1>
            <details className={card}><summary className="cursor-pointer text-accent">New named record</summary>
                <Editor done={rid=>{void cache.invalidateQueries({queryKey:['subject-page']});go(itemPath(rid));}}/></details>
            <Catalogue/></>}
    </div>;
}
