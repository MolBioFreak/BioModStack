import { isAxiosError } from 'axios';
import { api } from './api';

export type JsonPrimitive = string | number | boolean | null;
export type JsonValue = JsonPrimitive | JsonValue[] | { [key: string]: JsonValue };
export type JsonObject = Record<string, JsonValue>;

export interface NgsMolBioBindingStatus {
    schema: 'bms.ngs-molbio.binding-status.v1';
    project_id: string;
    project_revision_id: string;
    global_experiment_id: string;
    global_experiment_revision_id: string;
    domain_id: string;
    domain_revision_id: string;
    binding_revision_id: string;
    global_receipt_id: string | null;
    global_receipt_sha256: string | null;
    connector_command_id: string;
    command_state: string;
    acknowledgement_id: string | null;
    acknowledgement_sha256: string | null;
    local_state_id: string | null;
    provisioning_state: 'ready' | 'provisioning' | 'degraded';
    head_generation: number;
    created_at: string;
    updated_at: string;
}

export interface DomainRunGroup {
    schema: 'bms.run-group.v1';
    run_group_id: string;
    request_sha256: string;
    state: string;
    generation: number;
    runs: JsonObject[];
    cancellation_receipt?: JsonObject;
    created_at: string;
    updated_at: string;
}

export interface DomainDatasetHead {
    schema: 'bms.dataset-head.v1';
    project_id?: string;
    global_experiment_id?: string;
    domain_id?: string;
    dataset_id: string;
    name: string;
    dataset_kind: string;
    current_revision_id: string | null;
    head_generation: number;
    lifecycle_state: string;
    normalized_request_sha256?: string | null;
    created_at: string;
    updated_at?: string;
}

export interface DomainDatasetRevisionSummary {
    revision_id: string;
    revision_number: number;
    parent_revision_id: string | null;
    revision_sha256: string;
    created_at: string;
}

export type LineageRole = 'references' | 'uses_input' | 'produced' | 'validated_by';
export type ProjectStatus = 'draft' | 'active' | 'on_hold' | 'completed' | 'archived';

export interface ProjectSummaryCounts {
    in_silico: number;
    molecular_sequences: number;
    molecular_operations: number;
    ngs_ont_and_alignments: number;
}

export interface ProjectHubCapabilities {
    has_in_silico: boolean;
    has_molbio: boolean;
    has_ngs_ont: boolean;
    has_stats: boolean;
}

export interface ProjectHubDetachTarget {
    method: string;
    kind?: string | null;
    target_id: string;
    domain_experiment_id: string;
    expected_state_revision_id: string;
    experiment_id?: string | null;
    sequence_id?: string | null;
    receipt_id?: string | null;
}

export interface ProjectHubItem {
    id: string;
    title: string;
    caption?: string | null;
    subtitle: string;
    kind: string;
    badges: string[];
    status: string;
    experiment_id: string | null;
    updated_at: string | null;
    open_href: string | null;
    detach: ProjectHubDetachTarget | null;
    unavailable?: boolean;
    unavailable_reason?: string | null;
    model_id?: string | null;
    mode?: string | null;
    batch_id?: string | null;
    batch_name?: string | null;
    design_count?: number;
    max_ipsae?: number | null;
    max_iptm?: number | null;
    max_plddt?: number | null;
    receipt_id?: string;
    tool_id?: string;
    verified?: boolean;
    verification_authority?: string;
    source_job_ids?: string[];
    analytics_href?: string;
}

export interface ProjectHubExperimentSummary {
    id: string;
    name: string;
    status: string;
    item_count: number;
}

export interface ProjectHubLinkedLocalProject {
    id: string;
    name: string;
    description: string;
    lifecycle_state: string;
    updated_at: string | null;
    counts?: ProjectSummaryCounts;
}

export interface ProjectHubWorkflowSetupItem {
    id: string;
    label: string;
    state: string;
    validation_state?: string | null;
    capability_id?: string | null;
    workflow_label?: string | null;
    experiment_id?: string | null;
    experiment_name?: string | null;
    batch_id?: string | null;
    batch_name?: string | null;
    model_id?: string | null;
    mode?: string | null;
    settings_summary?: Array<{ key: string; label: string; value: string; span?: number }>;
    job_id?: string | null;
    job_status?: string | null;
    job_open_href?: string | null;
    created_at?: string | null;
    updated_at?: string | null;
    submitted_at?: string | null;
}

export interface ProjectHubResponse {
    next_cursor?: string | null;
    capabilities: ProjectHubCapabilities;
    project: {
        id: string;
        name: string;
        description: string;
        lifecycle_state: string;
        project_scope: 'global' | 'ngs_molbio_local';
        created_at: string | null;
        updated_at: string | null;
        workflow_setups?: ProjectHubWorkflowSetupItem[];
        experiments: ProjectHubExperimentSummary[];
        linked_local_projects: ProjectHubLinkedLocalProject[];
    };
    counts: {
        in_silico: number;
        analytics_runs?: number;
        molecular_sequences: number;
        molecular_operations: number;
        ngs_ont: number;
        alignments: number;
    };
    sections: {
        in_silico: ProjectHubItem[];
        analytics_runs?: ProjectHubItem[];
        molecular_sequences: ProjectHubItem[];
        molecular_operations: ProjectHubItem[];
        ngs_ont_and_alignments: ProjectHubItem[];
    };
}

