import type { ExecutionPolicy } from '../lib/executionPolicy';
import type { CandidateRef } from '../lib/binderSelectedRound';

export type MolecularDynamicsEngine = 'gromacs';

export type NativeMdp = Record<string, string | number>;
export interface MolecularDynamicsNativeStage {
    name: string;
    mdp: NativeMdp;
    checkpoint_interval_minutes?: number;
    plumed?: string;
    plumed_file?: string;
}
export interface MolecularDynamicsWindow {
    id: string;
    coordinates?: string;
    mdp?: Record<string, NativeMdp>;
    ph?: number;
}
export interface MolecularDynamicsAnalysisOptions {
    selection?: string | null;
    contacts?: Array<{ name: string; selection_a: string; selection_b: string; cutoff_angstrom: number }>;
    pull_coordinates?: Array<{
        coordinate: number;
        column: number;
        label: string;
        unit: string;
        groups: string[];
        window?: string | null;
    }>;
    wham?: {
        unit: string;
        temperature_k: number;
        bins?: number;
        begin_ps?: number;
        end_ps?: number | null;
        windows: Array<{ replica: number; window: string; coordinate: number; coordinate_count: number }>;
    } | null;
}

export type MolecularDynamicsStartingStructureKind =
    | 'rcsb'
    | 'design'
    | 'upload'
    | 'managed_fixture'
    | 'prior_md_input'
    | 'server_file'
    | 'candidate'
    | 'cm_candidate';

export interface MolecularDynamicsStartingStructureRef {
    kind: MolecularDynamicsStartingStructureKind;
    id: string;
    candidate_ref?: CandidateRef | null;
    cm_candidate_id?: string | null;
    model_number?: number | null;
    snapshot_job_id?: string | null;
}

export interface MolecularDynamicsNativeIntent {
    schema_version: 'bms.md.launch-intent.v2';
    name: string;
    launch_context_id?: string | null;
    return_to?: string | null;
    input: {
        kind: 'prepared' | 'compiled' | 'guided';
        coordinates?: string;
        topology?: string;
        tpr?: string;
        checkpoint?: string | null;
        index?: string | null;
        restraint_reference?: string | null;
        source_ref?: MolecularDynamicsStartingStructureRef;
        expected_source_sha256?: string;
        chemistry_profile_id?: string;
        chemistry_profile_sha256?: string;
        catalog_digest?: string;
        box_type?: string;
        padding_nm?: number;
        salt_molar?: number;
        neutralize?: boolean;
        ph?: number | null;
        ph_values?: number[] | null;
        titratable_groups?: string[] | null;
    };
    stages: MolecularDynamicsNativeStage[];
    windows?: MolecularDynamicsWindow[];
    replicas: number;
    random_seed: number;
    execution: { ntmpi: number; ntomp: number; gpu_offload: string; pin: string };
    analysis?: MolecularDynamicsAnalysisOptions | null;
    execution_target_id?: string | null;
    execution_policy?: ExecutionPolicy;
}

type NativeDraft<T> = T extends number
    ? number | string
    : T extends Array<infer U>
        ? NativeDraft<U>[]
        : T extends object
            ? { [K in keyof T]: NativeDraft<T[K]> }
            : T;
export type MolecularDynamicsNativeDraft = NativeDraft<MolecularDynamicsNativeIntent>;
export type MolecularDynamicsAnalysisDraft = NativeDraft<MolecularDynamicsAnalysisOptions>;

export interface MolecularDynamicsJobSpecV3 {
    schema: 'bms.md.job.v3';
    job_id: string;
    engine: 'gromacs';
    input: Record<string, unknown>;
    preparation?: Record<string, unknown>;
    chemistry?: Record<string, unknown>;
    stages: MolecularDynamicsNativeStage[];
    windows?: MolecularDynamicsWindow[];
    replicas: number;
    random_seed: number;
    execution: MolecularDynamicsNativeIntent['execution'];
    analysis?: MolecularDynamicsAnalysisOptions | null;
}
export type MolecularDynamicsJobSpec = MolecularDynamicsJobSpecV3;

export interface MolecularDynamicsLaunchConstraints {
    input_mode: 'structure';
    structure_sha256?: string;
    replicas: number;
    engine: MolecularDynamicsEngine;
    force_field: string;
    water_model: string;
    timestep_fs: number;
    temperature_k: number;
    pressure_bar: number;
    salt_molar: number;
    padding_nm: number;
    max_production_steps: number;
    max_minimization_steps: number;
    max_nvt_steps: number;
    max_npt_steps: number;
}

export interface MolecularDynamicsChemistryProfile {
    schema: 'bms.md.chemistry-profile.v1';
    id: string;
    version: string;
    profile_sha256: string;
    display_name: string;
    family: string;
    assurance: string;
    legacy: boolean;
    automatic_preparation: boolean;
    inventory_class: 'selectable' | 'candidate';
    availability_explanation: string;
    supported_engines: MolecularDynamicsEngine[];
    v1_preparation: { force_field: string; water_model: string };
    launch_constraints: MolecularDynamicsLaunchConstraints | null;
    scientific_validation: {
        validated: boolean;
        lane: string | null;
        version: string | null;
        scope: {
            launch_scope: string;
            system_classes: string[];
            composition?: string;
            protocol?: string;
            ionic_conditions?: string;
            observables?: string[];
        };
    };
    states: {
        installed: boolean;
        runtime_validated: boolean;
        scientifically_validated: boolean;
        operator_enabled: boolean;
        asset_probe_success: boolean;
        selectable: boolean;
    };
    explicit_exclusions: string[];
    runtime_identity: {
        runtime_id: string;
        runtime_version: string | null;
        sif_sha256: string | null;
    };
}

export interface MolecularDynamicsChemistryProfileInventory {
    schema: 'bms.md.chemistry-profile-inventory.v1';
    catalog_digest: string;
    profiles: MolecularDynamicsChemistryProfile[];
    selectable_profile_ids: string[];
    count: number;
    bounded: true;
}

export interface MolecularDynamicsServerFilePage {
    items: Array<{ id: string; label: string; format: 'pdb' | 'cif'; bytes: number }>;
    next_cursor: string | null;
    count: number;
}

export interface MolecularDynamicsForm {
    jobName: string;
    replicas: number;
    productionNs: number;
    randomSeed: number;
    paddingNm: number;
    saltMolar: number;
    temperatureK: number;
    pressureBar: number;
    minimizationSteps: number;
    nvtPs: number;
    nptPs: number;
    timestepFs: number;
    trajectoryIntervalPs: number;
    energyIntervalPs: number;
    checkpointIntervalMinutes: number;
    ntomp: number;
    neutralize?: boolean;
    ph?: number | null;
    ph_values?: number[] | null;
    titratable_groups?: string[] | null;
}

