import { useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { api } from '../../lib/api/http';

export interface Entry {
    id: string; name: string; kind: string; job_id?: string; design_id?: string; href?: string;
    revision?: number; aliases?: string[]; accession?: string; organism?: string; notes?: string;
    output_count?: number; input_model?: Entry | null; status?: string;
    input_count?:number; family?:boolean; project_id?:string; receipt_id?:string; membership?: string; component?: string; copies?: string[]; copy_count?: number; ordinal?: number;
    records?: {id:string;name:string;scope:string}[]; msa_setting?: boolean; msa_provider?: string;
    filename?: string; producer?: string; archived?: boolean; sequence?: string; length?: number; role?: string; scope?: string;
    has_component_link?: boolean; adopted_record?: { id: string; name: string; archived?: boolean } | null;
}
export interface Evidence {
    inputs?: Entry[]; source: Entry; has_more_links?: boolean;
    links: { row_href?:string|null; id: string; ref: string; subject_id: string; other_id: string; name: string | null; other_kind?: string | null; other_context?: string | null; role: string; scope: string; outgoing: boolean; model_coverage?: { frustration:number; surface:number; comparison:number } | null }[];
    frustration: { job_id: string; name: string; status: string; summary_ids: string[]; href: string }[];
    analyses: { run_id:string; kind:string; role:string; scope:string; status:string }[];
}
export function useEvidence(id: string, offset=0) {
    return useQuery({queryKey:['subject-evidence', id,offset], retry:false,
        queryFn:async ({signal})=>(await api.get<Evidence>(`/api/subjects/${encodeURIComponent(id)}/evidence`, {signal,params:{offset}})).data});
}
export function FrustrationLinks({data}:{data:Evidence}) {
    return <>{data.frustration.map(row=><div className="py-1 text-sm" key={row.job_id}>
        <Link className="text-accent underline" to={row.status==='completed'?row.href:`/jobs/${encodeURIComponent(row.job_id)}`}>{row.name}</Link>
        <span className="ml-2 text-content-secondary">{row.status} · {row.summary_ids.length} saved {row.summary_ids.length===1?'summary':'summaries'}</span>
    </div>)}</>;
}
export function StructureEvidence({designId}:{designId:string}) {
    const id = `structure:${designId}`;
    const {data} = useEvidence(id);
    return <div className="py-2 text-sm"><Link className="text-accent" to={`/subjects/${encodeURIComponent(id)}`}>Open structure record</Link>
        {data?.frustration?.length ? <><h4 className="mt-2">Existing Frustration analyses</h4><FrustrationLinks data={data}/></> : null}
    </div>;
}
export function FrustrationSource({jobId}:{jobId:string}) {
    const {data} = useQuery({queryKey:['frustration-source',jobId],retry:false,queryFn:async ({signal})=>
        (await api.post<{items:Entry[]}>('/api/subjects/resolve',{job_ids:[jobId]},{signal})).data.items[0] ?? null});
    return data ? <Link className="text-sm text-accent" to={`/subjects/${encodeURIComponent(data.id)}`}>Source structure: {data.name}</Link> : null;
}