export interface ProjectSequenceShelfItem {
    id: string;
    sequence_id?: string;
    revision_id?: string | null;
    name: string;
    description?: string | null;
    sequence_type?: string;
    length?: number;
    gc_content?: number | null;
    is_circular?: boolean;
    circular?: boolean;
    topology?: 'circular' | 'linear';
    feature_count?: number;
    tags?: string[];
    created_at?: string | null;
    updated_at?: string | null;
    domain_experiment_id?: string | null;
    state_revision_id?: string | null;
    reopen_href?: string | null;
    is_head_editable?: boolean;
}

export interface ProjectSequencesResponse {
    project_id: string;
    items: ProjectSequenceShelfItem[];
}

export interface ProjectListItem {
    id: string;
    kind: 'project';
    storage_kind: 'workspace';
    project_id: string;
    workspace_id: string;
    parent_id: string | null;
    current_revision_id: string | null;
    head_generation: number;
    lifecycle_state: string;
    status: string;
    project_scope?: 'global' | 'ngs_molbio_local' | null;
    name: string;
    description: string;
    payload: JsonObject | null;
    counts?: ProjectSummaryCounts;
    active_experiment_count?: number;
    unresolved_failure_count?: number;
    created_at: string;
    updated_at: string;
}

export interface ProjectListPage {
    items: ProjectListItem[];
    next_cursor: string | null;
    capabilities?: ProjectHubCapabilities;
}

export interface ProjectSearchOptions {
    query?: string;
    status?: string;
    archive?: 'active' | 'archived' | 'all';
    cursor?: string;
    limit?: number;
    projectScope?: 'global' | 'ngs_molbio_local' | 'all';
    signal?: AbortSignal;
}

export interface DomainAdapterDescriptor {
    adapter_id: string;
    adapter_version: string | number;
    domain_kind: string;
    entity_kind: string;
    display_name?: string;
}

export interface DomainAdapterRegistry {
    schema: 'bms.global.adapter-registry.v1';
    adapters: DomainAdapterDescriptor[];
}

export interface AdapterEntityProjection {
    adapter_id: string;
    entity_kind: string;
    entity_id: string;
    label: string;
    canonical_state: string;
    attachable: boolean;
    reason: string | null;
    reopen_uri: string;
    metadata: JsonObject;
}

export interface AdapterSearchResult {
    schema: 'bms.global.adapter-search.v1';
    adapter_id: string;
    adapter_version: string | number;
    items: AdapterEntityProjection[];
    next_cursor: string | null;
}

export interface AttachExistingRequest {
    adapter_id: string;
    entity_id: string;
    operation: 'attach_reference' | 'bind_input' | 'link_output' | 'attach_evidence';
    role: LineageRole;
    note?: string | null;
    expected_head_generation: number;
}

export interface AttachmentReceipt {
    schema: 'bms.global.attachment-receipt.v1';
    attachment_receipt_id: string;
    project_id: string;
    global_experiment_id: string;
    domain_experiment_id: string;
    adapter_id: string;
    adapter_version: string | number;
    source_receipt_id: string;
    source_receipt: JsonObject;
    lineage_edge_id: string;
    operation: AttachExistingRequest['operation'];
    role: LineageRole;
    note: string | null;
    project_head_generation: number;
    normalized_request_sha256: string;
    attached_at: string;
}

export interface LaunchContext {
    schema: 'bms.launch-context.v1' | 'bms.launch-context.v2';
    launch_context_id: string;
    project_id: string;
    global_experiment_id: string;
    domain_experiment_id: string;
    workflow_id: string | null;
    workflow_revision_id: string | null;
    preparation_id?: string | null;
    run_attempt_id?: string | null;
    normalized_request_sha256?: string | null;
    validation_receipt_id?: string | null;
    validation_receipt_sha256?: string | null;
    pinned_gpu: number | null;
    return_uri: string;
    source_receipt_id: string;
    state: 'issued' | 'reserved' | 'claimed' | 'consumed';
    canonical_job_id?: string | null;
    recovery_job_id?: string | null;
    binding_receipt?: JsonObject | null;
    pinned_scheduler?: JsonObject | null;
    issued_at: string;
    expires_at: string;
}

export interface ProjectCreateRequest {
    schema: 'bms.project.v1' | 'bms.project.v2';
    project_scope?: 'global' | 'ngs_molbio_local';
    name: string;
    description?: string;
    research_objective?: string;
    owner?: string | null;
    contributors?: string[];
    tags?: string[];
    status?: ProjectStatus;
    start_date?: string | null;
    target_end_date?: string | null;
    created_by?: string | null;
    change_summary?: string;
}

