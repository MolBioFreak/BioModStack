import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../lib/api/http';

type Part={run_id:string;status:string};
type Batch={batch_id:string;parts:Part[]};
type Combined={models:number;selected:number;pairs:number;missing_pairs:number;missing_examples:string[][];
    unavailable:string[];rows:{reference:boolean;design_id:string;data:Record<string,unknown>}[]};
const base='/api/analytics/structural-batch';
const active=(p:Part)=>p.status==='queued'||p.status==='running';
function CombinedRows({batch}:{batch:Batch}){
    const [shown,setShown]=useState(false);
    const query=useQuery({queryKey:['combined-structural',batch.batch_id,batch.parts.map(p=>p.status)],enabled:shown,
        queryFn:async({signal})=>(await api.get<Combined>(`${base}/${batch.batch_id}`,{signal})).data});
    const data=query.data;
    function download(){
        const a=document.createElement('a');
        a.href=URL.createObjectURL(new Blob([JSON.stringify(data)],{type:'application/json'}));
        a.download=`structural-${batch.batch_id}.json`;a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
    }
    return <><button type="button" className="text-accent" aria-expanded={shown} onClick={()=>setShown(!shown)}>Combined rows</button>
        {shown && (data?<div>
            <p>{data.models} distinct models · {data.selected} selected inputs · {data.pairs} observed pairs · {data.missing_pairs} missing among identified models</p>
            {data.unavailable.length>0 && <p>{data.unavailable.length} parts without readable results. Coverage is partial.</p>}
            {data.missing_examples.length>0 && <p>Not compared: {data.missing_examples.map(pair=>pair.join(' / ')).join('; ')}</p>}
            <button type="button" className="text-accent" onClick={download}>Export rows, comparisons and part membership (JSON)</button>
            <div className="max-h-64 overflow-auto">{data.rows.map((r,i)=><details key={i}>
                <summary>{r.reference?'Reference · ':''}{String(r.data.job_name??r.data.job_id??'')} · {r.design_id}</summary>
                <pre className="whitespace-pre-wrap">{JSON.stringify(r.data,null,2)}</pre>
            </details>)}</div>
        </div>:<p>{query.isError?'Combined results unavailable.':'Reading saved rows…'}</p>)}
    </>;
}
export default function StructuralParts({runId,open}:{runId:string;open:(id:string)=>void}){
    const query=useQuery({queryKey:['structural-parts',runId],
        queryFn:async({signal})=>(await api.get<{batches:Batch[]}>(`${base}/by-run/${encodeURIComponent(runId)}`,{signal})).data.batches,
        refetchInterval:q=>q.state.data?.some(b=>b.parts.some(active))?5000:false});
    if(query.isError)return <p>Related parts unavailable.</p>;
    return <>{query.data?.map((b,i)=><div className="space-x-3 text-xs" key={b.batch_id}>
        {query.data.length>1 && <span>Selection {i+1}</span>}
        {b.parts.map((p,n)=><button type="button" key={n} disabled={p.run_id===runId||p.status==='unavailable'}
            className="text-accent disabled:text-content-muted" onClick={()=>open(p.run_id)}>Part {n+1} · {p.status}</button>)}
        <CombinedRows batch={b}/>
    </div>)}</>;
}
