import { api } from '../../lib/api/http';
import type { Job } from '../../lib/api';
import type {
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

export async function fetchProjectJobsByIds(jobIds: readonly string[], signal?: AbortSignal): Promise<Job[]> {
    if (jobIds.length === 0) return [];
    const resp = await api.get<{ jobs?: Job[]; items?: Job[] } | Job[]>('/api/jobs', {
        params: {
            job_ids: jobIds.slice(0, 500).join(','),
            summary: true,
            include_children: true,
            limit: Math.min(500, Math.max(50, jobIds.length)),
        },
        signal,
    });
    const data = resp.data;
    if (Array.isArray(data)) return data;
    return data.jobs ?? data.items ?? [];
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