export interface GlobalExperimentCreateRequest {
    schema: 'bms.global-experiment.v1' | 'bms.global-experiment.v2';
    name: string;
    objective?: string;
    scientific_question?: string;
    hypothesis?: string | null;
    description?: string;
    status?: 'draft' | 'planned' | 'active' | 'analysis' | 'review' | 'completed' | 'blocked' | 'archived';
    priority?: 'low' | 'normal' | 'high' | 'critical';
    tags?: string[];
    shared_source_receipt_ids?: string[];
    shared_dataset_ids?: string[];
    comparison_plan?: string | null;
    success_criteria?: string[];
    review_summary?: string | null;
    conclusion?: string | null;
    change_summary?: string;
}

export interface DomainExperimentCreateRequest {
    schema: 'bms.domain-experiment.v2' | 'bms.domain-experiment.v4';
    domain_kind: 'protein_in_silico' | 'ngs_molbio';
    domain_contract_version: '2' | '3';
    name: string;
    objective: string;
    status: 'draft' | 'planned' | 'active' | 'analysis' | 'review' | 'completed' | 'blocked' | 'archived';
    tags: string[];
    source_receipt_ids: string[];
    dataset_revision_ids: string[];
    change_summary: string;
    domain_payload: JsonObject;
}

export interface HierarchyMutationResult {
    id: string;
    kind: string;
    storage_kind: string;
    project_id: string;
    workspace_id: string;
    parent_id: string | null;
    current_revision_id: string | null;
    head_generation: number;
    lifecycle_state: string;
    status: string;
    name: string;
    description: string;
    payload: JsonObject | null;
    created_at: string;
    updated_at: string;
    experiment_id?: string;
    global_experiment_id?: string;
    domain_experiment_id?: string;
    domain_kind?: string;
    project_scope?: 'global' | 'ngs_molbio_local' | null;
}

export type HierarchyPatch = Record<string, JsonValue> & { expected_head_generation: number };

export interface ResearchRecordSubject {
    projectId: string;
    globalExperimentId?: string;
    domainExperimentId?: string;
}

export interface ResearchRecordRequest {
    record_kind: 'note' | 'observation' | 'decision' | 'conclusion';
    body: string;
    author?: string | null;
    source_receipt_ids?: string[];
    supersedes_record_id?: string | null;
}

export interface ProjectResearchRecord {
    id: string;
    subject_resource_id: string;
    subject_name: string;
    subject_kind: string;
    record_kind: string;
    body: string;
    author: string;
    created_at: string;
}

export interface ProteinProjectSetupCapability {
    capability_id: string;
    label: string;
    state: 'ready';
    adapter_id: string;
    native_owner_id: string;
    setup_destination: string;
    source_requirements: string[];
    follow_up_compatible_capability_ids: string[];
}

export interface ProteinProjectCapabilityInventory {
    schema: 'bms.protein-project-workflow-picker.v1';
    capabilities: ProteinProjectSetupCapability[];
}

export interface FamilyAlignmentSetupCapability {
    capability_id: string;
    label: string;
    domain_kind: 'protein_in_silico' | 'ngs_molbio';
}

export interface ProjectWorkflowSetupCreate {
    schema: 'bms.project-workflow-setup.create.v1';
    relationship_kind: 'primary' | 'follow_up';
    global_experiment_id: string | null;
    experiment?: { name: string; objective: string };
    domain_kind: 'protein_in_silico' | 'ngs_molbio';
    capability_id: string;
}

export interface ProjectWorkflowSetupNavigation {
    schema: 'bms.project-workflow-setup.create-response.v1';
    setup_context_id: string;
    project_id: string;
    global_experiment_id: string;
    domain_experiment_id: string;
    relationship_kind: 'primary' | 'follow_up';
    capability_id: string;
    state: 'open' | 'submitted' | 'deleted';
    validation_state: 'incomplete' | 'ready' | 'invalid';
    setup_destination: string;
    return_uri: string;
    generation: number;
}

export interface ProjectWorkflowSetup extends Omit<ProjectWorkflowSetupNavigation, 'schema'> {
    schema: 'bms.project-workflow-setup.detail.v1';
    project_label: string;
    experiment_label: string;
    workflow_label: string;
    draft: JsonObject;
    field_errors: Record<string, string>;
    diagnostics: JsonObject;
    preparation_id?: string;
    launch_context_id?: string;
}

export interface ProjectResultContext {
    project_id: string;
    global_experiment_id: string;
    domain_experiment_id: string;
    global_experiment_revision_id: string;
    domain_revision_id: string;
    return_uri: string;
}

export interface PreparationLaunchRequest {
    preparation_id: string;
    launch_context_id: string | null;
}

const segment = (value: string) => encodeURIComponent(value);
type UnknownRecord = Record<string, unknown>;