export interface MolecularDynamicsStartingStructureInspection {
    schema_version: 'bms.md.starting-structure-inspection.v1';
    source_ref: MolecularDynamicsStartingStructureRef;
    identity: {
        label: string;
        format: 'pdb' | 'cif';
        size_bytes: number;
        sha256: string;
        pdb_id: string | null;
        producer_job_id: string | null;
        design_id: string | null;
    };
    viewer: { url: string; format: 'pdb' | 'cif'; sha256: string };
    inspection: {
        model_count: number;
        chains: string[];
        atom_count: number;
        hetero_components: string[];
        parser: { name: 'biopython'; version: string };
    };
    admission: {
        state: 'profile_required' | 'admitted' | 'blocked';
        profile_id: string | null;
        code: string | null;
        message: string;
    };
}

export interface MolecularDynamicsPredictionSourceCandidate {
    source_ref: MolecularDynamicsStartingStructureRef;
    name: string;
    format: 'pdb' | 'cif';
    eligible: boolean;
    blocker_code: string | null;
    metrics: { plddt: number | null; ptm: number | null; iptm: number | null; confidence: number | null };
    created_at: string | null;
}

export interface MolecularDynamicsPredictionSourceCandidatePage {
    schema_version: 'bms.md.prediction-source-candidates.v1';
    job: {
        id: string;
        name: string;
        status: 'queued' | 'preparing' | 'running' | 'awaiting_input' | 'completed' | 'failed' | 'cancelled';
        model_id: string;
        mode: string;
        created_at: string | null;
        started_at: string | null;
        completed_at: string | null;
        failure: { code: string; message: string } | null;
    };
    candidates: MolecularDynamicsPredictionSourceCandidate[];
    next_cursor: string | null;
}

export interface MolecularDynamicsRequestedSettings {
    replicas: number;
    random_seed: number;
    padding_nm: number;
    salt_molar: number;
    neutralize: boolean;
    temperature_k: number;
    pressure_bar: number;
    timestep_fs: number;
    minimization_steps: number;
    nvt_ps: number;
    npt_ps: number;
    production_ns: number;
    trajectory_interval_ps: number;
    energy_interval_ps: number;
    checkpoint_interval_minutes: number;
    ntomp: number;
    ph?: number | null;
    ph_values?: number[] | null;
    titratable_groups?: string[] | null;
}

export interface MolecularDynamicsLaunchIntent {
    return_to?: string | null;
    execution_target_id?: string | null;
    execution_policy?: ExecutionPolicy;
    schema_version: 'bms.md.launch-intent.v1';
    name: string;
    source_ref: MolecularDynamicsStartingStructureRef;
    expected_source_sha256: string;
    chemistry_profile_id: string;
    chemistry_profile_sha256: string;
    catalog_digest: string;
    requested_settings: MolecularDynamicsRequestedSettings;
    launch_context_id: string | null;
}

export interface MolecularDynamicsLaunchPreview {
    execution_plan?: {
        plan_sha256: string;
        source_identity: { revision: string; tree: string };
        metadata: {
            static_components: Array<{ component_key: string }>;
            dynamic_templates: Array<{ component_key: string }>;
        };
    } | null;
    execution_target_id: string | null;
    execution_policy: ExecutionPolicy;
    schema_version: 'bms.md.launch-preview.v1';
    source: MolecularDynamicsStartingStructureInspection['identity'] & {
        source_ref: MolecularDynamicsStartingStructureRef;
    };
    chemistry: {
        profile_id: string;
        profile_sha256: string;
        catalog_digest: string;
        admitted: boolean;
    };
    requested_settings: MolecularDynamicsRequestedSettings;
    effective_request: Record<string, unknown>;
    warnings: Array<{ code: string; message: string }>;
    blockers: Array<{ code: string; message: string }>;
    preview_digest: string;
}

export interface MolecularDynamicsNativePreview
    extends Omit<MolecularDynamicsLaunchPreview, 'schema_version' | 'source' | 'chemistry' | 'requested_settings'> {
    schema_version: 'bms.md.launch-preview.v2';
    input_identity: Record<string, unknown>;
    source?: MolecularDynamicsLaunchPreview['source'] | null;
}

export {
    buildMolecularDynamicsCmCandidateRoute,
    buildMolecularDynamicsHandoffInitialValues,
    buildMolecularDynamicsPredictionRoute,
    buildMolecularDynamicsPredictionReturnRoute,
    buildResultsViewerMolecularDynamicsRoute,
    loadMolecularDynamicsDraft,
    parseMolecularDynamicsHandoffRoute,
    parseMolecularDynamicsHandoffUserSequence,
    parseMolecularDynamicsHandoffUserSequencePage,
    sanitizeRelativeReturnTo,
    storeMolecularDynamicsDraft,
} from './gen2StartingStructureState.js';

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;
const SHA256_RE = /^[0-9a-f]{64}$/;
const SOURCE_KINDS = new Set<MolecularDynamicsStartingStructureKind>([
    'rcsb', 'design', 'upload', 'managed_fixture', 'prior_md_input', 'server_file', 'candidate', 'cm_candidate',
]);
const finitePositive = (value: number) => Number.isFinite(value) && value > 0;
const stepsFromPs = (picoseconds: number, timestepFs: number) => Math.round((picoseconds * 1000) / timestepFs);
const stepsFromNs = (nanoseconds: number, timestepFs: number) => Math.round((nanoseconds * 1_000_000) / timestepFs);

const asRecord = (value: unknown, contract: string): Record<string, unknown> => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(`Invalid ${contract} response.`);
    return value as Record<string, unknown>;
};

export const DEFAULT_MOLECULAR_DYNAMICS_FORM: MolecularDynamicsForm = {
    jobName: 'molecular_dynamics',
    replicas: 1,
    productionNs: 0.001,
    randomSeed: 20260717,
    paddingNm: 1,
    saltMolar: 0.15,
    temperatureK: 300,
    pressureBar: 1,
    minimizationSteps: 50000,
    nvtPs: 100,
    nptPs: 100,
    timestepFs: 2,
    trajectoryIntervalPs: 1,
    energyIntervalPs: 0.2,
    checkpointIntervalMinutes: 15,
    ntomp: 8,
    neutralize: true,
    ph: null,
    ph_values: null,
    titratable_groups: null,
};

export const isConstantPhChemistryProfile = (
    profile: Pick<MolecularDynamicsChemistryProfile, 'id'> | string | null | undefined,
): boolean => {
    const id = typeof profile === 'string' ? profile : profile?.id;
    return typeof id === 'string' && id.startsWith('cphmd_');
};

