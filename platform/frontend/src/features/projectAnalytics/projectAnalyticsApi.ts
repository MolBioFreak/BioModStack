import { api } from '../../lib/api/http';
import type { Job } from '../../lib/api';
import { getProjectHub, type ProjectHubResponse } from '../../lib/projectManager';
import type {
    AnalysisRunEnvelope,
    CohortGroupCompareRequest,
    CohortGroupCompareResponse,
    FactorialMatrixRequest,
    FactorialMatrixResponse,
    LinkableProjectMsa,
    MsaConservationProjection,
    MsaConservationProjectionRequest,
    ProjectAnalyticsConfig,
    ProjectAnalyticsConfigEnvelope,
    ProjectAnalyticsFactorRow,
    ProjectPairedCompareRequest,
    ProjectPairedCompareResponse,
    RegisterStatsHandoffPayload,
    StatsHandoffReceiptResponse,
    StructuralCrossAnalysisResponse,
    StructuralSurfaceResponse,
    SuggestFactorTableRequest,
    SuggestFactorTableResponse,
} from './projectAnalyticsTypes';

export * from './projectAnalyticsTypes';

export const MAX_CROSS_ANALYSIS_JOBS = 250;
export const MAX_SURFACE_ANALYSIS_JOBS = 500;

export async function getAllProjectHub(
    projectId: string,
    signal?: AbortSignal,
): Promise<ProjectHubResponse> {
    let cursor: string | undefined = undefined;
    let firstPage: ProjectHubResponse | null = null;
    const allInSilico = new Map<string, ProjectHubResponse['sections']['in_silico'][number]>();
    const allAnalyticsRuns = new Map<string, NonNullable<ProjectHubResponse['sections']['analytics_runs']>[number]>();
    const seenCursors = new Set<string>();

    while (true) {
        const page = await getProjectHub(projectId, { limit: 500, cursor, signal });
        if (!firstPage) firstPage = page;
        for (const item of page.sections.in_silico ?? []) {
            if (!allInSilico.has(item.id)) allInSilico.set(item.id, item);
        }
        for (const item of page.sections.analytics_runs ?? []) {
            if (!allAnalyticsRuns.has(item.id)) allAnalyticsRuns.set(item.id, item);
        }
        if (!page.next_cursor) break;
        if (seenCursors.has(page.next_cursor)) throw Error('Project membership cursor repeated');
        seenCursors.add(page.next_cursor);
        cursor = page.next_cursor;
    }

    if (!firstPage) {
        return getProjectHub(projectId, { limit: 500, signal });
    }
    return {
        ...firstPage,
        next_cursor: null,
        sections: {
            ...firstPage.sections,
            in_silico: [...allInSilico.values()],
            analytics_runs: [...allAnalyticsRuns.values()],
        },
    };
}

export async function fetchProjectJobsByIds(jobIds: readonly string[], signal?: AbortSignal): Promise<Job[]> {
    const uniqueIds = [...new Set(jobIds.map((id) => id.trim()).filter(Boolean))];
    if (uniqueIds.length === 0) return [];
    const CHUNK = 100;
    const out: Job[] = [];
    const seen = new Set<string>();
    for (let i = 0; i < uniqueIds.length; i += CHUNK) {
        const chunk = uniqueIds.slice(i, i + CHUNK);
        const resp = await api.get<{ jobs?: Job[]; items?: Job[] } | Job[]>('/api/jobs', {
            params: {
                job_ids: chunk.join(','),
                summary: true,
                include_children: true,
                limit: Math.max(50, chunk.length),
            },
            signal,
        });
        const data = resp.data;
        const rows = Array.isArray(data) ? data : (data.jobs ?? data.items ?? []);
        for (const j of rows) {
            if (!seen.has(j.id)) {
                seen.add(j.id);
                out.push(j);
            }
        }
    }
    const indexed = new Map(out.map(j=>[j.id,j]));
    const missing = uniqueIds.filter(id=>!indexed.has(id));
    if(missing.length) throw Error(`Unable to load ${missing.length} selected jobs. Refresh the scope.`);
    return uniqueIds.map(id=>indexed.get(id)!);
}

export async function getAnalysisRunEnvelope(
    runId: string,
    signal?: AbortSignal,
): Promise<AnalysisRunEnvelope> {
    return (await api.get<AnalysisRunEnvelope>(
        `/api/analyses/${encodeURIComponent(runId)}`,
        { signal },
    )).data;
}