function exactRecord(value: unknown, label: string, required: readonly string[], optional: readonly string[] = []): UnknownRecord {
    if (typeof value !== 'object' || value === null || Array.isArray(value)) throw new Error(`${label} must be an object.`);
    const record = value as UnknownRecord;
    const allowed = new Set([...required, ...optional]);
    for (const key of required) if (!(key in record)) throw new Error(`${label}.${key} is required.`);
    for (const key of Object.keys(record)) if (!allowed.has(key)) throw new Error(`${label}.${key} is not permitted.`);
    return record;
}

function requireString(value: unknown, label: string): string {
    if (typeof value !== 'string') throw new Error(`${label} must be a string.`);
    return value;
}

function requireLiteral<T extends string>(value: unknown, label: string, values: readonly T[]): T {
    if (typeof value !== 'string' || !values.includes(value as T)) throw new Error(`${label} has an unsupported value.`);
    return value as T;
}

function requireArray<T>(value: unknown, label: string, parse: (item: unknown, itemLabel: string) => T): T[] {
    if (!Array.isArray(value)) throw new Error(`${label} must be an array.`);
    return value.map((item, index) => parse(item, `${label}[${index}]`));
}

const requireStringArray = (value: unknown, label: string) => requireArray(value, label, requireString);

function assertSafeLocalRoute(value: unknown, label: string): string {
    const route = requireString(value, label);
    if (!route.startsWith('/') || route.startsWith('//')) throw new Error(`${label} must be a safe local route.`);
    return route;
}

function parseProteinProjectCapability(value: unknown, label: string): ProteinProjectSetupCapability {
    const record = exactRecord(value, label, [
        'capability_id', 'label', 'state', 'adapter_id', 'native_owner_id', 'setup_destination',
        'source_requirements', 'follow_up_compatible_capability_ids',
    ]);
    const destination = requireString(record.setup_destination, `${label}.setup_destination`);
    const nativeOwnerId = requireString(record.native_owner_id, `${label}.native_owner_id`);
    if (!destination.startsWith('/') || destination.startsWith('//')) {
        throw new Error(`${label} is ready without a safe native setup destination and adapter.`);
    }
    const destinationUrl = new URL(destination, 'https://project-setup.invalid');
    const alignmentModels = ['family_msa_protein', 'family_msa_nucleic'];
    const alignmentOwner = alignmentModels.find((model) => nativeOwnerId === `${model}:family_msa`);
    const alignmentDestination = alignmentOwner !== undefined
        && destination === `/alignments?model=${alignmentOwner}&mode=family_msa`;
    const submitDestination = destinationUrl.pathname === '/submit' && (
        (destinationUrl.searchParams.getAll('template').length === 1
            && destinationUrl.searchParams.get('template') === nativeOwnerId)
        || (destinationUrl.searchParams.size === 2
            && destinationUrl.searchParams.getAll('model').length === 1
            && destinationUrl.searchParams.getAll('mode').length === 1
            && `${destinationUrl.searchParams.get('model')}:${destinationUrl.searchParams.get('mode')}` === nativeOwnerId)
    );
    if (destinationUrl.hash || (!alignmentDestination && !submitDestination)) {
        throw new Error(`${label} native owner does not match its setup destination.`);
    }
    return {
        capability_id: requireString(record.capability_id, `${label}.capability_id`),
        label: requireString(record.label, `${label}.label`),
        state: requireLiteral(record.state, `${label}.state`, ['ready'] as const),
        adapter_id: requireString(record.adapter_id, `${label}.adapter_id`),
        native_owner_id: nativeOwnerId,
        setup_destination: destination,
        source_requirements: requireStringArray(record.source_requirements, `${label}.source_requirements`),
        follow_up_compatible_capability_ids: requireStringArray(record.follow_up_compatible_capability_ids, `${label}.follow_up_compatible_capability_ids`),
    };
}

export function parseProteinProjectCapabilityInventory(value: unknown): ProteinProjectCapabilityInventory {
    const record = exactRecord(value, 'protein capability inventory', ['schema', 'capabilities']);
    if (record.schema !== 'bms.protein-project-workflow-picker.v1') throw new Error('Protein capability inventory schema is unsupported.');
    return {
        schema: record.schema,
        capabilities: requireArray(record.capabilities, 'protein capability inventory.capabilities', parseProteinProjectCapability),
    };
}