export const parseTitrationPhLadder = (text: string): { values: number[] | null; error: string | null } => {
    const trimmed = text.trim();
    if (!trimmed) return { values: null, error: null };
    const parts = trimmed.split(',').map((part) => part.trim()).filter((part) => part.length > 0);
    if (parts.length === 0) return { values: null, error: null };
    const parsed: number[] = [];
    for (const part of parts) {
        const value = Number(part);
        if (!Number.isFinite(value) || value < 0 || value > 14) {
            return { values: null, error: `Invalid pH value '${part}' in titration ladder (must be between 0 and 14).` };
        }
        parsed.push(value);
    }
    return { values: parsed, error: null };
};

export const formatTitrationPhLadder = (values: number[] | null | undefined): string =>
    Array.isArray(values) && values.length > 0 ? values.join(', ') : '';

const parseOptionalPh = (value: unknown): number | null => {
    if (value == null || value === '') return null;
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed >= 0 && parsed <= 14 ? parsed : null;
};

const parseOptionalPhValues = (value: unknown): number[] | null => {
    if (!Array.isArray(value) || value.length === 0) return null;
    const parsed: number[] = [];
    for (const item of value) {
        const num = Number(item);
        if (!Number.isFinite(num) || num < 0 || num > 14) return null;
        parsed.push(num);
    }
    return parsed.length > 0 ? parsed : null;
};

const parseOptionalTitratableGroups = (value: unknown): string[] | null => {
    if (!Array.isArray(value) || value.length === 0) return null;
    const groups = value
        .filter((item): item is string => typeof item === 'string' && item.trim().length > 0)
        .map((item) => item.trim());
    return groups.length === value.length && groups.length > 0 ? groups : null;
};

export function hydrateMolecularDynamicsForm(
    initialValues?: Record<string, unknown>,
    fallbackJobName = DEFAULT_MOLECULAR_DYNAMICS_FORM.jobName,
): MolecularDynamicsForm {
    const initialSpec = (initialValues?.md_job_spec ?? initialValues?.md_job_config) as Record<string, unknown> | undefined;
    const intent = initialValues?.intent as Record<string, unknown> | undefined;
    const requested = intent?.requested_settings as Record<string, unknown> | undefined;
    const rawStages = initialSpec?.stages;
    const stages = rawStages && typeof rawStages === 'object' && !Array.isArray(rawStages)
        ? rawStages as Record<string, Record<string, unknown>>
        : undefined;
    const preparation = initialSpec?.preparation as Record<string, unknown> | undefined;
    const constantPh = preparation?.constant_ph as Record<string, unknown> | undefined;
    const execution = initialSpec?.execution as Record<string, unknown> | undefined;
    const production = stages?.production;
    const nvt = stages?.nvt;
    const npt = stages?.npt;
    const timestep = Number(production?.timestep_fs ?? DEFAULT_MOLECULAR_DYNAMICS_FORM.timestepFs);
    const finite = (value: unknown, fallback: number): number => {
        const parsed = Number(value);
        return Number.isFinite(parsed) ? parsed : fallback;
    };
    const explicitJobName = initialValues?.name ?? initialValues?.job_name ?? intent?.name;
    const specWindowPhs = Array.isArray(initialSpec?.windows)
        ? parseOptionalPhValues(
            initialSpec.windows
                .map((w) => (w && typeof w === 'object' ? (w as Record<string, unknown>).ph : undefined))
                .filter((v) => v !== undefined),
        )
        : null;
    const result: MolecularDynamicsForm = {
        ...DEFAULT_MOLECULAR_DYNAMICS_FORM,
        jobName: String(explicitJobName ?? fallbackJobName),
        replicas: finite(requested?.replicas ?? initialSpec?.replicas, DEFAULT_MOLECULAR_DYNAMICS_FORM.replicas),
        randomSeed: finite(requested?.random_seed ?? initialSpec?.random_seed, DEFAULT_MOLECULAR_DYNAMICS_FORM.randomSeed),
        paddingNm: finite(requested?.padding_nm ?? preparation?.padding_nm, DEFAULT_MOLECULAR_DYNAMICS_FORM.paddingNm),
        saltMolar: finite(requested?.salt_molar ?? preparation?.salt_molar, DEFAULT_MOLECULAR_DYNAMICS_FORM.saltMolar),
        neutralize: requested?.neutralize !== undefined ? requested.neutralize !== false : preparation?.neutralize !== false,
        temperatureK: finite(requested?.temperature_k ?? production?.temperature_k, DEFAULT_MOLECULAR_DYNAMICS_FORM.temperatureK),
        pressureBar: finite(requested?.pressure_bar ?? production?.pressure_bar, DEFAULT_MOLECULAR_DYNAMICS_FORM.pressureBar),
        timestepFs: finite(requested?.timestep_fs, timestep),
        minimizationSteps: finite(requested?.minimization_steps ?? stages?.minimization?.steps, DEFAULT_MOLECULAR_DYNAMICS_FORM.minimizationSteps),
        nvtPs: finite(requested?.nvt_ps, finite(nvt?.steps, (DEFAULT_MOLECULAR_DYNAMICS_FORM.nvtPs * 1000) / timestep) * timestep / 1000),
        nptPs: finite(requested?.npt_ps, finite(npt?.steps, (DEFAULT_MOLECULAR_DYNAMICS_FORM.nptPs * 1000) / timestep) * timestep / 1000),
        productionNs: finite(requested?.production_ns, finite(production?.steps, (DEFAULT_MOLECULAR_DYNAMICS_FORM.productionNs * 1_000_000) / timestep) * timestep / 1_000_000),
        trajectoryIntervalPs: finite(requested?.trajectory_interval_ps, finite(production?.trajectory_interval_steps, (DEFAULT_MOLECULAR_DYNAMICS_FORM.trajectoryIntervalPs * 1000) / timestep) * timestep / 1000),
        energyIntervalPs: finite(requested?.energy_interval_ps, finite(production?.energy_interval_steps, (DEFAULT_MOLECULAR_DYNAMICS_FORM.energyIntervalPs * 1000) / timestep) * timestep / 1000),
        checkpointIntervalMinutes: finite(requested?.checkpoint_interval_minutes ?? production?.checkpoint_interval_minutes, DEFAULT_MOLECULAR_DYNAMICS_FORM.checkpointIntervalMinutes),
        ntomp: finite(requested?.ntomp ?? execution?.ntomp, DEFAULT_MOLECULAR_DYNAMICS_FORM.ntomp),
        ph: parseOptionalPh(requested?.ph ?? preparation?.ph ?? constantPh?.ph),
        ph_values: parseOptionalPhValues(requested?.ph_values) ?? specWindowPhs,
        titratable_groups: parseOptionalTitratableGroups(requested?.titratable_groups ?? constantPh?.titratable_groups),
    };
    const draft = initialValues?.md_form;
    if (draft && typeof draft === 'object' && !Array.isArray(draft)) {
        const record = draft as Record<string, unknown>;
        (Object.keys(result) as Array<keyof MolecularDynamicsForm>).forEach((key) => {
            if (key === 'ph' || key === 'ph_values' || key === 'titratable_groups') return;
            const value = record[key];
            if (typeof value === typeof result[key]) (result as unknown as Record<string, unknown>)[key] = value;
        });
        if (Object.hasOwn(record, 'ph')) {
            result.ph = record.ph === null ? null : parseOptionalPh(record.ph);
        }
        if (Object.hasOwn(record, 'ph_values')) {
            result.ph_values = record.ph_values === null ? null : parseOptionalPhValues(record.ph_values);
        }
        if (Object.hasOwn(record, 'titratable_groups')) {
            result.titratable_groups = record.titratable_groups === null ? null : parseOptionalTitratableGroups(record.titratable_groups);
        }
    }
    return result;
}

