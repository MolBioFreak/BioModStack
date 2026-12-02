import { api } from './http';
import { apiData } from './httpInternal';

export interface ProjectStructureQuery {
    project_id?: string; dataset_id?: string; revision_id?: string; receipt_id?: string; design_id?: string;
    collection?: 'resources' | 'datasets'; offset?: number; limit?: number;
}

export interface ProjectStructureEntry extends ProjectStructureQuery {
    kind: 'project' | 'dataset' | 'resource' | 'design' | 'document'; name: string;
    job_id?: string; path?: string;
    document?: { artifact_id?: string; target_state?: string; logical_path?: string; download_url?: string; sha256?: string; format?: string; primary?: boolean };
}

export const fetchProjectStructureSources = async (query: ProjectStructureQuery = {}) =>
    (await api.get<{ items: ProjectStructureEntry[]; total: number; offset: number; limit: number }>('/api/files/structure-sources', { params: query })).data;

export interface GlobalAggregateHead {
    id: string;
    kind: 'workspace' | 'experiment' | 'workflow' | 'dataset' | string;
    workspace_id: string;
    parent_id: string | null;
    current_revision_id: string | null;
    head_generation: number;
    lifecycle_state: string;
    name: string;
    description: string;
    created_at: string;
    updated_at: string;
}

export interface LocalDomainCounts {
    samples: number;
    references: number;
    evidence_assessments: number;
}

export interface DomainExperimentView {
    project_id: string;
    global_experiment_id: string;
    domain_experiment_id: string;
    global_domain_experiment_revision_id: string;
    local_state_revision_id: string | null;
    local_state_head_generation: number;
    local_counts: LocalDomainCounts;
    availability: {
        local_state: 'available';
        persisted_global_binding: 'acknowledged';
        global_adapter: 'unavailable';
    };
    created_at: string;
    updated_at: string;
    reopen_destination: {
        surface: 'molbio-ngs-domain-experiment';
        params: { domain_experiment_id: string };
    };
}

export interface ProjectDomainSummary {
    project_id: string;
    domain_experiment_count: number;
    local_totals: LocalDomainCounts;
    availability: {
        persisted_global_bindings: 'acknowledged_only';
        global_adapter: 'unavailable';
    };
    reopen_destination: {
        surface: 'molbio-ngs-project-summary';
        params: { project_id: string };
    };
}

export const fetchMolBioNgsProjectSummary = (workspaceId: string) =>
    apiData(api.get<ProjectDomainSummary>(
        `/api/molbio-ngs/projects/${encodeURIComponent(workspaceId)}/summary`,
    ));

export const fetchMolBioNgsProjectExperiments = (workspaceId: string) =>
    apiData(api.get<DomainExperimentView[]>(
        `/api/molbio-ngs/projects/${encodeURIComponent(workspaceId)}/experiments`,
    ));

export const fetchMolBioNgsDomainExperiment = (domainExperimentId: string) =>
    apiData(api.get<DomainExperimentView>(
        `/api/molbio-ngs/experiments/${encodeURIComponent(domainExperimentId)}`,
    ));

export type MolBioNgsSummaryCollection = 'state' | 'sample' | 'reference' | 'evidence' | 'samples' | 'references';

export interface MolBioNgsSummaryItem {
    id: string;
    created_at: string;
    revision_number?: number | null;
    reference_id?: string | null;
    sample_id?: string | null;
    canonical_fasta_sha256?: string | null;
    archived_at?: string | null;
    payload_sha256?: string | null;
    membership_graph_sha256?: string | null;
    wrapper_sha256?: string | null;
    current_revision_id?: string | null;
    head_generation?: number | null;
    name?: string | null;
}

export interface MolBioNgsSummaryPage {
    items: MolBioNgsSummaryItem[];
    next_cursor: string | null;
    total: number;
}

/** Navigation metadata only; use the existing exact-detail endpoint for science. */
export const fetchMolBioNgsSummaries = (
    domainExperimentId: string,
    collection: MolBioNgsSummaryCollection,
    params?: { limit?: number; cursor?: string; resource_id?: string },
    signal?: AbortSignal,
) => apiData(api.get<MolBioNgsSummaryPage>(
    `/api/molbio-ngs/experiments/${encodeURIComponent(domainExperimentId)}/summaries/${collection}`,
    { params, signal },
));

export type ProjectHubSection = 'overview' | 'plasmids' | 'sequence-data' | 'experiments' | 'results' | 'activity';

export type ProjectHubExperimentKind = 'pcr' | 'restriction_digest' | 'alignment' | 'sequence_change' | 'ligation' | 'gibson' | 'golden_gate';

export type ProjectHubMapTone = 'accent' | 'success' | 'info' | 'warning' | 'secondary';

export interface ProjectHubMapSegment {
    start: number;
    end: number;
    tone: ProjectHubMapTone;
    label: string;
    feature_type: string;
    strand: 'forward' | 'reverse' | 'unknown';
}

