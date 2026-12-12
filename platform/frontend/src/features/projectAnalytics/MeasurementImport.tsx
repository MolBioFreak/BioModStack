import {useMemo,useState} from 'react';
import {prepareTable,pairAudit,type TableMapping} from './analyticsDataset';
import type {CohortGroupCompareRequest} from './projectAnalyticsTypes';

export function MeasurementImport({ids,submit,busy}:{ids:readonly string[];submit:(request:CohortGroupCompareRequest)=>void;busy:boolean}) {
    const [text,setText]=useState('');
    const [map,setMap]=useState<TableMapping>({label:'',group:'',pair:'',block:'',metrics:[],collapse:false});
    const columns=text.split(/\r?\n/,1)[0].trim().split('\t').filter(Boolean);
    const preview=useMemo(()=>{
        try {return {...prepareTable(text,map,ids),error:''};}
        catch(e){return {rows:[],excluded:0,excludedRows:[],requested:0,repeated:0,species:0,measured:{} as Record<string,number>,metricPairs:{} as Record<string,number>,error:String(e)};}
    },[text,map,ids]);
    const {rows}=preview;
    const audit=pairAudit(rows);
    const groups=[...new Set(rows.map(r=>r.group))].sort();
    return <details className="rounded-lg border border-border-primary p-3 text-xs">
        <summary className="cursor-pointer font-semibold">Analyze a measurement table (TSV)</summary>
        <p className="my-2">One row per observation. Include job_id and, when available, design_id for exact model links. Only selected jobs are included. Imported measurements are user supplied, not recalculated from structures.</p>
        <input aria-label="Measurement TSV" type="file" accept=".tsv,.txt" onChange={async e=>setText(await e.target.files?.[0]?.text()??'')}/>
        {text && <div className="my-2 grid gap-3 sm:grid-cols-2">
            {([['label','Observation label'],['group','Condition'],['pair','Pair key (optional)'],['block','Random intercept (optional)']] as const).map(([key,title])=><label key={key}>{title}
                <select aria-label={title} className="block w-full bg-surface-secondary p-1" value={map[key]} onChange={e=>setMap({...map,[key]:e.target.value})}>
                    <option value="">Not set</option>{columns.map(c=><option key={c}>{c}</option>)}
                </select></label>)}
            <label>Numeric metrics (select multiple for PCA; first two also correlated)
                <select multiple aria-label="Numeric metrics" className="block w-full bg-surface-secondary p-1" value={map.metrics} onChange={e=>setMap({...map,metrics:Array.from(e.target.selectedOptions,o=>o.value)})}>{columns.map(c=><option key={c}>{c}</option>)}</select>
            </label>
            <div><label><input type="checkbox" checked={map.collapse} onChange={e=>setMap({...map,collapse:e.target.checked})}/> Average repeated rows by condition and pair key (nonmissing values per metric)</label>
            <p>{preview.error || `${rows.length} observations · ${preview.excluded} excluded · ${groups.join(' / ')}`}</p>
            {map.pair && <p>{audit.matched} pairs · {audit.ambiguous} ambiguous · {audit.incomplete} incomplete · {audit.missing} missing key. Only unique complete pairs enter paired tests. Δ = {groups[1]} − {groups[0]}.</p>}
            {!preview.error && <>
                <p>{preview.requested} input rows · {preview.requested-preview.excluded} in scope · {preview.repeated} combined by averaging
                    {preview.species>0?` · ${preview.species} distinct species taxids`:''}</p>
                {map.metrics.map(m=><p key={m}>{m}: {preview.measured[m]} numeric source rows · {rows.filter(r=>Number.isFinite(r.metrics[m])).length} numeric observations
                    {map.pair&&groups.length===2?` · ${preview.metricPairs[m]} complete numeric pairs`:''}</p>)}
                <details><summary>Trace observations to original rows</summary>
                    {preview.excludedRows.length>0 && <p>Excluded lines: {preview.excludedRows.join(', ')}</p>}
                    <div className="max-h-48 overflow-auto">{rows.map((r,i)=><p key={i}>{r.group} · {r.label} · lines {r.source_rows.join(', ')}</p>)}</div>
                </details>
            </>}
            <button type="button" className="mt-2 rounded border p-2 disabled:opacity-50" disabled={busy||groups.length<2||Boolean(map.pair && groups.length!==2)} onClick={()=>submit({
                job_ids:[...new Set(rows.flatMap(r=>r.source_job_ids))], grouping_mode:'table',pairing_mode:map.pair?'key':'none',
                observations:rows,column_mapping:map,metrics:map.metrics,run_pca:map.metrics.length>1,
                correlate_x:map.metrics.length>1?map.metrics[0]:null,correlate_y:map.metrics[1]??null,
            })}>Analyze imported observations</button></div>
        </div>}
    </details>;
}