/** Numeric text is converted only when entered, never blank → zero. Empty MDP values are omitted. */
export function serializeMolecularDynamicsNativeDraft(draft: MolecularDynamicsNativeDraft): MolecularDynamicsNativeIntent {
    const numeric = new Set([
        'replicas', 'random_seed', 'ntmpi', 'ntomp', 'padding_nm', 'salt_molar', 'checkpoint_interval_minutes',
        'cutoff_angstrom', 'coordinate', 'column', 'temperature_k', 'bins', 'begin_ps', 'end_ps', 'replica', 'coordinate_count',
        'ph',
    ]);
    const visit = (value: unknown, key = ''): unknown => {
        if (key === 'mdp' && value && typeof value === 'object' && !Array.isArray(value)) {
            return Object.fromEntries(
                Object.entries(value as Record<string, unknown>).filter(([, v]) => typeof v !== 'string' || v.trim() !== ''),
            );
        }
        if (key === 'ph' && typeof value === 'string' && value.trim() === '') {
            return null;
        }
        if (key === 'ph_values' && Array.isArray(value)) {
            return value
                .filter((item) => typeof item !== 'string' || item.trim() !== '')
                .map((item) => (typeof item === 'string' && Number.isFinite(Number(item)) ? Number(item) : item));
        }
        if (Array.isArray(value)) return value.map((item) => visit(item));
        if (value && typeof value === 'object') {
            return Object.fromEntries(Object.entries(value).map(([k, v]) => [k, visit(v, k)]));
        }
        if (numeric.has(key) && typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value))) {
            return Number(value);
        }
        return value;
    };
    return visit(draft) as MolecularDynamicsNativeIntent;
}

export function parseNativeMdp(text: string): NativeMdp {
    const mdp: NativeMdp = {};
    for (const line of text.split(/\r?\n/)) {
        const entry = line.split(';', 1)[0].trim();
        if (!entry) continue;
        const equals = entry.indexOf('=');
        if (equals < 1) throw new Error(`Expected native key = value: ${entry}`);
        const key = entry.slice(0, equals).trim();
        const val = entry.slice(equals + 1).trim();
        if (!val) throw new Error(`MDP entry '${key}' has an empty value; remove the line to use GROMACS defaults`);
        if (Object.hasOwn(mdp, key)) throw new Error('MDP import requires one key=value entry per key');
        mdp[key] = val;
    }
    return mdp;
}

export const renderNativeMdp = (mdp: NativeMdp) =>
    Object.entries(mdp)
        .filter(([, value]) => typeof value !== 'string' || value.trim() !== '')
        .map(([key, value]) => `${key} = ${value}`)
        .join('\n');

export function hydrateMolecularDynamicsNative(initial?: Record<string, unknown>): MolecularDynamicsNativeDraft | null {
    const intent = (
        (initial?.intent as Record<string, unknown> | undefined)?.schema_version === 'bms.md.launch-intent.v2'
            ? initial?.intent
            : (initial?.md_form as Record<string, unknown> | undefined)?.native_intent
    ) as MolecularDynamicsNativeDraft | undefined;
    if (intent?.schema_version === 'bms.md.launch-intent.v2') {
        return structuredClone({
            ...intent,
            ...('execution_target_id' in (initial ?? {}) ? { execution_target_id: initial!.execution_target_id as string | null } : {}),
            ...('execution_policy' in (initial ?? {}) ? { execution_policy: initial!.execution_policy as ExecutionPolicy } : {}),
        });
    }
    const spec = (initial?.md_job_spec ?? initial?.md_job_config) as Record<string, unknown> | undefined;
    if (spec?.schema !== 'bms.md.job.v3') return null;
    const input = spec.input as Record<string, unknown>;
    const fields = ['coordinates', 'topology', 'tpr', 'checkpoint', 'index', 'restraint_reference'];
    const nativeInput: MolecularDynamicsNativeIntent['input'] = {
        kind: input.tpr ? 'compiled' : input.structure ? 'guided' : 'prepared',
    };
    for (const field of fields) if (typeof input[field] === 'string') Object.assign(nativeInput, { [field]: input[field] });
    if (input.structure) {
        const prep = (spec.preparation && typeof spec.preparation === 'object' && !Array.isArray(spec.preparation))
            ? spec.preparation as Record<string, unknown>
            : undefined;
        const constantPh = (prep?.constant_ph && typeof prep.constant_ph === 'object' && !Array.isArray(prep.constant_ph))
            ? prep.constant_ph as Record<string, unknown>
            : undefined;
        if (prep) {
            const { constant_ph: _ignoredCph, protonation_method: _ignoredMethod, ...restPrep } = prep;
            Object.assign(nativeInput, restPrep);
        }
        if (nativeInput.ph == null && typeof constantPh?.ph === 'number' && Number.isFinite(constantPh.ph)) {
            nativeInput.ph = constantPh.ph;
        }
        if (nativeInput.titratable_groups == null) {
            const parsedGroups = parseOptionalTitratableGroups(constantPh?.titratable_groups);
            if (parsedGroups) nativeInput.titratable_groups = parsedGroups;
        }
        if (nativeInput.ph_values == null && Array.isArray(spec.windows)) {
            const windowPhs = parseOptionalPhValues(
                spec.windows
                    .map((w) => (w && typeof w === 'object' ? (w as Record<string, unknown>).ph : undefined))
                    .filter((v) => v !== undefined),
            );
            if (windowPhs) nativeInput.ph_values = windowPhs;
        }
        const chemistry = spec.chemistry as Record<string, unknown>;
        Object.assign(nativeInput, {
            source_ref: resolveMolecularDynamicsCloneSource(initial ?? {}),
            chemistry_profile_id: chemistry?.profile_id,
            chemistry_profile_sha256: chemistry?.profile_sha256,
            catalog_digest: chemistry?.catalog_digest,
        });
    }
    const execution = spec.execution as MolecularDynamicsNativeIntent['execution'];
    return structuredClone({
        schema_version: 'bms.md.launch-intent.v2',
        name: String(initial?.name ?? initial?.job_name ?? 'molecular_dynamics'),
        input: nativeInput,
        stages: spec.stages,
        replicas: spec.replicas,
        random_seed: spec.random_seed,
        execution: {
            ntmpi: execution.ntmpi,
            ntomp: execution.ntomp,
            gpu_offload: execution.gpu_offload,
            pin: execution.pin,
        },
        ...('analysis' in spec ? { analysis: spec.analysis } : {}),
        ...('windows' in spec ? { windows: spec.windows } : {}),
        ...('execution_target_id' in (initial ?? {}) ? { execution_target_id: initial!.execution_target_id } : {}),
        ...('execution_policy' in (initial ?? {}) ? { execution_policy: initial!.execution_policy } : {}),
    }) as MolecularDynamicsNativeDraft;
}

