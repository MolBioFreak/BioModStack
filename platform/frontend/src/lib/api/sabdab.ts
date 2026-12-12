import { api } from './http';

export interface SAbDabSearchResult {
    pdb_code: string;
    h_chain: string;
    model: number;
    resolution: number | null;
    method: string | null;
    species: string | null;  // heavy_species
    germline: string | null;  // heavy_subclass
    cdr_h3_length: number | null;
    cdr_h3_sequence: string | null;
    antigen_type: string | null;
    antigen_name: string | null;
    affinity: number | null;
    date: string | null;
    engineered: boolean;
    has_antigen: boolean;
}

export interface SAbDabSearchResponse {
    results: SAbDabSearchResult[];
    total: number;
    limit: number;
    offset: number;
}

export interface FrameworkDownloadResponse {
    pdb_code: string;
    scheme: string;
    cached: boolean;
    file_path: string | null;
    pdb_content: string | null;
    // Chain metadata from SAbDab DB for post-download selection
    h_chain?: string | null;      // Antibody heavy chain ID
    l_chain?: string | null;      // Antibody light chain ID (None for VHH)
    antigen_chain?: string | null;  // Antigen chain ID(s) if bound
    antigen_name?: string | null;   // Antigen name for display
}

export interface CachedFramework {
    pdb_code: string;
    scheme: string;
    file_path: string;
    size_bytes: number;
    cached_at: string;
    last_used_at?: string | null;
}

export interface CachedRcsbEntry {
    pdb_id: string;
    path: string;
    url: string;
    format?: 'mmcif' | 'pdb';
    filename?: string;
    size_bytes: number;
    cached_at: string;
    last_used_at?: string | null;
}

export interface RcsbCacheResponse {
    cached: CachedRcsbEntry[];
    count: number;
    cache_dir: string;
}

export interface FrameworkLibraryResponse {
    frameworks: CachedFramework[];
    total: number;
    cache_dir: string;
}

export interface SAbDabAttribution {
    source: string;
    citation: string;
    license: string;
    license_url: string;
    website: string;
    local_mirror?: string;
}

export interface SAbDabDatabaseStats {
    total_entries: number;
    entries_with_cdr_h3: number;
    last_sync: string | null;
    species_distribution: Record<string, number>;
    db_path: string;
    db_size_mb: number;
}

export interface SAbDabFilterOptions {
    species: string[];
    methods: string[];
    antigen_types: string[];
    germlines: string[];
    cdr_h3_length_range: [number, number];
}

export interface SAbDabSearchParams {
    species?: string;
    resolution_min?: number;
    resolution_max?: number;
    cdr_h3_min?: number;
    cdr_h3_max?: number;
    antigen_type?: string;
    has_antigen?: boolean;
    methods?: string;  // comma-separated
    germlines?: string;  // comma-separated
    has_affinity?: boolean;
    include_scfv?: boolean;
    sort_by?: 'resolution' | 'cdr_h3_length' | 'pdb_code' | 'date';
    sort_desc?: boolean;
    limit?: number;
    offset?: number;
}

export const searchSabdabFrameworks = (params: SAbDabSearchParams) =>
    api.get<SAbDabSearchResponse>('/api/frameworks/sabdab/search', { params });

export const getSabdabDatabaseStats = () =>
    api.get<SAbDabDatabaseStats>('/api/frameworks/sabdab/stats');

export const getSabdabFilterOptions = () =>
    api.get<SAbDabFilterOptions>('/api/frameworks/sabdab/filters');

export const downloadSabdabFramework = (pdbCode: string, params?: {
    scheme?: string;
    include_content?: boolean;
    convert_hlt?: boolean;
}) => api.get<FrameworkDownloadResponse>(`/api/frameworks/sabdab/${pdbCode}/download`, { params });

export const getFrameworkSummary = (pdbCode: string) =>
    api.get<Record<string, string>>(`/api/frameworks/sabdab/${pdbCode}/summary`);

export const listCachedFrameworks = () =>
    api.get<FrameworkLibraryResponse>('/api/frameworks/library');

export const touchCachedFramework = (pdbCode: string, scheme: string) =>
    api.post<CachedFramework>(`/api/frameworks/library/${pdbCode}/touch`, null, { params: { scheme } });

export const removeCachedFramework = (pdbCode: string, scheme?: string) =>
    api.delete(`/api/frameworks/library/${pdbCode}`, { params: { scheme } });

export const listCachedRcsbPdbs = () =>
    api.get<RcsbCacheResponse>('/api/rcsb');

export const getSabdabAttribution = () =>
    api.get<SAbDabAttribution>('/api/frameworks/attribution');

export interface CDRAnnotationResponse {
    pdb_code: string;
    antibody_type: string;
    cdr_h1?: string | null;
    cdr_h2?: string | null;
    cdr_h3?: string | null;
    cdr_l1?: string | null;
    cdr_l2?: string | null;
    cdr_l3?: string | null;
    cdr_h1_range?: [number, number] | null;
    cdr_h2_range?: [number, number] | null;
    cdr_h3_range?: [number, number] | null;
    cdr_l1_range?: [number, number] | null;
    cdr_l2_range?: [number, number] | null;
    cdr_l3_range?: [number, number] | null;
    // Sequential 0-indexed string ranges mapped to PDB arrays
    cdr_h1_seq_range?: [number, number] | null;
    cdr_h2_seq_range?: [number, number] | null;
    cdr_h3_seq_range?: [number, number] | null;
    cdr_l1_seq_range?: [number, number] | null;
    cdr_l2_seq_range?: [number, number] | null;
    cdr_l3_seq_range?: [number, number] | null;
}

export const annotateFrameworkCdrs = (pdbCode: string, scheme: string = 'imgt') =>
    api.post<CDRAnnotationResponse>(`/api/frameworks/sabdab/${pdbCode}/annotate-cdrs`, null, { params: { scheme } });
