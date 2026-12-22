import { api } from './http';
import { apiData } from './httpInternal';
import type { PrimerTmSettings } from './molbioPrimers';

export type SdmEditKind =
    | 'substitution'
    | 'codon_swap'
    | 'degenerate_codon'
    | 'insertion'
    | 'deletion';

export type SdmStrategy = 'q5' | 'quikchange';
export type SdmHostOrganism = 'ecoli' | 'human' | 'yeast';

export interface SdmEditSpec {
    kind: SdmEditKind;
    position_1based: number;
    end_1based?: number | null;
    feature_name?: string | null;
    codon_index_1based?: number | null;
    target_aa?: string | null;
    target_codon?: string | null;
    replacement_bases?: string | null;
    insert_bases?: string | null;
}

export interface SdmDesignRequest {
    sequence_id?: string | null;
    sequence: string;
    name: string;
    is_circular: boolean;
    features?: Array<Record<string, unknown>>;
    strategy: SdmStrategy;
    host_organism: SdmHostOrganism;
    edits: SdmEditSpec[];
    target_tm_c?: number;
    tm_settings?: PrimerTmSettings | null;
}

export interface SdmCodonAlternative {
    codon: string;
    aa: string;
    host_freq: number;
    mismatches: number;
    created_sites: string[];
    destroyed_sites: string[];
}

export interface SdmEditSummary {
    index: number;
    kind: SdmEditKind;
    label: string;
    position_1based: number;
    end_1based: number;
    wt_bases: string;
    mut_bases: string;
    mismatches: number;
    cds_feature_name: string | null;
    cds_impact: string | null;
    wt_aa: string | null;
    mut_aa: string | null;
    codon_alternatives: SdmCodonAlternative[];
}

export interface SdmPrimerPair {
    site_label: string;
    strategy: SdmStrategy;
    forward_name: string;
    forward_sequence: string;
    forward_anneal_sequence: string;
    forward_tm_nn: number;
    forward_length: number;
    forward_gc_pct: number;
    reverse_name: string;
    reverse_sequence: string;
    reverse_anneal_sequence: string;
    reverse_tm_nn: number;
    reverse_length: number;
    reverse_gc_pct: number;
    recommended_ta_c: number | null;
    quikchange_tm_c: number | null;
    forward_hairpin_dg: number | null;
    reverse_hairpin_dg: number | null;
    forward_homodimer_dg: number | null;
    reverse_homodimer_dg: number | null;
    heterodimer_dg: number | null;
    off_target_sites: { forward: number; reverse: number };
    warnings: string[];
}

export interface SdmRestrictionSiteDiffEntry {
    enzyme_id: string;
    motif: string;
    positions_1based: number[];
    is_type_iis: boolean;
}

export interface SdmRestrictionDiff {
    sites_created: SdmRestrictionSiteDiffEntry[];
    sites_destroyed: SdmRestrictionSiteDiffEntry[];
    type_iis_created: SdmRestrictionSiteDiffEntry[];
}

export interface SdmProtocolSummary {
    kit: string;
    annealing_temp_c: number | null;
    extension_time_s: number;
    steps: string[];
}

export interface SdmDesignResponse {
    strategy: SdmStrategy;
    host_organism: SdmHostOrganism;
    mutant_sequence: string;
    mutant_length: number;
    mutant_name: string;
    is_circular: boolean;
    remapped_features: Array<Record<string, unknown>>;
    edit_summaries: SdmEditSummary[];
    primers: SdmPrimerPair[];
    restriction_diff: SdmRestrictionDiff;
    protocol_summary: SdmProtocolSummary;
    idt_csv: string;
    advisories: string[];
}

export interface SdmSaveRequest extends SdmDesignRequest {
    mutant_name: string;
    description?: string | null;
    save_primers?: boolean;
    idempotency_key: string;
    parent_revision_id?: string | null;
}

export interface SdmSaveResponse {
    operation_id: string;
    sequence_id: string;
    revision_id: string;
    mutant_name: string;
    saved_primer_ids: string[];
    design: SdmDesignResponse;
    reopen_href: string;
}

export const designMolBioSdm = (req: SdmDesignRequest, signal?: AbortSignal) =>
    apiData(api.post<SdmDesignResponse>('/api/molbio/sdm/design', req, { signal }));

export const saveMolBioSdm = (req: SdmSaveRequest) =>
    apiData(api.post<SdmSaveResponse>('/api/molbio/sdm/save', req));