export const molecularDynamicsSourceKey = (source: MolecularDynamicsStartingStructureRef): string => {
    const ref = source.candidate_ref;
    return JSON.stringify([
        source.kind,
        source.id,
        source.cm_candidate_id ?? null,
        source.model_number ?? null,
        source.snapshot_job_id ?? null,
        ref?.kind === 'design'
            ? [ref.kind, ref.job_id, ref.design_id, ref.document?.artifact_id ?? null, ref.document?.target_state ?? null, ref.document?.model ?? null]
            : ref?.kind === 'native_document'
                ? [ref.kind, ref.job_id, ref.artifact_id, ref.target_state ?? null, ref.model ?? null]
                : null,
    ]);
};

export const parseMolecularDynamicsSourceRef = (value: unknown, contract: string): MolecularDynamicsStartingStructureRef => {
    const record = asRecord(value, contract);
    if (!SOURCE_KINDS.has(record.kind as MolecularDynamicsStartingStructureKind) || typeof record.id !== 'string' || !record.id.trim()) {
        throw new Error(`Invalid ${contract} response.`);
    }
    if (record.snapshot_job_id != null && (typeof record.snapshot_job_id !== 'string' || !UUID_RE.test(record.snapshot_job_id))) {
        throw new Error(`Invalid ${contract} snapshot Job.`);
    }
    if (record.model_number != null && !Number.isInteger(record.model_number)) {
        throw new Error(`Invalid ${contract} model.`);
    }
    if (record.kind === 'candidate') {
        const ref = asRecord(record.candidate_ref, contract);
        if (!['design', 'native_document'].includes(String(ref.kind)) || ref.job_id !== record.id) {
            throw new Error(`Invalid ${contract} candidate.`);
        }
    } else if (record.candidate_ref != null) {
        throw new Error(`Invalid ${contract} candidate.`);
    }
    if (record.kind === 'cm_candidate') {
        if (typeof record.cm_candidate_id !== 'string' || !record.cm_candidate_id.trim() || record.cm_candidate_id.length > 256) {
            throw new Error(`Invalid ${contract} CM candidate.`);
        }
    } else if (record.cm_candidate_id != null) {
        throw new Error(`Invalid ${contract} CM candidate.`);
    }
    return record as unknown as MolecularDynamicsStartingStructureRef;
};

export const parseMolecularDynamicsChemistryProfileInventory = (value: unknown): MolecularDynamicsChemistryProfileInventory => {
    const contract = 'chemistry profile inventory';
    const root = asRecord(value, contract);
    if (
        root.schema !== 'bms.md.chemistry-profile-inventory.v1'
        || !SHA256_RE.test(String(root.catalog_digest))
        || !Array.isArray(root.profiles)
        || !Array.isArray(root.selectable_profile_ids)
    ) {
        throw new Error(`Invalid ${contract} response.`);
    }
    for (const entry of root.profiles) {
        const profile = asRecord(entry, contract);
        if (
            profile.schema !== 'bms.md.chemistry-profile.v1'
            || typeof profile.id !== 'string'
            || !SHA256_RE.test(String(profile.profile_sha256))
            || !asRecord(profile.states, contract)
        ) {
            throw new Error(`Invalid ${contract} response.`);
        }
    }
    return value as MolecularDynamicsChemistryProfileInventory;
};

export const parseMolecularDynamicsServerFilePage = (value: unknown): MolecularDynamicsServerFilePage => {
    const contract = 'server-file inventory';
    const root = asRecord(value, contract);
    if (!Array.isArray(root.items) || typeof root.count !== 'number') throw new Error(`Invalid ${contract} response.`);
    return value as MolecularDynamicsServerFilePage;
};

export const parseMolecularDynamicsStartingStructureInspection = (
    value: unknown,
    expectedSource?: MolecularDynamicsStartingStructureRef,
    expectedProfileId?: string,
): MolecularDynamicsStartingStructureInspection => {
    const contract = 'starting-structure inspection';
    const root = asRecord(value, contract);
    if (root.schema_version !== 'bms.md.starting-structure-inspection.v1') throw new Error(`Invalid ${contract} response.`);
    const sourceRef = parseMolecularDynamicsSourceRef(root.source_ref, contract);
    if (expectedSource && molecularDynamicsSourceKey(sourceRef) !== molecularDynamicsSourceKey(expectedSource)) {
        throw new Error(`Invalid ${contract} response.`);
    }
    const identity = asRecord(root.identity, contract);
    const viewer = asRecord(root.viewer, contract);
    const admission = asRecord(root.admission, contract);
    if (
        !SHA256_RE.test(String(identity.sha256))
        || viewer.sha256 !== identity.sha256
        || !['pdb', 'cif'].includes(String(identity.format))
        || !['profile_required', 'admitted', 'blocked'].includes(String(admission.state))
    ) {
        throw new Error(`Invalid ${contract} response.`);
    }
    if (expectedProfileId && admission.profile_id !== expectedProfileId) throw new Error(`Invalid ${contract} response.`);
    return value as MolecularDynamicsStartingStructureInspection;
};

export const parseMolecularDynamicsPredictionSourceCandidates = (
    value: unknown,
    expectedJobId?: string,
): MolecularDynamicsPredictionSourceCandidatePage => {
    const contract = 'prediction source candidates';
    const root = asRecord(value, contract);
    const job = asRecord(root.job, contract);
    if (
        root.schema_version !== 'bms.md.prediction-source-candidates.v1'
        || typeof job.id !== 'string'
        || (expectedJobId && job.id !== expectedJobId)
        || !Array.isArray(root.candidates)
    ) {
        throw new Error(`Invalid ${contract} response.`);
    }
    return value as MolecularDynamicsPredictionSourceCandidatePage;
};