export function parseFamilyAlignmentCapabilities(value: unknown): FamilyAlignmentSetupCapability[] {
    const record = exactRecord(value, 'family alignment inventory', ['schema', 'capabilities']);
    if (record.schema !== 'bms.family-msa-project-workflow-picker.v1') throw new Error('Family alignment inventory schema is unsupported.');
    return requireArray(record.capabilities, 'family alignment inventory.capabilities', (item, label) => {
        const row = exactRecord(item, label, ['capability_id', 'label', 'domain_kind', 'project_setup_state', 'project_setup_adapter_id', 'project_native_owner_id', 'safe_setup_destination', 'launch_mode', 'product_taxonomy', 'scientific_capabilities', 'result_adapter_ids']);
        const id = requireLiteral(row.capability_id, `${label}.capability_id`, ['family_msa_protein', 'family_msa_nucleic'] as const);
        const domain = requireLiteral(row.domain_kind, `${label}.domain_kind`, ['protein_in_silico', 'ngs_molbio'] as const);
        if (domain !== (id === 'family_msa_protein' ? 'protein_in_silico' : 'ngs_molbio') || row.project_setup_state !== 'ready' || row.project_native_owner_id !== `${id}:family_msa` || row.safe_setup_destination !== `/alignments?model=${id}&mode=family_msa` || row.launch_mode !== 'typed_launcher_handoff') throw new Error(`${label} has an invalid alignment setup contract.`);
        requireString(row.project_setup_adapter_id, `${label}.project_setup_adapter_id`);
        const taxonomy = exactRecord(row.product_taxonomy, `${label}.product_taxonomy`, ['family']);
        if (taxonomy.family !== 'family_alignment') throw new Error(`${label} has an invalid taxonomy.`);
        return { capability_id: id, label: requireString(row.label, `${label}.label`), domain_kind: domain };
    });
}

function validateWorkflowSetupRoutes<T extends Pick<ProjectWorkflowSetupNavigation, 'setup_destination' | 'return_uri'>>(setup: T): T {
    assertSafeLocalRoute(setup.setup_destination, 'project workflow setup.setup_destination');
    assertSafeLocalRoute(setup.return_uri, 'project workflow setup.return_uri');
    return setup;
}

export async function listProjects(signal?: AbortSignal): Promise<ProjectListPage> {
    return (await api.get<ProjectListPage>('/api/projects', { params: { limit: 100 }, signal })).data;
}

export async function searchProjects(options: ProjectSearchOptions = {}): Promise<ProjectListPage> {
    return (await api.get<ProjectListPage>('/api/projects/search', {
        params: {
            q: options.query?.trim() || undefined,
            status: options.status && options.status !== 'all' ? options.status : undefined,
            archive: options.archive ?? 'active',
            cursor: options.cursor,
            limit: options.limit ?? 50,
            project_scope: options.projectScope ?? 'all',
        },
        signal: options.signal,
    })).data;
}

export async function getProject(projectId: string, signal?: AbortSignal): Promise<HierarchyMutationResult> {
    return (await api.get<HierarchyMutationResult>(`/api/projects/${segment(projectId)}`, { signal })).data;
}

export async function getProjectHub(
    projectId: string,
    options: { experimentId?: string; limit?: number; cursor?: string; signal?: AbortSignal } = {},
): Promise<ProjectHubResponse> {
    return (await api.get<ProjectHubResponse>(`/api/projects/${segment(projectId)}/hub`, {
        params: { experiment_id: options.experimentId || undefined, cursor: options.cursor, limit: options.limit ?? 200 },
        signal: options.signal,
    })).data;
}

export async function listProjectResearchRecords(
    projectId: string,
    cursor?: string,
    signal?: AbortSignal,
    options?: { bodySchema?: string; excludeSchemas?: string[] },
) {
    return (await api.get<{ items: ProjectResearchRecord[]; next_cursor: string | null }>(`/api/projects/${segment(projectId)}/records`, {
        params: {
            include_descendants: true,
            limit: 50,
            cursor,
            body_schema: options?.bodySchema,
            exclude_schemas: options?.excludeSchemas,
        },
        signal,
    })).data;
}

export async function getProjectSequences(
    projectId: string,
    options: { domainExperimentId?: string; stateRevisionId?: string; signal?: AbortSignal } = {},
): Promise<ProjectSequencesResponse> {
    return (await api.get<ProjectSequencesResponse>(`/api/projects/${segment(projectId)}/sequences`, {
        params: { domain_experiment_id: options.domainExperimentId || undefined, state_revision_id: options.stateRevisionId || undefined },
        signal: options.signal,
    })).data;
}

async function listHierarchyHeads(path: string, signal?: AbortSignal): Promise<HierarchyMutationResult[]> {
    const items: HierarchyMutationResult[] = [];
    const seen = new Set<string>();
    let cursor: string | undefined;
    do {
        const page = await api.get<{ items: HierarchyMutationResult[]; next_cursor?: string | null }>(path, {
            params: { limit: 100, cursor }, signal,
        });
        items.push(...page.data.items);
        cursor = page.data.next_cursor ?? undefined;
        if (cursor && seen.has(cursor)) throw new Error('Project hierarchy returned a repeated page cursor.');
        if (cursor) seen.add(cursor);
    } while (cursor);
    return items;
}

export async function listGlobalExperiments(projectId: string, signal?: AbortSignal): Promise<HierarchyMutationResult[]> {
    return listHierarchyHeads(`/api/projects/${segment(projectId)}/experiments`, signal);
}

export async function listDomainExperiments(projectId: string, experimentId: string, signal?: AbortSignal): Promise<HierarchyMutationResult[]> {
    return listHierarchyHeads(`/api/projects/${segment(projectId)}/experiments/${segment(experimentId)}/domains`, signal);
}

