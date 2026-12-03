import { isAxiosError } from 'axios';
import { api, prepareJobSubmission, submitJob, type Job } from './api';
import type { BC2Document, BC2Source } from './bindcraft2StructureInputs';

/** Native preparation stays with Jobs; review the returned immutable request once. */
export async function submitNativeBinderRequest(request: Partial<Job>) {
    const payload = prepareJobSubmission(request, { launchContext: false });
    // Explicit destinations must reach the existing context owner, not the
    // standalone opt-out header. Never derive a destination from a source Job.
    const options = { launchContext: Boolean(payload.launch_context_id) };
    try {
        return payload.execution_target_id && !payload.execution_plan_approval
            ? await api.post('/api/jobs', payload, options.launchContext ? undefined : { headers: { 'X-BMS-Skip-Launch-Context': '1' } })
            : await submitJob(request, options);
    } catch (error) {
        if (!isAxiosError(error) || error.response?.status !== 409) throw error;
        const detail = error.response.data?.detail;
        if (detail?.code !== 'remote_prepared_job_review_required'
            || !detail.job_request?.execution_target_id || detail.job_request.execution_plan_approval) throw error;
        return submitJob(detail.job_request, { launchContext: Boolean(detail.job_request.launch_context_id) });
    }
}
import type { ResidueRef } from '../structureViewer/contracts/structureIdentity';

export type NativeBinderModel = 'ppiflow' | 'boltzgen' | 'opendde';
export function nativeBinderDraft(values: Record<string, UntypedApiValue>, jobName: string) {
    const { binder_native_drafts: _drafts, binder_workflow_draft: _workflow, native_job_request: _request, ...settings } = values;
    return { ...settings, job_name: jobName };
}
export interface NativeBinderParameter {
    name: string; type: string; label?: string; description?: string; default?: unknown;
    minimum?: number; maximum?: number; step?: number; enum?: Array<string | number>;
    required?: boolean; nullable?: boolean; aliases?: string[]; group?: string; section?: string; ui_group?: string; ui_control?: string;
    native_cli?: string | Record<string, string>; native_path?: string; ui_placeholder?: string;
    accepted_types?: string[]; items?: { type?: string }; units?: string; read_only?: boolean; unavailable_reason?: string; display_help?: string; required_help?: string;
    applicability?: boolean | NativeDisplayCondition;
    display_required?: boolean; display_applicable?: boolean; display_nullable?: boolean;
    required_when?: NativeDisplayCondition; applicable_when?: NativeDisplayCondition; nullable_when?: NativeDisplayCondition;
}
export type NativeDisplayCondition = Record<string, unknown>;
/** Discovery conditions affect copy/grouping only, never scientific values or admission. */
export function nativeDisplayMatches(condition: NativeDisplayCondition, values: Record<string, unknown>): boolean {
    // The model-owned discovery contract uses predicates, not browser validation.
    if (Array.isArray(condition.any)) return condition.any.some(item => nativeDisplayMatches(item as NativeDisplayCondition, values));
    if (Array.isArray(condition.all)) return condition.all.every(item => nativeDisplayMatches(item as NativeDisplayCondition, values));
    if (typeof condition.field === 'string') {
        const actual = values[condition.field];
        switch (condition.operator) {
            case 'truthy': return Boolean(actual);
            case 'falsy': return !actual;
            case 'equals': return actual === condition.value;
            case 'not_equals': return actual !== condition.value;
            case 'in': return Array.isArray(condition.value) && condition.value.includes(actual);
            default: return false;
        }
    }
    return Object.entries(condition).every(([key, expected]) => {
        const actual = values[key];
        if (Array.isArray(expected)) return expected.includes(actual);
        if (expected && typeof expected === 'object') {
            const test = expected as Record<string, unknown>;
            if ('$empty' in test) return (actual === undefined || actual === null || actual === '') === test.$empty;
            if ('$not' in test) return actual !== test.$not;
        }
        return actual === expected;
    });
}
export function nativeParameterDisplay(parameter: NativeBinderParameter, values: Record<string, unknown>) {
    return {
        required: parameter.required_when ? nativeDisplayMatches(parameter.required_when, values) : parameter.display_required ?? parameter.required === true,
        applicable: parameter.display_applicable ?? (typeof parameter.applicability === 'boolean' ? parameter.applicability : parameter.applicability ? nativeDisplayMatches(parameter.applicability, values) : parameter.applicable_when ? nativeDisplayMatches(parameter.applicable_when, values) : true),
        nullable: parameter.display_nullable ?? (parameter.nullable_when ? nativeDisplayMatches(parameter.nullable_when, values) : parameter.nullable ?? parameter.default === null),
    };
}
export const nativeBinderField = (name: string) => name.replace(/^boltzgen_/, '').replace(/^target_pdb_path$/, 'target_pdb');
export const nativeParameterKey = (parameter: NativeBinderParameter, values: Record<string, UntypedApiValue>) =>
    Object.hasOwn(values, parameter.name) ? parameter.name : parameter.aliases?.find(alias => Object.hasOwn(values, alias)) || parameter.name;