export function parseMolecularDynamicsNativePreview(
    value: unknown,
    intent?: MolecularDynamicsNativeIntent,
): MolecularDynamicsNativePreview {
    const contract = 'native launch preview';
    const root = asRecord(value, contract);
    if (root.schema_version !== 'bms.md.launch-preview.v2' || !SHA256_RE.test(String(root.preview_digest))) {
        throw new Error(`Invalid ${contract} response.`);
    }
    const policy = asRecord(root.execution_policy, contract);
    if (
        intent
        && (root.execution_target_id !== (intent.execution_target_id ?? null)
            || policy.remote_result_policy !== (intent.execution_policy?.remote_result_policy ?? 'manual'))
    ) {
        throw new Error('Launch preview changed the requested execution target or return policy.');
    }
    const effective = asRecord(root.effective_request, contract);
    if (!Array.isArray(effective.stages) || !Array.isArray(root.warnings) || !Array.isArray(root.blockers)) {
        throw new Error(`Invalid ${contract} response.`);
    }
    return value as MolecularDynamicsNativePreview;
}

export function parseMolecularDynamicsLaunchPreview(
    value: unknown,
    expectedIntent: MolecularDynamicsNativeIntent,
): MolecularDynamicsNativePreview;
export function parseMolecularDynamicsLaunchPreview(
    value: unknown,
    expectedIntent?: MolecularDynamicsLaunchIntent,
): MolecularDynamicsLaunchPreview;
export function parseMolecularDynamicsLaunchPreview(
    value: unknown,
    expectedIntent?: MolecularDynamicsLaunchIntent | MolecularDynamicsNativeIntent,
): MolecularDynamicsLaunchPreview | MolecularDynamicsNativePreview {
    const contract = 'launch preview';
    const root = asRecord(value, contract);
    if (root.schema_version === 'bms.md.launch-preview.v2') {
        return parseMolecularDynamicsNativePreview(
            value,
            expectedIntent?.schema_version === 'bms.md.launch-intent.v2' ? expectedIntent : undefined,
        );
    }
    if (
        expectedIntent?.schema_version === 'bms.md.launch-intent.v2'
        || root.schema_version !== 'bms.md.launch-preview.v1'
        || !SHA256_RE.test(String(root.preview_digest))
    ) {
        throw new Error(`Invalid ${contract} response.`);
    }
    const policy = asRecord(root.execution_policy, contract);
    const source = asRecord(root.source, contract);
    const chemistry = asRecord(root.chemistry, contract);
    const effective = asRecord(root.effective_request, contract);
    if (
        !SHA256_RE.test(String(source.sha256))
        || !SHA256_RE.test(String(chemistry.profile_sha256))
        || !SHA256_RE.test(String(chemistry.catalog_digest))
        || effective.engine !== 'gromacs'
        || !Array.isArray(root.warnings)
        || !Array.isArray(root.blockers)
    ) {
        throw new Error(`Invalid ${contract} response.`);
    }
    if (expectedIntent) {
        const sourceRef = parseMolecularDynamicsSourceRef(source.source_ref, contract);
        if (
            root.execution_target_id !== (expectedIntent.execution_target_id ?? null)
            || policy.remote_result_policy !== (expectedIntent.execution_policy?.remote_result_policy ?? 'manual')
        ) {
            throw new Error('Launch preview changed the requested execution target or return policy.');
        }
        if (
            sourceRef.kind !== expectedIntent.source_ref.kind
            || sourceRef.id !== expectedIntent.source_ref.id
            || (sourceRef.cm_candidate_id ?? null) !== (expectedIntent.source_ref.cm_candidate_id ?? null)
            || source.sha256 !== expectedIntent.expected_source_sha256
            || chemistry.profile_id !== expectedIntent.chemistry_profile_id
            || chemistry.profile_sha256 !== expectedIntent.chemistry_profile_sha256
            || chemistry.catalog_digest !== expectedIntent.catalog_digest
            || chemistry.admitted !== true
        ) {
            throw new Error(`Invalid ${contract} response.`);
        }
    }
    return value as MolecularDynamicsLaunchPreview;
}