export interface ProjectHubDNASequenceSummary {
    editable_projection_available?: boolean;
    sequence_id: string;
    revision_id: string;
    receipt_id: string;
    receipt_sha256: string;
    content_digest: string;
    current_content_sha256?: string | null;
    source_store_id: string;
    schema_name: string;
    revision_number: number;
    name: string;
    description: string;
    availability: string;
    unavailable_reason: string | null;
    length_bp: number;
    gc_percent: number | null;
    feature_count: number;
    feature_labels: string[];
    cmv_promoter: boolean | null;
    neor_kanr: boolean | null;
    replication_origin_count: number | null;
    saved_experiment_count: number;
    saved_experiment_count_complete?: boolean;
    molecule_type?: string;
    topology?: string;
    organism_host_context: string | null;
    project_tags: string[];
    project_notes: string;
    reopen_href: string;
    attached_revision_href?: string;
    map_segments: ProjectHubMapSegment[];
}

export interface ProjectHubSequenceDataItem {
    id: string;
    plasmid_sequence_id: string;
    plasmid_name: string;
    kind: 'run' | 'read_set' | 'alignment' | 'clone_assessment' | 'viewer_evidence';
    title: string;
    summary: string;
    status: string;
    created_at: string;
    reopen_href: string;
}

export interface ProjectHubExperimentSummary {
    id: string;
    persistence: 'saved' | 'unsaved';
    kind: ProjectHubExperimentKind;
    plasmid_sequence_id: string;
    plasmid_sequence_ids: string[];
    plasmid_name: string;
    title: string;
    status: string;
    created_at: string;
    reopen_href: string | null;
    input_sequence_ids?: string[];
    output_sequence_ids?: string[];
}

export interface ProjectHubResultSummary {
    id: string;
    plasmid_sequence_id?: string;
    plasmid_name: string;
    type: string;
    status: string;
    owner: string;
    created_at: string;
    summary: string | null;
    reopen_href: string;
}

export interface ProjectHubActivitySummary {
    id: string;
    summary: string;
    occurred_at: string;
    technical_event_type: string;
    receipt_id: string;
    envelope_sha256: string;
}

export type ProjectHubPlasmidSummary = ProjectHubDNASequenceSummary;

export interface ProjectHubPageInfo {
    next_cursor: string | null;
    has_more: boolean;
    total_count: number;
}

export interface ProjectHubPaging {
    members_cursor?: string;
    operations_cursor?: string;
    evidence_cursor?: string;
    activity_cursor?: string;
}

export interface ProjectHubReadModel {
    schema: 'bms.project-hub.v1';
    project: {
        id: string;
        name: string;
        objective: string;
        lifecycle_state: string;
        created_at: string;
        plasmid_count: number;
        settings_href: string;
        add_plasmid_href: string;
    };
    identity: {
        workspace_id: string;
        global_experiment_id: string;
        domain_experiment_id: string;
        selected_state_revision_id: string;
        current_state_revision_id: string;
        state_head_generation: number;
        global_domain_revision_id: string;
        membership_graph_sha256: string;
        binding_status: string;
        adapter_status: string;
    };
    /** Compatibility field name. Items are DNA sequences; plasmid is one possible sequence role. */
    plasmids: ProjectHubDNASequenceSummary[];
    sequence_data: {
        items: ProjectHubSequenceDataItem[];
        import_href: string;
        launcher_href: string;
    };
    experiments: ProjectHubExperimentSummary[];
    results: ProjectHubResultSummary[];
    activity: ProjectHubActivitySummary[];
    pages?: {
        members: ProjectHubPageInfo;
        operations: ProjectHubPageInfo;
        evidence: ProjectHubPageInfo;
        activity: ProjectHubPageInfo;
    };
}

export interface ProjectHubPlasmidInfoDraft {
    name: string;
    molecule_type: string;
    topology: string;
    description: string;
    organism_host_context: string | null;
    project_tags: string[];
    project_notes: string;
}

export interface UpdateProjectHubPlasmidInfoRequest {
    expected_molecular_revision_id: string;
    expected_state_revision_id: string;
    expected_state_head_generation: number;
    idempotency_key: string;
    molecular_fields: Pick<ProjectHubPlasmidInfoDraft, 'name' | 'molecule_type' | 'topology' | 'description' | 'organism_host_context'>;
    project_metadata: Pick<ProjectHubPlasmidInfoDraft, 'project_tags' | 'project_notes'>;
}

const projectHubRoot = (projectId: string, experimentId: string, domainId: string) =>
    `/api/projects/${encodeURIComponent(projectId)}/experiments/${encodeURIComponent(experimentId)}/domains/${encodeURIComponent(domainId)}/project-hub`;

export const fetchProjectHub = (
    projectId: string,
    experimentId: string,
    domainId: string,
    stateRevisionId: string,
    signal?: AbortSignal,
    paging?: ProjectHubPaging,
) => apiData(api.get<ProjectHubReadModel>(projectHubRoot(projectId, experimentId, domainId), {
    params: { state_revision_id: stateRevisionId, ...paging },
    signal,
}));

export const updateProjectHubPlasmidInfo = (
    projectId: string,
    experimentId: string,
    domainId: string,
    sequenceId: string,
    request: UpdateProjectHubPlasmidInfoRequest,
) => apiData(api.post<ProjectHubReadModel>(
    `${projectHubRoot(projectId, experimentId, domainId)}/plasmids/${encodeURIComponent(sequenceId)}/info`,
    request,
));