export interface NativeGenerationInventory {
    schema_version?: string;
    model_id?: string;
    mode: string;
    parameters: NativeBinderParameter[];
    parameter_schema?: Record<string, unknown>;
    profile?: unknown;
    assets?: unknown;
    native_behavior?: unknown;
    checkpoint?: string;
    v2_only?: boolean;
    request_field?: string;
    tasks?: unknown;
}
function parametersFromJsonSchema(schema: Record<string, unknown>): NativeBinderParameter[] {
    const properties = schema.properties;
    if (!properties || typeof properties !== 'object' || Array.isArray(properties)) return [];
    const required = new Set(Array.isArray(schema.required) ? schema.required.map(String) : []);
    return Object.entries(properties as Record<string, Record<string, unknown>>).map(([name, raw]) => {
        const prop = raw && typeof raw === 'object' ? raw : {};
        const variants = Array.isArray(prop.anyOf) ? prop.anyOf as Array<Record<string, unknown>> : null;
        const nonNull = variants ? variants.filter(v => v.type !== 'null') : [];
        const nullable = variants ? variants.some(v => v.type === 'null') : false;
        const primary = nonNull[0] ?? prop;
        const rawType = typeof primary.type === 'string' ? primary.type : (primary.$ref ? 'object' : 'string');
        const items = primary.items && typeof primary.items === 'object' ? primary.items as { type?: string } : undefined;
        const type = rawType === 'array' && items?.type === 'string' ? 'string_list' : rawType;
        const enumValues = Array.isArray(primary.enum)
            ? primary.enum as Array<string | number>
            : primary.const !== undefined ? [primary.const as string | number] : undefined;
        return {
            name,
            type,
            ...(typeof prop.title === 'string' ? { label: prop.title } : {}),
            ...(typeof prop.description === 'string' ? { description: prop.description } : {}),
            ...(Object.hasOwn(prop, 'default') ? { default: prop.default } : {}),
            ...(typeof primary.minimum === 'number' ? { minimum: primary.minimum } : {}),
            ...(typeof primary.maximum === 'number' ? { maximum: primary.maximum } : {}),
            ...(enumValues ? { enum: enumValues } : {}),
            ...(items ? { items } : {}),
            ...(required.has(name) ? { required: true } : {}),
            ...(nullable ? { nullable: true } : {}),
            ...(primary.const !== undefined ? { read_only: true } : {}),
        };
    });
}
export async function fetchNativeGenerationInventory(model: NativeBinderModel, mode: string): Promise<NativeGenerationInventory> {
    const response = await fetch(`/api/models/${model}/generation-settings?mode=${encodeURIComponent(mode)}`);
    if (!response.ok) throw new Error(`Native settings discovery failed (${response.status}).`);
    const inventory = await response.json() as NativeGenerationInventory;
    if (inventory.mode !== mode) throw new Error('Native settings discovery returned a different mode or no parameter contract.');
    if (!Array.isArray(inventory.parameters)) {
        if (model === 'opendde' && inventory.parameter_schema && typeof inventory.parameter_schema === 'object') {
            return { ...inventory, parameters: parametersFromJsonSchema(inventory.parameter_schema) };
        }
        throw new Error('Native settings discovery returned a different mode or no parameter contract.');
    }
    return inventory;
}
export const nativeBinderSections = (model: NativeBinderModel) => (model === 'ppiflow'
    ? ['Targets & templates', 'Design', 'Generation', 'Expert']
    : model === 'opendde'
        ? ['Targets & design', 'Generation', 'Expert']
        : ['Sources', 'Binder & protocol', 'Generation', 'Native selection', 'Expert']).map(label => ({ id: label, label }));