export async function runCohortGroupCompare(
    payload: CohortGroupCompareRequest,
    signal?: AbortSignal,
): Promise<CohortGroupCompareResponse> {
    return (await api.post<CohortGroupCompareResponse>(
        '/api/analytics/protein-stats/cohort-group-compare',
        payload,
        { signal },
    )).data;
}

export function downloadTsv(
    filename: string,
    headers: readonly string[],
    rows: ReadonlyArray<ReadonlyArray<string | number | null | undefined>>,
): void {
    const escapeCell = (val: string | number | null | undefined): string => {
        if (val == null) return '';
        return String(val).replace(/[\t\r\n]+/g, ' ');
    };
    const lines = [
        headers.map(escapeCell).join('\t'),
        ...rows.map((r) => r.map(escapeCell).join('\t')),
    ];
    const blob = new Blob([lines.join('\n') + '\n'], { type: 'text/tab-separated-values;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
}

export async function getProjectAnalyticsConfig(
    projectId: string,
    signal?: AbortSignal,
): Promise<ProjectAnalyticsConfigEnvelope> {
    return (await api.get<ProjectAnalyticsConfigEnvelope>(
        `/api/projects/${encodeURIComponent(projectId)}/analytics/config`,
        { signal },
    )).data;
}

export async function saveProjectAnalyticsConfig(
    projectId: string,
    config: ProjectAnalyticsConfig,
): Promise<ProjectAnalyticsConfigEnvelope> {
    return (await api.put<ProjectAnalyticsConfigEnvelope>(
        `/api/projects/${encodeURIComponent(projectId)}/analytics/config`,
        config,
    )).data;
}

export async function registerProjectStatsHandoff(
    projectId: string,
    payload: RegisterStatsHandoffPayload,
): Promise<StatsHandoffReceiptResponse> {
    return (await api.post<StatsHandoffReceiptResponse>(
        `/api/projects/${encodeURIComponent(projectId)}/analytics/stats-handoffs`,
        payload,
    )).data;
}

export async function suggestFactorTable(
    payload: SuggestFactorTableRequest,
    signal?: AbortSignal,
): Promise<SuggestFactorTableResponse> {
    return (await api.post<SuggestFactorTableResponse>(
        '/api/analytics/protein-stats/suggest-factor-table',
        payload,
        { signal },
    )).data;
}

export async function runFactorialMatrix(
    payload: FactorialMatrixRequest,
    signal?: AbortSignal,
): Promise<FactorialMatrixResponse> {
    return (await api.post<FactorialMatrixResponse>(
        '/api/analytics/protein-stats/factorial-matrix',
        payload,
        { signal },
    )).data;
}

export async function runProjectPairedCompare(
    payload: ProjectPairedCompareRequest,
    signal?: AbortSignal,
): Promise<ProjectPairedCompareResponse> {
    return (await api.post<ProjectPairedCompareResponse>(
        '/api/analytics/protein-stats/paired-compare',
        payload,
        { signal },
    )).data;
}

export async function combinedStructuralRows(parts:string[], surface:boolean, expected:string[]) {
    const rows = new Map<string,(string|number)[]>();
    for (const id of parts) {
        if(surface) {
            const result = await getStructuralSurface(id);
            if(result.status!=='completed') throw Error('Surface analysis incomplete');
            for(const s of result.jobs) rows.set(JSON.stringify([s.job_id,s.design_id]),[s.job_id,s.design_id,s.job_name,s.whole_domain?.exposed_net_charge??'',
                s.whole_domain?.total_net_charge??'',s.whole_domain?.mean_esp_kTe??'',s.whole_domain?.sasa??'',
                s.dipole_magnitude_debye??'',s.salt_bridge_count??'']);
        } else {
            const result = await getStructuralCrossAnalysis(id);
            if(result.status!=='completed') throw Error('3D analysis incomplete');
            for(const e of result.jobs) rows.set(e.job_id,[e.job_id,e.job_name,e.n_models,e.within_rmsd_summary?.median??'',
                e.mean_rmsf_angstrom??'',e.peak_rmsf_angstrom??'']);
        }
    }
    const covered=new Set([...rows.values()].map(row=>row[0]));
    if(covered.size!==new Set(expected).size || expected.some(id=>!covered.has(id))) throw Error('Incomplete structural results');
    return [...rows.values()];
}

export async function startStructuralBatch(kind:'cross'|'surface', settings:Record<string,unknown>) {
    return (await api.post<{parts:{run_id:string;job_ids:string[];status:string;reference_design_id?:string}[]}>(
        '/api/analytics/structural-batch', {kind,settings}, {timeout:180000},
    )).data.parts;
}

export async function startStructuralCrossAnalysis(
    payload: Record<string, unknown>,
): Promise<StructuralCrossAnalysisResponse> {
    return (await api.post<StructuralCrossAnalysisResponse>('/api/analytics/structural-cross-analysis', payload)).data;
}

export async function getStructuralCrossAnalysis(
    runId: string,
    signal?: AbortSignal,
): Promise<StructuralCrossAnalysisResponse> {
    return (await api.get<StructuralCrossAnalysisResponse>(
        `/api/analytics/structural-cross-analysis/${encodeURIComponent(runId)}`,
        { signal },
    )).data;
}

export function getStructuralCrossAlignedCifUrl(runId: string, jobId: string): string {
    return `/api/analytics/structural-cross-analysis/${encodeURIComponent(runId)}/aligned-cif?job_id=${encodeURIComponent(jobId)}`;
}

export async function startStructuralSurface(
    payload: Record<string, unknown>,
): Promise<StructuralSurfaceResponse> {
    return (await api.post<StructuralSurfaceResponse>('/api/analytics/structural-surface', payload)).data;
}

export async function getStructuralSurface(
    runId: string,
    signal?: AbortSignal,
): Promise<StructuralSurfaceResponse> {
    return (await api.get<StructuralSurfaceResponse>(
        `/api/analytics/structural-surface/${encodeURIComponent(runId)}`,
        { signal },
    )).data;
}

export async function listLinkableProjectMsas(
    projectId: string,
    signal?: AbortSignal,
): Promise<LinkableProjectMsa[]> {
    const resp = await api.get<{ items?: LinkableProjectMsa[] }>(
        `/api/family-msa/projects/${encodeURIComponent(projectId)}/linkable-msas`,
        { signal },
    );
    return resp.data.items ?? [];
}

export async function projectMsaConservation(
    projectId: string,
    payload: MsaConservationProjectionRequest,
    signal?: AbortSignal,
): Promise<MsaConservationProjection> {
    return (await api.post<MsaConservationProjection>(
        `/api/family-msa/projects/${encodeURIComponent(projectId)}/conservation-projection`,
        payload,
        { signal },
    )).data;
}

export function serializeFactorRowsToTsv(rows: readonly ProjectAnalyticsFactorRow[]): string {
    const header = ['job_id', 'row_factor', 'col_factor', 'expected_positive', 'subgroup', 'label'].join('\t');
    const lines = rows.map((r) => [
        r.job_id,
        r.row_factor,
        r.col_factor,
        r.expected_positive === null || r.expected_positive === undefined ? '' : r.expected_positive ? '1' : '0',
        r.subgroup ?? '',
        r.label ?? '',
    ].join('\t'));
    return [header, ...lines].join('\n');
}

export function parseFactorRowsFromTsv(text: string): ProjectAnalyticsFactorRow[] {
    const lines = text.split(/\r?\n/).map((line) => line.trim()).filter(Boolean);
    if (lines.length < 2) return [];
    const headers = lines[0]!.split('\t').map((h) => h.trim().toLowerCase());
    const idxJob = headers.indexOf('job_id');
    const idxRow = headers.indexOf('row_factor');
    const idxCol = headers.indexOf('col_factor');
    if (idxJob < 0 || idxRow < 0 || idxCol < 0) return [];
    const idxExp = headers.indexOf('expected_positive');
    const idxSub = headers.indexOf('subgroup');
    const idxLbl = headers.indexOf('label');
    const rows: ProjectAnalyticsFactorRow[] = [];
    for (const line of lines.slice(1)) {
        const parts = line.split('\t');
        const jobId = parts[idxJob]?.trim();
        const rowFactor = parts[idxRow]?.trim();
        const colFactor = parts[idxCol]?.trim();
        if (!jobId || !rowFactor || !colFactor) continue;
        const expRaw = idxExp >= 0 ? (parts[idxExp]?.trim().toLowerCase() ?? '') : '';
        const expected = expRaw === '1' || expRaw === 'true' || expRaw === 'yes'
            ? true
            : expRaw === '0' || expRaw === 'false' || expRaw === 'no'
                ? false
                : null;
        rows.push({
            job_id: jobId,
            row_factor: rowFactor,
            col_factor: colFactor,
            expected_positive: expected,
            subgroup: idxSub >= 0 ? (parts[idxSub]?.trim() || null) : null,
            label: idxLbl >= 0 ? (parts[idxLbl]?.trim() || null) : null,
        });
    }
    return rows;
}