export const validateMolecularDynamicsForm = (
    form: MolecularDynamicsForm,
    chemistryProfile?: MolecularDynamicsChemistryProfile,
    hasStructure = true,
): string[] => {
    const errors: string[] = [];
    const constraints = chemistryProfile?.launch_constraints;
    const maxReplicas = constraints?.replicas ?? 8;
    if (!form.jobName.trim()) errors.push('Job name is required.');
    if (!hasStructure) errors.push('An inspected starting structure is required.');
    if (!Number.isInteger(form.replicas) || form.replicas < 1 || form.replicas > maxReplicas) {
        errors.push(`Replica count must be an integer from 1 to ${maxReplicas}.`);
    }
    if (!finitePositive(form.productionNs) || form.productionNs > 10_000) {
        errors.push('Production duration must be greater than 0 and no more than 10,000 ns per replica.');
    }
    if (!Number.isInteger(form.randomSeed) || form.randomSeed < 1 || form.randomSeed > 2_147_483_647) {
        errors.push('Random seed must be a positive 32-bit integer.');
    }
    if (!Number.isFinite(form.timestepFs) || form.timestepFs < 0.5 || form.timestepFs > 2.0) {
        errors.push('Guided timestep must be between 0.5 and 2.0 fs (use native mode with HMR for >2 fs).');
    }
    if (!Number.isFinite(form.paddingNm) || form.paddingNm < 0.5 || form.paddingNm > 5.0) {
        errors.push('Box padding must be between 0.5 and 5.0 nm.');
    }
    if (!Number.isFinite(form.saltMolar) || form.saltMolar < 0 || form.saltMolar > 2.0) {
        errors.push('Salt concentration must be between 0 and 2.0 M.');
    }
    if (form.ph != null && (!Number.isFinite(form.ph) || form.ph < 0 || form.ph > 14)) {
        errors.push('pH must be between 0 and 14.');
    }
    if (form.ph_values != null) {
        if (!Array.isArray(form.ph_values) || form.ph_values.some((v) => typeof v !== 'number' || !Number.isFinite(v) || v < 0 || v > 14)) {
            errors.push('Titration pH ladder values must be numbers between 0 and 14.');
        } else if (chemistryProfile && !isConstantPhChemistryProfile(chemistryProfile) && form.ph_values.length > 0) {
            errors.push('Titration pH ladder is only supported for constant-pH (cphmd_*) chemistry profiles.');
        }
    }
    if (form.titratable_groups != null && (!Array.isArray(form.titratable_groups) || form.titratable_groups.some((g) => typeof g !== 'string' || !g.trim()))) {
        errors.push('Titratable groups must be non-empty residue names.');
    }
    if (chemistryProfile && isConstantPhChemistryProfile(chemistryProfile) && form.ph == null && !(form.ph_values && form.ph_values.length > 0)) {
        errors.push('Target pH (0–14) or a titration pH ladder is required for constant-pH chemistry profiles.');
    }
    if (!Number.isFinite(form.temperatureK) || form.temperatureK < 200 || form.temperatureK > 500) {
        errors.push('Temperature must be between 200 and 500 K.');
    }
    if (!Number.isFinite(form.pressureBar) || form.pressureBar < 0.1 || form.pressureBar > 1000) {
        errors.push('Pressure must be between 0.1 and 1000 bar.');
    }
    if (!finitePositive(form.trajectoryIntervalPs)) errors.push('Trajectory interval must be greater than 0 ps.');
    if (!finitePositive(form.energyIntervalPs)) errors.push('Energy interval must be greater than 0 ps.');
    if (
        finitePositive(form.productionNs)
        && finitePositive(form.trajectoryIntervalPs)
        && finitePositive(form.timestepFs)
        && stepsFromPs(form.trajectoryIntervalPs, form.timestepFs) > stepsFromNs(form.productionNs, form.timestepFs)
    ) {
        errors.push('Trajectory interval must not exceed the production duration.');
    }
    if (
        finitePositive(form.productionNs)
        && finitePositive(form.energyIntervalPs)
        && finitePositive(form.timestepFs)
        && stepsFromPs(form.energyIntervalPs, form.timestepFs) > stepsFromNs(form.productionNs, form.timestepFs)
    ) {
        errors.push('Energy interval must not exceed the production duration.');
    }
    if (!Number.isFinite(form.checkpointIntervalMinutes) || form.checkpointIntervalMinutes < 1 || form.checkpointIntervalMinutes > 1440) {
        errors.push('Checkpoint interval must be between 1 and 1440 minutes.');
    }
    if (!Number.isInteger(form.minimizationSteps) || form.minimizationSteps < 1) {
        errors.push('Minimization steps must be a positive integer.');
    }
    if (!finitePositive(form.nvtPs) || !finitePositive(form.nptPs)) {
        errors.push('NVT and NPT durations must be greater than 0 ps.');
    }
    if (form.neutralize === false) {
        errors.push('Neutralization is required by curated chemistry profiles. Enable neutralization before preview.');
    }
    if (!Number.isInteger(form.ntomp) || form.ntomp < 1 || form.ntomp > 128) {
        errors.push('CPU threads must be an integer from 1 to 128.');
    }
    if (chemistryProfile && !constraints) {
        errors.push(`Chemistry profile ${chemistryProfile.display_name} has no selectable launch constraints.`);
    }
    if (constraints && finitePositive(form.timestepFs)) {
        const productionSteps = stepsFromNs(form.productionNs, form.timestepFs);
        const nvtSteps = stepsFromPs(form.nvtPs, form.timestepFs);
        const nptSteps = stepsFromPs(form.nptPs, form.timestepFs);
        if (productionSteps > constraints.max_production_steps) {
            errors.push(`Production is limited to ${constraints.max_production_steps.toLocaleString()} steps for ${chemistryProfile!.display_name}.`);
        }
        if (form.minimizationSteps > constraints.max_minimization_steps) {
            errors.push(`Minimization is limited to ${constraints.max_minimization_steps.toLocaleString()} steps for ${chemistryProfile!.display_name}.`);
        }
        if (nvtSteps > constraints.max_nvt_steps) {
            errors.push(`NVT is limited to ${constraints.max_nvt_steps.toLocaleString()} steps for ${chemistryProfile!.display_name}.`);
        }
        if (nptSteps > constraints.max_npt_steps) {
            errors.push(`NPT is limited to ${constraints.max_npt_steps.toLocaleString()} steps for ${chemistryProfile!.display_name}.`);
        }
    }
    return errors;
};

export const validateMolecularDynamicsChemistryProfile = (
    profile: MolecularDynamicsChemistryProfile | undefined,
    engine: MolecularDynamicsEngine,
    automaticPreparationRequired = true,
    savedProfileDigest?: string,
): string[] => {
    if (!profile) {
        return ['The selected chemistry profile is stale or no longer present in the deployed catalog.'];
    }
    if (!profile.states.selectable) {
        return [`Chemistry profile ${profile.display_name} is a candidate and is not selectable. ${profile.availability_explanation}`];
    }
    if (savedProfileDigest !== undefined && savedProfileDigest !== profile.profile_sha256) {
        return ['The saved chemistry profile digest is stale; explicitly reselect the profile before launch.'];
    }
    if (automaticPreparationRequired && !profile.automatic_preparation) {
        return [`Chemistry profile ${profile.display_name} does not support automatic preparation.`];
    }
    if (!profile.supported_engines.includes(engine)) {
        return [`Chemistry profile ${profile.display_name} is not validated for ${engine}.`];
    }
    if (!profile.scientific_validation.scope.launch_scope) {
        return [`Chemistry profile ${profile.display_name} has no explicit validation scope.`];
    }
    if (automaticPreparationRequired && !profile.launch_constraints) {
        return [`Chemistry profile ${profile.display_name} has no selectable launch constraints.`];
    }
    return [];
};

export const applyMolecularDynamicsProfileDefaults = (
    form: MolecularDynamicsForm,
    profile: MolecularDynamicsChemistryProfile,
): MolecularDynamicsForm => {
    const isCphmd = isConstantPhChemistryProfile(profile);
    const phDefaults: Pick<MolecularDynamicsForm, 'ph' | 'ph_values' | 'titratable_groups'> = isCphmd
        ? {
            ph: form.ph ?? 7.0,
            ph_values: form.ph_values ?? null,
            titratable_groups: form.titratable_groups ?? null,
        }
        : {
            ph: form.ph ?? null,
            ph_values: null,
            titratable_groups: null,
        };
    const constraints = profile.launch_constraints;
    if (!constraints) return { ...form, ...phDefaults };
    const timestep = form.timestepFs || constraints.timestep_fs;
    const maxProdNs = (constraints.max_production_steps * timestep) / 1_000_000;
    const maxNvtPs = (constraints.max_nvt_steps * timestep) / 1000;
    const maxNptPs = (constraints.max_npt_steps * timestep) / 1000;
    return {
        ...form,
        ...phDefaults,
        replicas: Math.min(Math.max(1, form.replicas), constraints.replicas),
        minimizationSteps: Math.min(form.minimizationSteps, constraints.max_minimization_steps),
        nvtPs: Math.min(form.nvtPs, maxNvtPs),
        nptPs: Math.min(form.nptPs, maxNptPs),
        productionNs: Math.min(form.productionNs, maxProdNs),
    };
};