export async function getGlobalExperiment(projectId: string, experimentId: string, signal?: AbortSignal): Promise<HierarchyMutationResult> {
    return (await api.get<HierarchyMutationResult>(`/api/projects/${segment(projectId)}/experiments/${segment(experimentId)}`, { signal })).data;
}

export async function getDomainExperiment(projectId: string, experimentId: string, domainId: string, signal?: AbortSignal): Promise<HierarchyMutationResult> {
    return (await api.get<HierarchyMutationResult>(`/api/projects/${segment(projectId)}/experiments/${segment(experimentId)}/domains/${segment(domainId)}`, { signal })).data;
}

export async function listDomainAdapters(signal?: AbortSignal): Promise<DomainAdapterRegistry> {
    return (await api.get<DomainAdapterRegistry>('/api/domain-adapters', { signal })).data;
}

export async function listProteinProjectCapabilities(signal?: AbortSignal): Promise<ProteinProjectCapabilityInventory> {
    return parseProteinProjectCapabilityInventory((await api.get<unknown>('/api/protein-project-capabilities', { signal })).data);
}

export async function listFamilyAlignmentCapabilities(signal?: AbortSignal): Promise<FamilyAlignmentSetupCapability[]> {
    return parseFamilyAlignmentCapabilities((await api.get<unknown>('/api/family-msa-project-capabilities', { signal })).data);
}

export async function createProjectWorkflowSetup(projectId: string, request: ProjectWorkflowSetupCreate): Promise<ProjectWorkflowSetupNavigation> {
    const { data } = await api.post<ProjectWorkflowSetupNavigation>(`/api/projects/${segment(projectId)}/workflow-setups`, request, { headers: { 'Idempotency-Key': crypto.randomUUID() } });
    return validateWorkflowSetupRoutes(data);
}

export async function getProjectWorkflowSetup(projectId: string, setupContextId: string, signal?: AbortSignal): Promise<ProjectWorkflowSetup> {
    const { data } = await api.get<ProjectWorkflowSetup>(`/api/projects/${segment(projectId)}/workflow-setups/${segment(setupContextId)}`, { signal });
    return validateWorkflowSetupRoutes(data);
}

export async function saveProjectWorkflowSetupDraft(projectId: string, setupContextId: string, request: { expected_generation: number; draft: JsonObject }): Promise<ProjectWorkflowSetup> {
    const { data } = await api.put<ProjectWorkflowSetup>(`/api/projects/${segment(projectId)}/workflow-setups/${segment(setupContextId)}/draft`, request, { headers: { 'Idempotency-Key': crypto.randomUUID() } });
    return validateWorkflowSetupRoutes(data);
}

export async function prepareProjectWorkflowSetup(projectId: string, setupContextId: string, expectedGeneration: number): Promise<ProjectWorkflowSetup> {
    const { data } = await api.post<ProjectWorkflowSetup>(`/api/projects/${segment(projectId)}/workflow-setups/${segment(setupContextId)}/prepare-launch`, { expected_generation: expectedGeneration }, { headers: { 'Idempotency-Key': crypto.randomUUID() } });
    return validateWorkflowSetupRoutes(data);
}

export async function deleteProjectWorkflowSetup(projectId: string, setupContextId: string): Promise<void> {
    await api.delete(`/api/projects/${segment(projectId)}/workflow-setups/${segment(setupContextId)}`, { headers: { 'Idempotency-Key': crypto.randomUUID() } });
}

export async function searchAdapterEntities(adapterId: string, query: string, limit = 25, signal?: AbortSignal): Promise<AdapterSearchResult> {
    return (await api.get<AdapterSearchResult>(`/api/domain-adapters/${segment(adapterId)}/entities/search`, { params: { q: query, limit }, signal })).data;
}

export async function attachExistingEntity(
    projectId: string, globalExperimentId: string, domainExperimentId: string, request: AttachExistingRequest,
): Promise<AttachmentReceipt> {
    return (await api.post<AttachmentReceipt>(`/api/projects/${segment(projectId)}/experiments/${segment(globalExperimentId)}/domains/${segment(domainExperimentId)}/attach`, request)).data;
}

/** Same hierarchy and safe-return contract for both Project result entrypoints. */
// Navigation only: this conveys no launch context, receipt or scientific authority.
export interface ProjectExperimentContext {
    projectId: string;
    globalExperimentId: string;
    domainExperimentId: string;
    globalExperimentRevisionId: string;
    domainRevisionId: string;
}

export function parseProjectExperimentContext(search: string): ProjectExperimentContext | null {
    const params = new URLSearchParams(search);
    const projectId = params.get('workspace_id')?.trim() ?? '';
    const globalExperimentId = params.get('global_experiment_id')?.trim() ?? '';
    const domainExperimentId = params.get('domain_experiment_id')?.trim() ?? '';
    const globalExperimentRevisionId = params.get('global_experiment_revision_id')?.trim() ?? '';
    const domainRevisionId = params.get('domain_revision_id')?.trim() ?? '';
    return projectId && globalExperimentId && domainExperimentId && globalExperimentRevisionId && domainRevisionId
        ? { projectId, globalExperimentId, domainExperimentId, globalExperimentRevisionId, domainRevisionId }
        : null;
}

