export type TableMapping = {label:string; group:string; pair:string; block:string; metrics:string[]; collapse:boolean};
export interface Observation {
    label:string; group:string; pair_key:string|null; block:string|null;
    metrics: Record<string,number>; source_job_ids:string[]; source_rows:number[];
    source_models?: {design_id:string;job_id:string;row:number;metrics:string[]}[];
}
export function prepareTable(text:string, map:TableMapping, selected:readonly string[]) {
    const [head,...lines]=text.replace(/^\uFEFF/,'').trimEnd().split(/\r?\n/);
    const header=head.split('\t').map(k=>k.trim());
    if(new Set(header).size!==header.length) throw Error('Duplicate column names');
    for(const key of ['job_id',map.label,map.group,map.pair,map.block,...map.metrics]) {
        if(key && !header.includes(key)) throw Error(`Missing column: ${key}`);
    }
    if(!map.group || !map.metrics.length) throw Error('Choose a group and at least one metric');
    if(map.collapse && !map.pair) throw Error('Choose a key for averaging');
    const scope=new Set(selected);
    const buckets=new Map<string,Observation[]>();
    const excludedRows:number[]=[];
    const taxids=new Set<string>();
    const measured=Object.fromEntries(map.metrics.map(k=>[k,0]));
    let requested=0;
    lines.forEach((line,i)=>{
        if(!line.trim()) return;
        requested++;
        const cells=line.split('\t').map(v=>v.trim());
        if(cells.length>header.length) throw Error(`Extra fields on line ${i+2}`);
        const field=(key:string)=>key ? cells[header.indexOf(key)]??'' : '';
        const job=field('job_id'), group=field(map.group), pair_key=field(map.pair)||null, block=field(map.block)||null;
        if(!scope.has(job)||!group||(map.collapse&&!pair_key)){excludedRows.push(i+2);return;}
        const taxid=field('species_taxid');
        if(taxid && !/^(na|nan|null|n\/a)$/i.test(taxid))taxids.add(taxid);
        const metrics:Record<string,number>=Object.create(null);
        for(const key of map.metrics){
            const s=field(key);
            if(!s||/^(na|nan|null|n\/a)$/i.test(s)) continue;
            if(!Number.isFinite(Number(s))) throw Error(`Not numeric: ${key}, line ${i+2}`);
            measured[key]++;
            metrics[key]=Number(s);
        }
        const key=map.collapse?JSON.stringify([group,pair_key]):String(i);
        const bucket=buckets.get(key)??[];
        bucket.push({label:field(map.label)||job,group,pair_key,block,metrics,source_job_ids:[job],source_rows:[i+2],
            ...(field('design_id') ? {source_models:[{design_id:field('design_id'),job_id:job,row:i+2,metrics:Object.keys(metrics)}]} : {})});
        buckets.set(key,bucket);
    });
    const rows=Array.from(buckets.values(),bucket=>{
        const first=bucket[0];
        if(!map.collapse) return first;
        if(bucket.some(r=>r.block!==first.block)) throw Error(`Multiple blocks for ${first.pair_key}`);
        const metrics:Record<string,number>=Object.create(null);
        for(const key of map.metrics){
            const values=bucket.map(r=>r.metrics[key]).filter(Number.isFinite);
            if(values.length) metrics[key]=values.reduce((a,b)=>a+b,0)/values.length;
        }
        return {...first,label:first.pair_key!,metrics,source_job_ids:[...new Set(bucket.flatMap(r=>r.source_job_ids))],source_rows:bucket.flatMap(r=>r.source_rows),
            ...(bucket.some(r=>r.source_models) ? {source_models:bucket.flatMap(r=>r.source_models??[])} : {})};
    });
    // Resolve duplicate keys before missing-value filtering. One missing value
    // must not turn an ambiguous pair into a unique observation.
    const pairs=new Map<string,Observation[]>();
    for(const row of rows)if(row.pair_key){
        const current=pairs.get(row.pair_key)??[];
        current.push(row);pairs.set(row.pair_key,current);
    }
    const complete=[...pairs.values()].filter(side=>side.length===2&&side[0].group!==side[1].group);
    const metricPairs=Object.fromEntries(map.metrics.map(k=>[k,complete.filter(pair=>pair.every(r=>Number.isFinite(r.metrics[k]))).length]));
    return {rows,excluded:excludedRows.length,excludedRows,requested,species:taxids.size,measured,metricPairs,
        repeated:requested-excludedRows.length-rows.length};
}
export function pairAudit(rows:readonly Pick<Observation,'pair_key'|'group'>[]){
    const keys=new Map<string,Set<string>>(), duplicates=new Set<string>();
    let missing=0;
    for(const {pair_key:key,group} of rows){
        if(!key){missing++;continue;}
        const seen=keys.get(key)??new Set();
        if(seen.has(group)) duplicates.add(key);
        seen.add(group); keys.set(key,seen);
    }
    const matched=[...keys].filter(([k,v])=>v.size===2&&!duplicates.has(k)).length;
    return {matched,ambiguous:duplicates.size,incomplete:keys.size-matched-duplicates.size,missing};
}
export function referencePages(ids:readonly string[],ref:string,limit:number){
    if(!ids.includes(ref)||limit<2) throw Error('Choose a reference from the current selection');
    const others=[...new Set(ids)].filter(id=>id!==ref);
    const parts:string[][]=[];
    for(let i=0;i<others.length;i+=limit-1) parts.push([ref,...others.slice(i,i+limit-1)]);
    return parts.length?parts:[[ref]];
}

export async function collectModels<T extends {models:unknown[];models_total:number;models_offset:number}>(first:T,load:(offset:number)=>Promise<T>):Promise<T>{
    const models=first.models.slice();
    while(models.length<first.models_total){
        const page=await load(models.length);
        if(page.models_offset!==models.length||!page.models.length||page.models_total!==first.models_total) throw Error('Incomplete model page; reload the saved comparison');
        models.push(...page.models);
    }
    return {...first,models};
}