export const molecularDynamicsRequestedSettings = (
    form: MolecularDynamicsForm,
): MolecularDynamicsRequestedSettings => ({
    replicas: form.replicas,
    random_seed: form.randomSeed,
    padding_nm: form.paddingNm,
    salt_molar: form.saltMolar,
    neutralize: form.neutralize !== false,
    temperature_k: form.temperatureK,
    pressure_bar: form.pressureBar,
    timestep_fs: form.timestepFs,
    minimization_steps: form.minimizationSteps,
    nvt_ps: form.nvtPs,
    npt_ps: form.nptPs,
    production_ns: form.productionNs,
    trajectory_interval_ps: form.trajectoryIntervalPs,
    energy_interval_ps: form.energyIntervalPs,
    checkpoint_interval_minutes: form.checkpointIntervalMinutes,
    ntomp: form.ntomp,
    ...(form.ph != null ? { ph: form.ph } : {}),
    ...(form.ph_values && form.ph_values.length > 0 ? { ph_values: form.ph_values } : {}),
    ...(form.titratable_groups && form.titratable_groups.length > 0 ? { titratable_groups: form.titratable_groups } : {}),
});

export const buildMolecularDynamicsLaunchIntent = ({
    form,
    source,
    profile,
    catalogDigest,
    launchContextId,
    returnTo,
    execution_target_id = null,
    execution_policy = { remote_result_policy: 'manual' },
}: {
    form: MolecularDynamicsForm;
    source: Pick<MolecularDynamicsStartingStructureInspection, 'source_ref' | 'identity'>;
    profile: MolecularDynamicsChemistryProfile;
    catalogDigest: string;
    launchContextId?: string | null;
    returnTo?: string | null;
    execution_target_id?: string | null;
    execution_policy?: ExecutionPolicy;
}): MolecularDynamicsLaunchIntent => {
    if (!form.jobName.trim()) throw new Error('Job name is required.');
    if (!SHA256_RE.test(source.identity.sha256)) throw new Error('Inspected starting-structure SHA-256 is invalid.');
    if (!SHA256_RE.test(profile.profile_sha256) || !SHA256_RE.test(catalogDigest)) {
        throw new Error('Chemistry profile or catalog identity is invalid.');
    }
    const errors = [
        ...validateMolecularDynamicsForm(form, profile, true),
        ...validateMolecularDynamicsChemistryProfile(profile, 'gromacs', true),
    ];
    if (errors.length) throw new Error(errors.join(' '));
    return {
        schema_version: 'bms.md.launch-intent.v1',
        ...(returnTo !== undefined ? { return_to: returnTo } : {}),
        execution_target_id,
        execution_policy,
        name: form.jobName.trim(),
        source_ref: { ...source.source_ref },
        expected_source_sha256: source.identity.sha256,
        chemistry_profile_id: profile.id,
        chemistry_profile_sha256: profile.profile_sha256,
        catalog_digest: catalogDigest,
        requested_settings: molecularDynamicsRequestedSettings(form),
        launch_context_id: launchContextId ?? null,
    };
};

export const resolveMolecularDynamicsCloneSource = (
    initialValues: Record<string, unknown>,
): MolecularDynamicsStartingStructureRef | null => {
    const retained = initialValues.md_source_provenance as Record<string, unknown> | undefined;
    if (retained?.snapshot && retained.source_ref && typeof initialValues.source_job_id === 'string' && UUID_RE.test(initialValues.source_job_id)) {
        try {
            return { ...parseMolecularDynamicsSourceRef(retained.source_ref, 'retained clone source'), snapshot_job_id: initialValues.source_job_id };
        } catch {
            return null;
        }
    }
    const nativeIntent = initialValues.intent as MolecularDynamicsNativeIntent | undefined;
    if (nativeIntent?.schema_version === 'bms.md.launch-intent.v2' && nativeIntent.input.kind === 'guided') {
        try { return parseMolecularDynamicsSourceRef(nativeIntent.input.source_ref, 'native clone source'); } catch { return null; }
    }
    const guidedIntent = initialValues.intent as MolecularDynamicsLaunchIntent | undefined;
    if (guidedIntent?.schema_version === 'bms.md.launch-intent.v1' && guidedIntent.source_ref) {
        try { return parseMolecularDynamicsSourceRef(guidedIntent.source_ref, 'clone source'); } catch { return null; }
    }
    if (initialValues.source_ref) {
        try { return parseMolecularDynamicsSourceRef(initialValues.source_ref, 'clone source'); } catch { return null; }
    }
    const sourceCmRequestId = typeof initialValues.source_cm_request_id === 'string' ? initialValues.source_cm_request_id.trim() : '';
    const sourceCmCandidateId = typeof initialValues.source_cm_candidate_id === 'string' ? initialValues.source_cm_candidate_id.trim() : '';
    if (UUID_RE.test(sourceCmRequestId) && sourceCmCandidateId) {
        return { kind: 'cm_candidate', id: sourceCmRequestId, cm_candidate_id: sourceCmCandidateId };
    }
    const sourceDesignId = typeof initialValues.source_design_id === 'string' ? initialValues.source_design_id.trim() : '';
    if (UUID_RE.test(sourceDesignId)) return { kind: 'design', id: sourceDesignId };
    const sourceJobId = typeof initialValues.source_job_id === 'string' ? initialValues.source_job_id.trim() : '';
    if (UUID_RE.test(sourceJobId)) return { kind: 'prior_md_input', id: sourceJobId };
    return null;
};

export const buildMolecularDynamicsPredictionHandoff = (
    sequence: string,
    name: string,
): Record<string, unknown> => {
    const normalizedSequence = sequence.toUpperCase().replace(/\s+/g, '');
    const normalizedName = name.trim() || 'MD starting structure';
    if (!normalizedSequence || !/^[ACDEFGHIKLMNPQRSTVWY]+$/.test(normalizedSequence)) {
        throw new Error('A valid canonical protein sequence is required for Structure Prediction.');
    }
    const jobName = `${normalizedName} structure prediction`;
    return {
        name: jobName,
        job_name: jobName,
        sequence: normalizedSequence,
        sequence_name: normalizedName,
        md_return_template: 'molecular_dynamics',
    };
};

export const estimateMolecularDynamicsScope = (form: MolecularDynamicsForm) => {
    const timestep = finitePositive(form.timestepFs) ? form.timestepFs : 2;
    const productionStepsPerReplica = stepsFromNs(form.productionNs, timestep);
    const trajectoryIntervalSteps = Math.max(1, stepsFromPs(form.trajectoryIntervalPs, timestep));
    const trajectoryFramesPerReplica = Math.floor(productionStepsPerReplica / trajectoryIntervalSteps);
    return {
        aggregateSimulationNs: form.productionNs * form.replicas,
        productionStepsPerReplica,
        trajectoryFramesPerReplica,
        totalTrajectoryFrames: trajectoryFramesPerReplica * form.replicas,
    };
};