export function safeProjectNavigationReturn(raw: string | null): string | null {
    if (!raw || !raw.startsWith('/projects/') || /[\\\r\n]/.test(raw)) return null;
    try {
        const uri = new URL(raw, 'https://bms.local');
        const decodedPath = decodeURIComponent(uri.pathname);
        if (
            uri.origin !== 'https://bms.local'
            || (!/^\/projects\/[^/\\\s]+$/.test(decodedPath) && !/^\/projects\/[^/\\\s]+\/analytics$/.test(decodedPath))
        ) return null;
        return `${uri.pathname}${uri.search}${uri.hash}`;
    } catch { return null; }
}

export function verifiedProjectReturnUri(context: Pick<LaunchContext, 'project_id' | 'global_experiment_id' | 'domain_experiment_id' | 'return_uri'>): string | null {
    const raw = context.return_uri;
    if (!raw || !raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\')) return null;
    try {
        const uri = new URL(raw, 'https://bms.local');
        if (uri.origin !== 'https://bms.local' || uri.hash) return null;
        const path = decodeURIComponent(uri.pathname);
        const query = uri.searchParams;
        if (Array.from(query.keys()).length !== new Set(query.keys()).size) return null;
        if (path === `/projects/${context.project_id}`) {
            if (Array.from(query.keys()).some(key => !['focus', 'selected', 'view', 'candidate_source', 'candidate_search', 'candidate_family', 'state_revision_id', 'map_cursor'].includes(key))
                || query.get('focus') !== context.global_experiment_id || !query.get('selected')) return null;
        } else if (path === `/projects/${context.project_id}/analytics`) {
            if (Array.from(query.keys()).some(key => !['jobs', 'tab', 'analysis_run_id', 'run_id'].includes(key))) return null;
        } else if (path === `/projects/${context.project_id}/experiments/${context.global_experiment_id}/domains/${context.domain_experiment_id}`) {
            if (Array.from(query.keys()).some(key => !['workspace', 'section'].includes(key))
                || query.get('workspace') !== 'protein'
                || !['overview', 'targets', 'datasets', 'plans', 'runs', 'results', 'comparisons', 'evidence', 'history', 'technical'].includes(query.get('section') ?? '')) return null;
        } else return null;
        return `${uri.pathname}${uri.search}`;
    } catch { return null; }
}

export async function getProjectResultContext(projectId: string, globalExperimentId: string, domainExperimentId: string, returnUri: string): Promise<ProjectResultContext> {
    const [project, global, domain] = await Promise.all([
        getProject(projectId), getGlobalExperiment(projectId, globalExperimentId), getDomainExperiment(projectId, globalExperimentId, domainExperimentId),
    ]);
    if (project.id !== projectId || global.id !== globalExperimentId || global.parent_id !== projectId
        || domain.id !== domainExperimentId || domain.parent_id !== globalExperimentId
        || !global.current_revision_id || !domain.current_revision_id) throw new Error('Exact Project result hierarchy is unavailable.');
    const context = {
        project_id: projectId, global_experiment_id: globalExperimentId, domain_experiment_id: domainExperimentId,
        global_experiment_revision_id: global.current_revision_id, domain_revision_id: domain.current_revision_id, return_uri: returnUri,
    };
    if (!verifiedProjectReturnUri(context)) throw new Error('The Project result return destination is invalid.');
    return context;
}

export async function getLaunchContext(launchContextId: string, signal?: AbortSignal): Promise<LaunchContext> {
    return (await api.get<LaunchContext>(`/api/launch-contexts/${segment(launchContextId)}`, { signal })).data;
}

export async function createProject(request: ProjectCreateRequest): Promise<HierarchyMutationResult> {
    return (await api.post<HierarchyMutationResult>('/api/projects', request)).data;
}

export async function updateProject(projectId: string, request: HierarchyPatch): Promise<HierarchyMutationResult> {
    return (await api.patch<HierarchyMutationResult>(`/api/projects/${segment(projectId)}`, request)).data;
}

export async function archiveProject(projectId: string, expectedHeadGeneration: number): Promise<HierarchyMutationResult> {
    return (await api.post<HierarchyMutationResult>(`/api/projects/${segment(projectId)}/archive`, { expected_head_generation: expectedHeadGeneration })).data;
}

export async function restoreProject(projectId: string, expectedHeadGeneration: number): Promise<HierarchyMutationResult> {
    return (await api.post<HierarchyMutationResult>(`/api/projects/${segment(projectId)}/restore`, { expected_head_generation: expectedHeadGeneration })).data;
}

export async function createGlobalExperiment(projectId: string, request: GlobalExperimentCreateRequest): Promise<HierarchyMutationResult> {
    return (await api.post<HierarchyMutationResult>(`/api/projects/${segment(projectId)}/experiments`, request)).data;
}

export async function createDomainExperiment(projectId: string, experimentId: string, request: DomainExperimentCreateRequest): Promise<HierarchyMutationResult> {
    return (await api.post<HierarchyMutationResult>(`/api/projects/${segment(projectId)}/experiments/${segment(experimentId)}/domains`, request)).data;
}

export async function createResearchRecord(subject: ResearchRecordSubject, request: ResearchRecordRequest): Promise<JsonObject> {
    let path = `/api/projects/${segment(subject.projectId)}`;
    if (subject.globalExperimentId) path += `/experiments/${segment(subject.globalExperimentId)}`;
    if (subject.domainExperimentId) path += `/domains/${segment(subject.domainExperimentId)}`;
    return (await api.post<JsonObject>(`${path}/records`, request)).data;
}

const domainOperatorPath = (projectId: string, globalExperimentId: string, domainExperimentId: string) =>
    `/api/projects/${segment(projectId)}/experiments/${segment(globalExperimentId)}/domains/${segment(domainExperimentId)}`;

export async function getNgsMolBioBinding(projectId: string, globalExperimentId: string, domainExperimentId: string, signal?: AbortSignal): Promise<NgsMolBioBindingStatus> {
    return (await api.get<NgsMolBioBindingStatus>(`${domainOperatorPath(projectId, globalExperimentId, domainExperimentId)}/binding`, { signal })).data;
}

export async function listDomainDatasets(projectId: string, globalExperimentId: string, domainExperimentId: string, signal?: AbortSignal, cursor?: string | null): Promise<{ schema: string; items: DomainDatasetHead[]; next_cursor: string | null; has_more: boolean }> {
    return (await api.get<{ schema: string; items: DomainDatasetHead[]; next_cursor: string | null; has_more: boolean }>(`${domainOperatorPath(projectId, globalExperimentId, domainExperimentId)}/datasets`, { params: { limit: 100, cursor: cursor ?? undefined }, signal })).data;
}

export async function listDomainDatasetRevisions(projectId: string, globalExperimentId: string, domainExperimentId: string, datasetId: string, signal?: AbortSignal, cursor?: string | null): Promise<{ schema: string; items: DomainDatasetRevisionSummary[]; next_cursor: string | null; has_more: boolean }> {
    return (await api.get<{ schema: string; items: DomainDatasetRevisionSummary[]; next_cursor: string | null; has_more: boolean }>(`${domainOperatorPath(projectId, globalExperimentId, domainExperimentId)}/datasets/${segment(datasetId)}/revisions`, { params: { limit: 100, cursor: cursor ?? undefined }, signal })).data;
}

export interface ProjectDetachRequest {
    target_id: string;
    kind?: string | null;
    receipt_id?: string | null;
    domain_experiment_id?: string | null;
    experiment_id?: string | null;
}

export interface ProjectDetachResponse {
    schema: 'bms.project.detach-result.v1';
    detached: boolean;
    project_id: string;
    target_id: string;
    kind: string | null;
    removed: Record<string, number>;
}

export async function detachProjectItem(projectId: string, request: ProjectDetachRequest): Promise<ProjectDetachResponse> {
    return (await api.post<ProjectDetachResponse>(`/api/projects/${segment(projectId)}/detach`, request)).data;
}

export interface ProjectRunLabelPatchRequest {
    entity_kind?: 'analysis_run' | 'stats_toolkit_run';
    title?: string | null;
    caption?: string | null;
    sync_remote?: boolean;
}

export interface ProjectRunLabelPatchResponse {
    project_id: string;
    run_id: string;
    entity_kind: 'analysis_run' | 'stats_toolkit_run';
    title: string | null;
    caption: string | null;
    updated_at: string;
    remote_synced: boolean;
}

export async function updateProjectRunLabel(
    projectId: string,
    runId: string,
    payload: ProjectRunLabelPatchRequest,
): Promise<ProjectRunLabelPatchResponse> {
    return (
        await api.patch<ProjectRunLabelPatchResponse>(
            `/api/projects/${segment(projectId)}/analytics/runs/${segment(runId)}`,
            payload,
        )
    ).data;
}

export async function launchDomainRunGroup(projectId: string, globalExperimentId: string, domainExperimentId: string, preparationLaunches: PreparationLaunchRequest[]): Promise<DomainRunGroup> {
    return (await api.post<DomainRunGroup>(`${domainOperatorPath(projectId, globalExperimentId, domainExperimentId)}/run-groups`, { preparation_launches: preparationLaunches }, { headers: { 'Idempotency-Key': crypto.randomUUID() } })).data;
}

export function projectManagerErrorMessage(error: unknown): string {
    if (isAxiosError(error)) {
        const detail = error.response?.data?.detail;
        if (typeof detail === 'string') return detail;
        if (detail && typeof detail === 'object' && 'message' in detail && typeof detail.message === 'string') return detail.message;
        if (error.response?.status) return `Project Manager request failed (${error.response.status})`;
    }
    return error instanceof Error ? error.message : 'Project Manager request failed';
}