/** Presentation grouping only. Applicability, bounds and defaults come from discovery. */
export function nativeBinderSection(model: NativeBinderModel, parameter: NativeBinderParameter): string {
    if (nativeBinderSections(model).some(section => section.id === parameter.section)) return parameter.section!;
    const key = nativeBinderField(parameter.name);
    if (model === 'opendde') {
        if (['opendde_seeds', 'opendde_n_sample', 'opendde_n_step', 'opendde_n_cycle', 'num_parallel_jobs'].includes(key)) return 'Generation';
        if (['opendde_kernel_mode', 'opendde_numeric_mode', 'opendde_triatt_kernel', 'opendde_trimul_kernel', 'opendde_layernorm_type', 'opendde_cp_size', 'opendde_low_memory', 'opendde_enable_tf32', 'opendde_deterministic', 'opendde_enable_cache', 'opendde_enable_fusion', 'opendde_need_atom_confidence', 'opendde_use_template', 'opendde_use_rna_msa', 'opendde_dtype', 'opendde_checkpoint'].includes(key)) return 'Expert';
        return 'Targets & design';
    }
    if (model === 'ppiflow') {
        if (['target_pdb', 'framework_pdb', 'input_csv', 'target_chain', 'antigen_chain', 'heavy_chain', 'light_chain', 'binder_chain'].includes(key)) return 'Targets & templates';
        if (['specified_hotspots', 'samples_min_length', 'samples_max_length', 'sample_hotspot_rate_min', 'sample_hotspot_rate_max', 'cdr_length'].includes(key)) return 'Design';
        if (['samples_per_target', 'num_timesteps', 'dataset_seed'].includes(key)) return 'Generation';
        return 'Expert';
    }
    if (['target_pdb', 'target_pdb_path', 'target_chains', 'target_binding_positions', 'binding_site_residues', 'scaffold_path', 'scaffold_chain', 'scaffold_design_ranges', 'input_pdb', 'ligand_pdb', 'ligand_smiles', 'ntp_type'].includes(key)) return 'Sources';
    if (/^(protocol|binder_sequence|scaffold_length|nanobody_framework|nanobody_scaffold_specs|cdr_|secondary_structure)/.test(key)) return 'Binder & protocol';
    if (/^(num_designs|batch_size|seed|diffusion|sampling|step_scale|noise_scale|recycling)/.test(key)) return 'Generation';
    if (/^(rank|filter|budget|alpha|max_rmsd|min_plddt|diversity)/.test(key)) return 'Native selection';
    if (parameter.group === 'selection') return 'Native selection';
    if (parameter.group === 'run') return 'Generation';
    if (parameter.group === 'source') return 'Sources';
    return 'Expert';
}

/** Provenance is a draft reference, not an alternative scientific parameter bag. */
export function portableNativeSource(source: BC2Source): Omit<BC2Source, 'file'> {
    const { file: _file, derivedFrom, ...reference } = source;
    return { ...reference, ...(derivedFrom ? { derivedFrom: portableNativeSource(derivedFrom) } : {}) };
}

/** Author selectors are resolved by the native input-position owner, not viewer order. */
export interface BoltzgenSourcePositions {
    schema_version: 1; source_sha256: string;
    positions: Array<{ model_number: number; auth_asym_id: string; auth_seq_id: number; insertion_code: string; native_chain: string; native_position: number }>;
}
export async function fetchBoltzgenSourcePositions(path: string, signal?: AbortSignal): Promise<BoltzgenSourcePositions> {
    return (await api.post<BoltzgenSourcePositions>('/api/boltzgen/source-positions', { path }, { signal, timeout: 30000 })).data;
}
export async function boltzgenPositionsFromSelection(document: BC2Document, documentId: string, refs: readonly ResidueRef[], mapping: BoltzgenSourcePositions, chain?: string): Promise<string> {
    const digest = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(document.content));
    const sha256 = Array.from(new Uint8Array(digest), byte => byte.toString(16).padStart(2, '0')).join('');
    if (mapping.source_sha256 !== sha256) throw new Error('The source changed since inspection. Reopen the exact document before adopting residues.');
    if (document.models.length !== 1) throw new Error('Choose a single-model document before adopting native positions.');
    const selected = refs.map(ref => {
        if (ref.documentId !== documentId) throw new Error('Selection belongs to another document.');
        const rows = mapping.positions.filter(row => row.model_number === document.models[0].number && row.auth_asym_id === ref.authAsymId && row.auth_seq_id === ref.authSeqId && row.insertion_code === (ref.insertionCode || ''));
        if (rows.length !== 1) throw new Error('The selected author residue has no unique native position. The native settings are unchanged.');
        if (chain !== undefined && rows[0].native_chain !== chain) throw new Error('Choose residues on the declared native scaffold chain.');
        return rows[0];
    });
    return [...new Set(selected.map(row => chain === undefined ? `${row.native_chain}:${row.native_position}` : String(row.native_position)))].join(',');
}

/** PPIFlow consumes PDB author tokens. Never turn viewer ordinals into numbers. */
export function ppiflowHotspotsFromSelection(document: BC2Document, documentId: string, refs: readonly ResidueRef[], chain: string, mode: string): string {
    if (document.format !== 'pdb' || document.models.length !== 1) throw new Error('PPIFlow hotspot mapping requires the exact single-model PDB consumed by the sampler.');
    if (!chain || chain.length !== 1) throw new Error('Choose the exact native target/antigen chain first.');
    const residues = document.models[0].chains.find(item => item.id === chain)?.residues ?? [];
    return refs.map(ref => {
        if (ref.documentId !== documentId || ref.authAsymId !== chain || ref.authSeqId === undefined) throw new Error('The selected residue is not on the declared target/antigen chain and document.');
        const match = residues.find(residue => residue.resNum === ref.authSeqId && (residue.iCode || '') === (ref.insertionCode || ''));
        if (!match) throw new Error('The selected author residue is not present in the consumed PDB.');
        if (mode === 'protein_binder' && (match.iCode || residues.some(residue => residue.resNum === match.resNum && residue.iCode))) throw new Error('Protein PPIFlow integer hotspots cannot distinguish insertion variants. Enter the intended native integer mask explicitly.');
        return `${chain}${match.resNum}${match.iCode || ''}`;
    }).join(',');
}
