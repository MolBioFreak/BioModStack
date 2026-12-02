import { useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent } from 'react';
import { ExecutionTargetPicker } from '../ExecutionTargetPicker';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';

import {
    cmApiError,
    cmSourceContentUrl,
    CANONICAL_CM_ANALYSIS_POLICY,
    compileCmRuntimePolicy,
    inspectCmFrustratometerSource,
    listCmSources,
    listCmSourcePage,
    getCmSource,
    listCmReusableRuns,
    registerCmRcsbSelection,
    registerCmRunArtifact,
    searchCmRcsb,
    registerCmSource,
    submitCmRequest,
    type CmBackendCoordinates,
    type CmBackend,
    type CmBioEmu2Contact,
    type CmBioEmu2MatmulPrecision,
    type CmBioEmu2Mode,
    type CmBioEmu2PhysicalityMode,
    type CmBioEmu2Precision,
    type CmBioEmu2PropagationMode,
    type CmBioEmu2SamplerPreset,
    type CmBioEmu2SamplingKind,
    type CmFeaturePolicy,
    type CmRcsbEntry,
    type CmRcsbSearchResponse,
    type CmRcsbSelection,
    type CmReusableRun,
    type CmSource,
    type CmSourceKind,
    type CmSubmitRequest,
    type CmOpenDDEControls,
    type CmTask,
} from './conformationalMappingApi';
import { CM_SCIENTIFIC_LIMIT } from './conformationalMappingSemantics';
import { completeCurrentLaunchContext } from '../../lib/api';
import { ModelDocumentationLinks } from '../ModelDocumentationLinks';
import { useModelIntegrationConfig, type ModelIntegrationLoader } from '../ModelIntegrationControl';
import { FrustratometerSettingsPanel } from '../frustratometer/FrustratometerSettingsPanel';
import {
    hydrateFrustratometerSettings,
    type FrustratometerMode,
    type FrustratometerSettings,
} from '../../lib/frustratometerApi';
import MolstarViewer from '../MolstarViewer';
import { HostedMsaControls } from '../HostedMsaControls';
import { hydrateHostedMsaSettings, type HostedMsaSettings } from '../../lib/msaPolicy';
import {
    BIOEMU2_CM_DEFAULT_LAG_TIME_NS,
    BIOEMU2_CM_DEFAULT_ORDERED_SEEDS,
    BIOEMU2_CM_DEFAULT_ROLLOUT_STEPS,
    BIOEMU2_CM_DEFAULT_SAMPLES_PER_SEED,
    BIOEMU2_CM_DEFAULT_SETTINGS,
    normalizeBioEmu2TemplateDraft,
    serializeConformationalMappingTemplateDraft,
} from '../jobSubmissionTemplateState';

interface Props {
    onBack?: () => void;
    initialValues?: Record<string, unknown>;
    onDraftChange?: (draft: Record<string, unknown>) => void;
    services?: {
        listSources?: typeof listCmSources;
        listSourcePage?: typeof listCmSourcePage;
        getSource?: typeof getCmSource;
        inspectFrustratometerSource?: typeof inspectCmFrustratometerSource;
        listReusableRuns?: typeof listCmReusableRuns;
        registerRunArtifact?: typeof registerCmRunArtifact;
        searchRcsb?: typeof searchCmRcsb;
        registerRcsb?: typeof registerCmRcsbSelection;
        registerSource?: typeof registerCmSource;
        submitRequest?: typeof submitCmRequest;
        loadFrustratometerIntegration?: ModelIntegrationLoader;
    };
}

interface LauncherState {
    name: string;
    notes: string;
    backend: CmBackend;
    snapshotId: string;
    sequenceId: string;
    checkpointId: string;
    configId: string;
    transferId: string;
    referenceIds: string[];
    importIds: string[];
    seeds: string;
    samples: number;
    featureMode: CmFeaturePolicy['mode'];
    proteinMsa: boolean;
    templates: boolean;
    rnaMsa: boolean;
    msaSettings: HostedMsaSettings;
    defaultRuntime: boolean;
    nCycle: number;
    nStep: number;
    openddeDtype: CmOpenDDEControls['dtype'];
    openddeKernelMode: CmOpenDDEControls['kernel_mode'];
    openddeLowMemory: boolean;
    openddeNumericMode: CmOpenDDEControls['numeric_mode'];
    openddeEnableTf32: boolean;
    openddeEnableCache: boolean;
    openddeEnableFusion: boolean;
    openddeDeterministic: boolean;
    openddeTriattKernel: CmOpenDDEControls['triatt_kernel'];
    openddeTrimulKernel: CmOpenDDEControls['trimul_kernel'];
    openddeCpSize: number;
    task: CmTask;
    runs: number;
    networks: number;
    outputCount: number | null;
    savedSteps: string;
    maxSteps: number;
    numRecycles: number;
    numDiffusionSteps: number;
    learningRate: number;
    gradientClip: number;
    skipMsa: boolean;
    computeConfidence: boolean;
    saveFullConfidence: boolean;
    computeEvaluation: boolean;
    stateComparisonMode: 'off' | 'pairwise' | 'reference';
    stateComparisonTargetId: string;
    referenceBackend: CmBackend;
    referenceOrderedSeed: number;
    referenceSampleIndex: number;
    referenceTask: CmTask;
    referenceId: string;
    referenceRunIndex: number;
    referenceSavedStep: number;
    referenceConfornetIndex: number;
    referenceStagedIndex: number;
    referenceSourceContentSha256: string;
    referenceStagedReceiptSha256: string;
    frustratometerEnabled: boolean;
    frustratometerMaxCandidates: number | null;
    frustratometerSelectionMode: 'evenly_spaced' | 'first_n';
    frustratometerExcludePhysicalityRejected: boolean;
    frustratometerSettings: FrustratometerSettings;
    bioemu2Mode: CmBioEmu2Mode;
    bioemu2SamplerPreset: CmBioEmu2SamplerPreset;
    bioemu2NumSteps: number;
    bioemu2BatchSize: number;
    bioemu2Precision: CmBioEmu2Precision;
    bioemu2MatmulPrecision: CmBioEmu2MatmulPrecision;
    bioemu2PhysicalityFilterMode: CmBioEmu2PhysicalityMode;
    bioemu2ComputePairwiseRmsd: boolean;
    bioemu2Contacts: BioEmu2ContactDraft[];
    bioemu2SamplingKind: CmBioEmu2SamplingKind;
    bioemu2PropagationMode: CmBioEmu2PropagationMode;
    bioemu2LagTimeNs: number;
    bioemu2RolloutSteps: number;
    bioemu2X0Ids: string[];
}

interface BioEmu2ContactDraft {
    id: string;
    chain_a: string;
    residue_a: string;
    chain_b: string;
    residue_b: string;
    max_distance_angstrom: string;
    min_distance_angstrom: string;
}

const enforceCmFrustratometerSettings = (
    raw: Partial<FrustratometerSettings> | Record<string, unknown> | null | undefined,
): FrustratometerSettings => {
    const hydrated = hydrateFrustratometerSettings(raw);
    const modes: FrustratometerMode[] = hydrated.modes.includes('singleresidue')
        ? hydrated.modes
        : ['singleresidue', ...hydrated.modes];
    return {
        ...hydrated,
        modes,
        singleresidue_scan: true,
    };
};

const DEFAULT_OUTPUT_COUNT = 5;

const DEFAULT_STATE: LauncherState = {
    name: 'Conformational mapping', notes: '', backend: 'protenix_v2_ensemble', snapshotId: '',
    sequenceId: '', checkpointId: '', configId: '', transferId: '', referenceIds: [], importIds: [],
    seeds: '101', samples: 5,
    featureMode: 'regenerate_mutated_protein_v1', proteinMsa: true, templates: false, rnaMsa: false,
    msaSettings: hydrateHostedMsaSettings(),
    defaultRuntime: true, nCycle: 10, nStep: 200,
    openddeDtype: 'bf16', openddeKernelMode: 'auto', openddeLowMemory: false, openddeNumericMode: 'default',
    openddeEnableTf32: true, openddeEnableCache: true, openddeEnableFusion: true, openddeDeterministic: false,
    openddeTriattKernel: 'auto', openddeTrimulKernel: 'auto', openddeCpSize: 1,
    task: 'diversity',
    runs: 2, networks: 2, outputCount: DEFAULT_OUTPUT_COUNT, savedSteps: '5,10,15,20', maxSteps: 20,
    numRecycles: 0, numDiffusionSteps: 200, learningRate: 0.001, gradientClip: 10,
    skipMsa: false, computeConfidence: true, saveFullConfidence: false, computeEvaluation: true,
    stateComparisonMode: 'off', stateComparisonTargetId: '', referenceBackend: 'protenix_v2_ensemble',
    referenceOrderedSeed: 101, referenceSampleIndex: 0, referenceTask: 'diversity', referenceId: '',
    referenceRunIndex: 0, referenceSavedStep: 0, referenceConfornetIndex: 0, referenceStagedIndex: 0,
    referenceSourceContentSha256: '', referenceStagedReceiptSha256: '',
    frustratometerEnabled: false,
    frustratometerMaxCandidates: null,
    frustratometerSelectionMode: 'evenly_spaced',
    frustratometerExcludePhysicalityRejected: false,
    frustratometerSettings: enforceCmFrustratometerSettings(undefined),
    bioemu2Mode: BIOEMU2_CM_DEFAULT_SETTINGS.mode,
    bioemu2SamplerPreset: BIOEMU2_CM_DEFAULT_SETTINGS.sampler_preset,
    bioemu2NumSteps: BIOEMU2_CM_DEFAULT_SETTINGS.num_steps,
    bioemu2BatchSize: BIOEMU2_CM_DEFAULT_SETTINGS.batch_size,
    bioemu2Precision: BIOEMU2_CM_DEFAULT_SETTINGS.precision,
    bioemu2MatmulPrecision: BIOEMU2_CM_DEFAULT_SETTINGS.matmul_precision,
    bioemu2PhysicalityFilterMode: BIOEMU2_CM_DEFAULT_SETTINGS.physicality_filter_mode,
    bioemu2ComputePairwiseRmsd: BIOEMU2_CM_DEFAULT_SETTINGS.compute_pairwise_rmsd,
    bioemu2Contacts: [],
    bioemu2SamplingKind: 'equilibrium',
    bioemu2PropagationMode: 'endpoints',
    bioemu2LagTimeNs: BIOEMU2_CM_DEFAULT_LAG_TIME_NS,
    bioemu2RolloutSteps: BIOEMU2_CM_DEFAULT_ROLLOUT_STEPS,
    bioemu2X0Ids: [],
};

const CM_BACKENDS: readonly CmBackend[] = ['protenix_v2_ensemble', 'opendde_v2_ensemble', 'bioemu2_ensemble', 'confornets', 'external_import'];
const DEFAULT_BIOEMU2_SEEDS = BIOEMU2_CM_DEFAULT_ORDERED_SEEDS.join(',');
const DEFAULT_BIOEMU2_SAMPLES = BIOEMU2_CM_DEFAULT_SAMPLES_PER_SEED;
const BIOEMU2_CHAIN_ID_RE = /^[A-Za-z0-9_.-]{1,16}$/;
const BIOEMU2_MODES: readonly CmBioEmu2Mode[] = ['equilibrium', 'structure'];
const BIOEMU2_SAMPLING_KINDS: readonly CmBioEmu2SamplingKind[] = ['equilibrium', 'propagation'];
const BIOEMU2_PROPAGATION_MODES: readonly CmBioEmu2PropagationMode[] = ['endpoints', 'rollout'];
const BIOEMU2_SAMPLER_PRESETS: readonly CmBioEmu2SamplerPreset[] = ['default', 'physicality'];
const BIOEMU2_PRECISIONS: readonly CmBioEmu2Precision[] = ['bf16-mixed', '32-true'];
const BIOEMU2_MATMUL_PRECISIONS: readonly CmBioEmu2MatmulPrecision[] = ['high', 'highest', 'medium'];
const BIOEMU2_PHYSICALITY_MODES: readonly CmBioEmu2PhysicalityMode[] = [
    'high_quality',
    'high_quality_per_residue',
    'no_violations',
    'no_filter',
];

const toBioEmu2ContactDrafts = (raw: unknown): BioEmu2ContactDraft[] => {
    if (!Array.isArray(raw)) return [];
    return raw.flatMap((entry, idx) => {
        if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return [];
        const item = entry as Record<string, unknown>;
        const minRaw = item.min_distance_angstrom;
        return [{
            id: typeof item.id === 'string' && item.id ? item.id : `contact-${idx + 1}`,
            chain_a: item.chain_a == null ? '' : String(item.chain_a),
            residue_a: item.residue_a == null ? '' : String(item.residue_a),
            chain_b: item.chain_b == null ? '' : String(item.chain_b),
            residue_b: item.residue_b == null ? '' : String(item.residue_b),
            max_distance_angstrom: item.max_distance_angstrom == null ? '' : String(item.max_distance_angstrom),
            min_distance_angstrom: minRaw == null || minRaw === '' || minRaw === 0 || minRaw === '0' ? '' : String(minRaw),
        }];
    });
};

const parseBioEmu2Contacts = (drafts: BioEmu2ContactDraft[]): { contacts: CmBioEmu2Contact[]; errors: string[] } => {
    const contacts: CmBioEmu2Contact[] = [];
    const errors: string[] = [];
    if (drafts.length > 512) {
        errors.push('BioEmu2 contact conditioning cannot exceed 512 constraints.');
    }
    drafts.forEach((row, idx) => {
        const label = `Contact ${idx + 1}`;
        const chainA = row.chain_a.trim();
        const chainB = row.chain_b.trim();
        if (!BIOEMU2_CHAIN_ID_RE.test(chainA) || !BIOEMU2_CHAIN_ID_RE.test(chainB)) {
            errors.push(`${label} requires valid chain_a and chain_b identifiers.`);
            return;
        }
        const resAStr = row.residue_a.trim();
        const resBStr = row.residue_b.trim();
        const resA = /^[0-9]+$/.test(resAStr) ? Number(resAStr) : Number.NaN;
        const resB = /^[0-9]+$/.test(resBStr) ? Number(resBStr) : Number.NaN;
        if (!Number.isInteger(resA) || resA < 1 || !Number.isInteger(resB) || resB < 1) {
            errors.push(`${label} requires positive integer residue_a and residue_b.`);
            return;
        }
        const maxStr = row.max_distance_angstrom.trim();
        const maxD = maxStr === '' ? Number.NaN : Number(maxStr);
        if (!Number.isFinite(maxD) || maxD <= 0 || maxD > 200) {
            errors.push(`${label} max distance must be a number in (0, 200] Å.`);
            return;
        }
        const minStr = row.min_distance_angstrom.trim();
        const entry: CmBioEmu2Contact = {
            chain_a: chainA,
            residue_a: resA,
            chain_b: chainB,
            residue_b: resB,
            max_distance_angstrom: maxD,
        };
        if (minStr !== '') {
            const minD = Number(minStr);
            if (!Number.isFinite(minD) || minD < 0 || minD >= maxD) {
                errors.push(`${label} min distance must be in [0, max distance).`);
                return;
            }
            if (minD > 0) {
                entry.min_distance_angstrom = minD;
            }
        }
        contacts.push(entry);
    });
    return { contacts, errors };
};

const STATE_KEY = 'bms.conformational-mapping.launcher.v1';

const SOURCE_KINDS: Array<{ value: CmSourceKind; label: string; accept: string }> = [
    { value: 'complex_snapshot', label: 'Complete-complex snapshot JSON', accept: '.json,application/json' },
    { value: 'structure_upload', label: 'Protein mmCIF upload', accept: '.cif,.mmcif' },
    { value: 'structure_artifact', label: 'Protein mmCIF artifact', accept: '.cif,.mmcif' },
    { value: 'protein_sequence', label: 'Protein sequence', accept: '.txt,.fa,.fasta,text/plain' },
    { value: 'confornets_config', label: 'ConforNets config', accept: '.json,.yaml,.yml' },
    { value: 'confornets_state', label: 'ConforNets transfer state', accept: '.pt,.pth,.ckpt' },
];
type SourceTab = 'upload' | 'runs' | 'rcsb' | 'cached';
const SOURCE_TABS: Array<{ value: SourceTab; label: string }> = [
    { value: 'upload', label: 'Upload' },
    { value: 'runs', label: 'Your Runs' },

    { value: 'rcsb', label: 'RCSB' },
    { value: 'cached', label: 'Cached' },
];

const asObject = (value: unknown): Record<string, unknown> | null =>
    value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null;
const asStringArray = (value: unknown): string[] => Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : [];
const finite = (value: unknown, fallback: number): number => typeof value === 'number' && Number.isFinite(value) ? value : fallback;
const hydrateState = (values?: Record<string, unknown>): LauncherState => {
    let stored: Record<string, unknown> = {};
    try { stored = asObject(JSON.parse(sessionStorage.getItem(STATE_KEY) || '{}')) || {}; } catch { stored = {}; }
    // Session state wins over card defaults so every control survives launcher
    // navigation. Explicit clone/template loads clear this key before mounting.
    const projectRequest = asObject(values?.request) || {};
    const merged = { ...(values || {}), ...projectRequest, ...stored };
    const editableState = Object.fromEntries(
        Object.entries(merged).filter(([key]) => key !== 'analysis'
            && key !== 'analysis_policy'
            && key !== 'frustratometerSelectionSourceId'
            && key !== 'frustratometer_requiredness'
            && key !== 'frustratometer_selection'
            && key !== 'frustratometer_settings'
            && key !== 'bioemu2'
            && key !== 'opendde'),
    );
    const confornets = asObject(merged.confornets) || {};
    const opendde = asObject(merged.opendde) || {};
    const rawBioemu2 = asObject(merged.bioemu2);
    const bioemu2 = normalizeBioEmu2TemplateDraft(rawBioemu2);
    const feature = asObject(merged.feature_policy) || {};
    const runtime = asObject(merged.runtime_policy) || {};
    const comparison = asObject(merged.state_landscape_comparison) || {};
    const reference = asObject(comparison.reference_backend_coordinates) || {};
    const orderedSeeds = Array.isArray(merged.ordered_seeds) ? merged.ordered_seeds.join(',') : merged.seeds;
    const savedSteps = Array.isArray(confornets.saved_steps) ? confornets.saved_steps.join(',') : merged.savedSteps;
    const backend = CM_BACKENDS.includes(String(merged.backend) as CmBackend)
        ? merged.backend as CmBackend
        : DEFAULT_STATE.backend;
    const defaultSeedsForBackend = backend === 'bioemu2_ensemble' ? DEFAULT_BIOEMU2_SEEDS : DEFAULT_STATE.seeds;
    const defaultSamplesForBackend = backend === 'bioemu2_ensemble' ? DEFAULT_BIOEMU2_SAMPLES : DEFAULT_STATE.samples;
    const hydratedSeeds = typeof orderedSeeds === 'string' ? orderedSeeds : defaultSeedsForBackend;
    const firstSeed = hydratedSeeds.split(',')[0].trim();
    const comparisonMode = comparison.mode === 'pairwise' || comparison.mode === 'reference'
        ? comparison.mode : (merged.stateComparisonMode === 'pairwise' || merged.stateComparisonMode === 'reference'
            ? merged.stateComparisonMode : DEFAULT_STATE.stateComparisonMode);
    const referenceBackend = CM_BACKENDS.includes(String(reference.backend) as CmBackend)
        ? reference.backend as CmBackend : backend;
    const bioemu2Mode = BIOEMU2_MODES.includes(stored.bioemu2Mode as CmBioEmu2Mode)
        ? stored.bioemu2Mode as CmBioEmu2Mode
        : rawBioemu2 && BIOEMU2_MODES.includes(rawBioemu2.mode as CmBioEmu2Mode)
            ? bioemu2.mode
            : BIOEMU2_MODES.includes(merged.bioemu2Mode as CmBioEmu2Mode)
                ? merged.bioemu2Mode as CmBioEmu2Mode
                : bioemu2.mode;
    const bioemu2SamplerPreset = BIOEMU2_SAMPLER_PRESETS.includes(stored.bioemu2SamplerPreset as CmBioEmu2SamplerPreset)
        ? stored.bioemu2SamplerPreset as CmBioEmu2SamplerPreset
        : rawBioemu2 && BIOEMU2_SAMPLER_PRESETS.includes(rawBioemu2.sampler_preset as CmBioEmu2SamplerPreset)
            ? bioemu2.sampler_preset
            : BIOEMU2_SAMPLER_PRESETS.includes(merged.bioemu2SamplerPreset as CmBioEmu2SamplerPreset)
                ? merged.bioemu2SamplerPreset as CmBioEmu2SamplerPreset
                : bioemu2.sampler_preset;
    const bioemu2NumSteps = finite(
        stored.bioemu2NumSteps ?? (rawBioemu2 ? rawBioemu2.num_steps : undefined) ?? merged.bioemu2NumSteps,
        bioemu2.num_steps,
    );
    const bioemu2BatchSize = finite(
        stored.bioemu2BatchSize ?? (rawBioemu2 ? rawBioemu2.batch_size : undefined) ?? merged.bioemu2BatchSize,
        bioemu2.batch_size,
    );
    const bioemu2Precision = BIOEMU2_PRECISIONS.includes(stored.bioemu2Precision as CmBioEmu2Precision)
        ? stored.bioemu2Precision as CmBioEmu2Precision
        : rawBioemu2 && BIOEMU2_PRECISIONS.includes(rawBioemu2.precision as CmBioEmu2Precision)
            ? bioemu2.precision
            : BIOEMU2_PRECISIONS.includes(merged.bioemu2Precision as CmBioEmu2Precision)
                ? merged.bioemu2Precision as CmBioEmu2Precision
                : bioemu2.precision;
    const bioemu2MatmulPrecision = BIOEMU2_MATMUL_PRECISIONS.includes(stored.bioemu2MatmulPrecision as CmBioEmu2MatmulPrecision)
        ? stored.bioemu2MatmulPrecision as CmBioEmu2MatmulPrecision
        : rawBioemu2 && BIOEMU2_MATMUL_PRECISIONS.includes(rawBioemu2.matmul_precision as CmBioEmu2MatmulPrecision)
            ? bioemu2.matmul_precision
            : BIOEMU2_MATMUL_PRECISIONS.includes(merged.bioemu2MatmulPrecision as CmBioEmu2MatmulPrecision)
                ? merged.bioemu2MatmulPrecision as CmBioEmu2MatmulPrecision
                : bioemu2.matmul_precision;
    const bioemu2PhysicalityFilterMode = BIOEMU2_PHYSICALITY_MODES.includes(stored.bioemu2PhysicalityFilterMode as CmBioEmu2PhysicalityMode)
        ? stored.bioemu2PhysicalityFilterMode as CmBioEmu2PhysicalityMode
        : rawBioemu2 && BIOEMU2_PHYSICALITY_MODES.includes(rawBioemu2.physicality_filter_mode as CmBioEmu2PhysicalityMode)
            ? bioemu2.physicality_filter_mode
            : BIOEMU2_PHYSICALITY_MODES.includes(merged.bioemu2PhysicalityFilterMode as CmBioEmu2PhysicalityMode)
                ? merged.bioemu2PhysicalityFilterMode as CmBioEmu2PhysicalityMode
                : bioemu2.physicality_filter_mode;
    const bioemu2ComputePairwiseRmsd = typeof stored.bioemu2ComputePairwiseRmsd === 'boolean'
        ? stored.bioemu2ComputePairwiseRmsd
        : rawBioemu2 && typeof rawBioemu2.compute_pairwise_rmsd === 'boolean'
            ? rawBioemu2.compute_pairwise_rmsd
            : typeof merged.bioemu2ComputePairwiseRmsd === 'boolean'
                ? merged.bioemu2ComputePairwiseRmsd
                : bioemu2.compute_pairwise_rmsd;
    const bioemu2Contacts = Array.isArray(stored.bioemu2Contacts)
        ? toBioEmu2ContactDrafts(stored.bioemu2Contacts)
        : rawBioemu2 && Array.isArray(rawBioemu2.contacts)
            ? toBioEmu2ContactDrafts(bioemu2.contacts)
            : Array.isArray(merged.bioemu2Contacts)
                ? toBioEmu2ContactDrafts(merged.bioemu2Contacts)
                : [];
    const rawBioemu2Propagation = asObject(rawBioemu2?.propagation);
    const bioemu2SamplingKind: CmBioEmu2SamplingKind = BIOEMU2_SAMPLING_KINDS.includes(stored.bioemu2SamplingKind as CmBioEmu2SamplingKind)
        ? stored.bioemu2SamplingKind as CmBioEmu2SamplingKind
        : rawBioemu2 && BIOEMU2_SAMPLING_KINDS.includes(rawBioemu2.sampling_kind as CmBioEmu2SamplingKind)
            ? rawBioemu2.sampling_kind as CmBioEmu2SamplingKind
            : BIOEMU2_SAMPLING_KINDS.includes(merged.bioemu2SamplingKind as CmBioEmu2SamplingKind)
                ? merged.bioemu2SamplingKind as CmBioEmu2SamplingKind
                : (bioemu2.sampling_kind ?? 'equilibrium');
    const resolvedBioemu2Mode: CmBioEmu2Mode = bioemu2SamplingKind === 'propagation' ? 'equilibrium' : bioemu2Mode;
    const bioemu2PropagationMode: CmBioEmu2PropagationMode = BIOEMU2_PROPAGATION_MODES.includes(stored.bioemu2PropagationMode as CmBioEmu2PropagationMode)
        ? stored.bioemu2PropagationMode as CmBioEmu2PropagationMode
        : rawBioemu2Propagation && BIOEMU2_PROPAGATION_MODES.includes(rawBioemu2Propagation.propagation_mode as CmBioEmu2PropagationMode)
            ? rawBioemu2Propagation.propagation_mode as CmBioEmu2PropagationMode
            : BIOEMU2_PROPAGATION_MODES.includes(merged.bioemu2PropagationMode as CmBioEmu2PropagationMode)
                ? merged.bioemu2PropagationMode as CmBioEmu2PropagationMode
                : (bioemu2.propagation?.propagation_mode ?? 'endpoints');
    const bioemu2LagTimeNs = finite(
        stored.bioemu2LagTimeNs ?? rawBioemu2Propagation?.lag_time_ns ?? merged.bioemu2LagTimeNs,
        bioemu2.propagation?.lag_time_ns ?? BIOEMU2_CM_DEFAULT_LAG_TIME_NS,
    );
    const bioemu2RolloutSteps = finite(
        stored.bioemu2RolloutSteps
            ?? (rawBioemu2Propagation?.propagation_mode === 'rollout' ? rawBioemu2Propagation.rollout_steps : undefined)
            ?? merged.bioemu2RolloutSteps,
        bioemu2.propagation?.propagation_mode === 'rollout'
            ? bioemu2.propagation.rollout_steps
            : BIOEMU2_CM_DEFAULT_ROLLOUT_STEPS,
    );
    const bioemu2X0Ids = asStringArray(
        stored.bioemu2X0Ids
        || merged.registered_x0_artifact_ids
        || merged.bioemu2X0Ids,
    ).slice(0, 64);
    const snapshotId = String(merged.registered_snapshot_id || merged.snapshotId || '');
    const sequenceId = String(merged.registered_sequence_id || merged.sequenceId || '');
    const importIds = asStringArray(
        merged.registered_artifact_ids
        || (typeof merged.registered_artifact_id === 'string' ? [merged.registered_artifact_id] : undefined)
        || merged.importIds,
    ).slice(0, 1);
    const frustratometerSelection = asObject(merged.frustratometer_selection);
    const hasSavedFrustratometerSettings = asObject(values?.frustratometer_settings) !== null
        || asObject(projectRequest.frustratometer_settings) !== null;
    const hasSavedStateComparison = comparison.mode === 'pairwise' || comparison.mode === 'reference';
    const frustratometerEnabled = typeof stored.frustratometerEnabled === 'boolean'
        ? stored.frustratometerEnabled
        : merged.frustratometer_requiredness === 'disabled'
            ? false
            : (merged.frustratometer_requiredness === 'required' || merged.frustratometer_requiredness === 'optional')
                ? true
                : typeof merged.frustratometerEnabled === 'boolean'
                    ? merged.frustratometerEnabled
                    : (hasSavedFrustratometerSettings || frustratometerSelection !== null || hasSavedStateComparison);
    const rawMaxCandidates = Object.prototype.hasOwnProperty.call(stored, 'frustratometerMaxCandidates')
        ? stored.frustratometerMaxCandidates
        : frustratometerSelection && Object.prototype.hasOwnProperty.call(frustratometerSelection, 'max_candidates')
            ? frustratometerSelection.max_candidates
            : merged.frustratometerMaxCandidates;
    const frustratometerMaxCandidates = rawMaxCandidates === null || rawMaxCandidates === undefined || rawMaxCandidates === ''
        ? null
        : (typeof rawMaxCandidates === 'number' && Number.isFinite(rawMaxCandidates) ? rawMaxCandidates : null);
    const rawSelectionMode = stored.frustratometerSelectionMode
        ?? frustratometerSelection?.selection_mode
        ?? merged.frustratometerSelectionMode;
    const frustratometerSelectionMode: 'evenly_spaced' | 'first_n' = rawSelectionMode === 'first_n'
        ? 'first_n'
        : 'evenly_spaced';
    const frustratometerExcludePhysicalityRejected = typeof stored.frustratometerExcludePhysicalityRejected === 'boolean'
        ? stored.frustratometerExcludePhysicalityRejected
        : typeof frustratometerSelection?.exclude_physicality_rejected === 'boolean'
            ? frustratometerSelection.exclude_physicality_rejected
            : typeof merged.frustratometerExcludePhysicalityRejected === 'boolean'
                ? merged.frustratometerExcludePhysicalityRejected
                : false;
    const frustratometerSettings = enforceCmFrustratometerSettings(
        (merged.frustratometer_settings ?? merged.frustratometerSettings) as Partial<FrustratometerSettings> | Record<string, unknown> | undefined,
    );
    return {
        ...DEFAULT_STATE,
        ...editableState,
        name: typeof merged.name === 'string' ? merged.name : DEFAULT_STATE.name,
        notes: typeof merged.notes === 'string' ? merged.notes : DEFAULT_STATE.notes,
        backend,
        snapshotId,
        sequenceId,
        checkpointId: String(merged.registered_checkpoint_id || merged.checkpointId || ''),
        configId: String(merged.registered_config_id || merged.configId || ''),
        transferId: String(merged.registered_transfer_id || merged.transferId || ''),
        referenceIds: asStringArray(merged.registered_reference_ids || merged.referenceIds),
        importIds,

        seeds: backend === 'confornets' && /^-?\d+$/.test(firstSeed) ? firstSeed : hydratedSeeds,
        samples: finite(merged.samples_per_seed ?? merged.samples, defaultSamplesForBackend),
        featureMode: (feature.mode || merged.featureMode || DEFAULT_STATE.featureMode) as CmFeaturePolicy['mode'],
        proteinMsa: typeof feature.protein_msa_enabled === 'boolean' ? feature.protein_msa_enabled : Boolean(merged.proteinMsa ?? DEFAULT_STATE.proteinMsa),
        templates: typeof feature.templates_enabled === 'boolean' ? feature.templates_enabled : Boolean(merged.templates ?? DEFAULT_STATE.templates),
        rnaMsa: typeof feature.rna_msa_enabled === 'boolean' ? feature.rna_msa_enabled : Boolean(merged.rnaMsa ?? DEFAULT_STATE.rnaMsa),
        msaSettings: hydrateHostedMsaSettings((asObject(merged.msaSettings) || asObject(feature.msa_settings) || {}) as Partial<HostedMsaSettings>),
        defaultRuntime: typeof runtime.use_default_params === 'boolean' ? runtime.use_default_params : Boolean(merged.defaultRuntime ?? true),
        nCycle: finite(runtime.n_cycle ?? merged.nCycle, DEFAULT_STATE.nCycle),
        nStep: finite(runtime.n_step ?? merged.nStep, DEFAULT_STATE.nStep),
        openddeDtype: (opendde.dtype === 'fp32' || merged.openddeDtype === 'fp32') ? 'fp32' : 'bf16',
        openddeKernelMode: (['auto', '1', '0'].includes(String(opendde.kernel_mode ?? merged.openddeKernelMode)) ? String(opendde.kernel_mode ?? merged.openddeKernelMode) : 'auto') as CmOpenDDEControls['kernel_mode'],
        openddeLowMemory: Boolean(opendde.low_memory ?? merged.openddeLowMemory ?? false),
        openddeNumericMode: (opendde.numeric_mode === 'compat' || merged.openddeNumericMode === 'compat') ? 'compat' : 'default',
        openddeEnableTf32: Boolean(opendde.enable_tf32 ?? merged.openddeEnableTf32 ?? true),
        openddeEnableCache: Boolean(opendde.enable_cache ?? merged.openddeEnableCache ?? true),
        openddeEnableFusion: Boolean(opendde.enable_fusion ?? merged.openddeEnableFusion ?? true),
        openddeDeterministic: Boolean(opendde.deterministic ?? merged.openddeDeterministic ?? false),
        openddeTriattKernel: (['auto', 'cuequivariance', 'torch'].includes(String(opendde.triatt_kernel ?? merged.openddeTriattKernel)) ? String(opendde.triatt_kernel ?? merged.openddeTriattKernel) : 'auto') as CmOpenDDEControls['triatt_kernel'],
        openddeTrimulKernel: (['auto', 'cuequivariance', 'torch'].includes(String(opendde.trimul_kernel ?? merged.openddeTrimulKernel)) ? String(opendde.trimul_kernel ?? merged.openddeTrimulKernel) : 'auto') as CmOpenDDEControls['trimul_kernel'],
        openddeCpSize: finite(opendde.cp_size ?? merged.openddeCpSize, 1),
        task: (confornets.task || merged.task || DEFAULT_STATE.task) as CmTask,

        runs: finite(confornets.runs ?? merged.runs, DEFAULT_STATE.runs),
        networks: finite(confornets.confornet_count ?? merged.networks, DEFAULT_STATE.networks),
        outputCount: Object.prototype.hasOwnProperty.call(confornets, 'output_count')
            ? finite(confornets.output_count, DEFAULT_OUTPUT_COUNT)
            : Object.prototype.hasOwnProperty.call(merged, 'outputCount')
                ? merged.outputCount === null ? null : finite(merged.outputCount, DEFAULT_OUTPUT_COUNT)
                : backend === 'confornets' ? null : DEFAULT_STATE.outputCount,
        savedSteps: typeof savedSteps === 'string' ? savedSteps : DEFAULT_STATE.savedSteps,
        maxSteps: finite(confornets.max_steps ?? merged.maxSteps, DEFAULT_STATE.maxSteps),
        numRecycles: finite(confornets.num_recycles ?? merged.numRecycles, DEFAULT_STATE.numRecycles),
        numDiffusionSteps: finite(confornets.num_diffusion_steps ?? merged.numDiffusionSteps, DEFAULT_STATE.numDiffusionSteps),
        learningRate: finite(confornets.learning_rate ?? merged.learningRate, DEFAULT_STATE.learningRate),
        gradientClip: finite(confornets.gradient_clip ?? merged.gradientClip, DEFAULT_STATE.gradientClip),
        skipMsa: Boolean(confornets.skip_msa ?? merged.skipMsa ?? DEFAULT_STATE.skipMsa),
        computeConfidence: Boolean(confornets.compute_confidence ?? merged.computeConfidence ?? DEFAULT_STATE.computeConfidence),
        saveFullConfidence: Boolean(confornets.save_full_confidence ?? merged.saveFullConfidence ?? DEFAULT_STATE.saveFullConfidence),
        computeEvaluation: Boolean(confornets.compute_evaluation ?? merged.computeEvaluation ?? DEFAULT_STATE.computeEvaluation),
        stateComparisonMode: frustratometerEnabled ? comparisonMode : 'off',
        stateComparisonTargetId: String(comparison.target_id || merged.stateComparisonTargetId || ''),
        referenceBackend,
        referenceOrderedSeed: finite(reference.ordered_seed ?? merged.referenceOrderedSeed, backend === 'bioemu2_ensemble' ? 42 : DEFAULT_STATE.referenceOrderedSeed),
        referenceSampleIndex: finite(reference.sample_index ?? merged.referenceSampleIndex, DEFAULT_STATE.referenceSampleIndex),
        referenceTask: (reference.task || merged.referenceTask || DEFAULT_STATE.referenceTask) as CmTask,
        referenceId: String(reference.reference_id || merged.referenceId || ''),
        referenceRunIndex: finite(reference.run_index ?? merged.referenceRunIndex, DEFAULT_STATE.referenceRunIndex),
        referenceSavedStep: finite(reference.saved_step ?? merged.referenceSavedStep, DEFAULT_STATE.referenceSavedStep),
        referenceConfornetIndex: finite(reference.confornet_index ?? merged.referenceConfornetIndex, DEFAULT_STATE.referenceConfornetIndex),
        referenceStagedIndex: finite(reference.staged_index ?? merged.referenceStagedIndex, DEFAULT_STATE.referenceStagedIndex),
        referenceSourceContentSha256: String(reference.source_content_sha256 || merged.referenceSourceContentSha256 || ''),
        referenceStagedReceiptSha256: String(reference.staged_receipt_sha256 || merged.referenceStagedReceiptSha256 || ''),
        frustratometerEnabled,
        frustratometerMaxCandidates,
        frustratometerSelectionMode,
        frustratometerExcludePhysicalityRejected,
        frustratometerSettings,
        bioemu2Mode: resolvedBioemu2Mode,
        bioemu2SamplerPreset,
        bioemu2NumSteps,
        bioemu2BatchSize,
        bioemu2Precision,
        bioemu2MatmulPrecision,
        bioemu2PhysicalityFilterMode,
        bioemu2ComputePairwiseRmsd,
        bioemu2Contacts,
        bioemu2SamplingKind,
        bioemu2PropagationMode,
        bioemu2LagTimeNs,
        bioemu2RolloutSteps,
        bioemu2X0Ids,
    };
};

const sourceLabel = (source: CmSource): string => {
    return `${source.source_id} · ${(source.bytes / 1024).toFixed(1)} KiB · ${source.sha256.slice(0, 12)}`;
};

const x0SourceOptionLabel = (source: CmSource): string => {
    const receiptPayload = asObject(source.authority_receipt?.payload);
    const candidateId = typeof receiptPayload?.candidate_id === 'string' && receiptPayload.candidate_id.trim()
        ? receiptPayload.candidate_id.trim()
        : null;
    const origin = source.source_kind === 'structure_artifact'
        ? (candidateId ? `prior CM candidate ${candidateId}` : 'prior run artifact')
        : 'uploaded mmCIF';
    return `${sourceLabel(source)} · ${origin}`;
};

const metadataText = (value: unknown): string => {
    if (Array.isArray(value)) return value.map((item) => metadataText(item)).join(', ');
    if (value == null || value === '') return '—';
    if (typeof value === 'object') return JSON.stringify(value);
    return String(value);
};

type CmSourceIdentityContext = {
    provider: unknown;
    accession: unknown;
    run: unknown;
    model: unknown;
    sample: unknown;
    chains: unknown;
    entities: unknown;
    coordinate: unknown;
};

const sourceIdentityContext = (source: CmSource): CmSourceIdentityContext | null => {
    const receipt = source.authority_receipt;
    if (!receipt
        || receipt.schema_name !== 'cm_source_authority_receipt'
        || receipt.schema_version !== 1
        || receipt.source_id !== source.source_id
        || receipt.source_kind !== source.source_kind
        || receipt.content_sha256 !== source.sha256
        || !/^[0-9a-f]{64}$/.test(receipt.content_sha256)
        || !/^[0-9a-f]{64}$/.test(receipt.receipt_sha256)) return null;
    const payload = asObject(receipt.payload);
    if (!payload) return null;
    const selection = asObject(payload.selection);
    if (receipt.authority_kind === 'rcsb_download') {
        if (source.source_kind !== 'structure_upload'
            || payload.provider !== 'RCSB'
            || typeof payload.accession !== 'string'
            || !/^[A-Z0-9]{4}$/.test(payload.accession)
            || !selection
            || selection.accession !== payload.accession) return null;
    }
    const scopes = selection ? [selection, payload] : [payload];
    const pick = (...keys: string[]): unknown => {
        for (const scope of scopes) {
            for (const key of keys) {
                if (scope[key] != null && scope[key] !== '') return scope[key];
            }
        }
        return undefined;
    };
    return {
        provider: pick('provider'),
        accession: pick('accession'),
        run: pick('request_id', 'run_id', 'job_id'),
        model: pick('model_id', 'model_ids'),
        sample: pick('sample_id', 'sample_ids'),
        chains: pick('chain_ids', 'chain_id'),
        entities: pick('entity_ids', 'entity_id'),
        coordinate: pick('backend_coordinates'),
    };
};

const sourceCardAuthority = (source: CmSource): string => {
    const identity = sourceIdentityContext(source);
    const receipt = source.authority_receipt;
    if (source.summary) return `${sourceLabel(source)} · select to read exact authority`;
    if (!identity || !receipt) return 'Authority unavailable';
    const receiptParts = [
        identity.provider && `provider ${metadataText(identity.provider)}`,
        identity.accession && `accession ${metadataText(identity.accession)}`,
        identity.run && `run ${metadataText(identity.run)}`,
    ].filter(Boolean);
    return [
        ...receiptParts,
        `receipt ${receipt.receipt_sha256.slice(0, 12)}`,
        `registered ${source.created_at || 'time unavailable'}`,
        'available',
    ].filter(Boolean).join(' · ');
};

const identityStringArray = (value: unknown): string[] => {
    if (typeof value === 'string' && value.length > 0) return [value];
    return asStringArray(value).filter((item) => item.length > 0);
};

const integerList = (value: string): number[] | null => {
    const parts = value.split(',').map((item) => item.trim());
    if (!parts.length || parts.some((item) => !/^-?\d+$/.test(item))) return null;
    return parts.map(Number);
};

const cmCoordinateCardinality = (input: {
    backend: CmBackend;
    task: CmTask;
    targetCount: number;
    seedCount: number;
    samples: number;
    referenceCount: number;
    runs: number;
    savedStepCount: number;
    networkCount: number;
    importCount: number;
    bioemu2SamplingKind?: CmBioEmu2SamplingKind;
    bioemu2PropagationMode?: CmBioEmu2PropagationMode;
    bioemu2X0Count?: number;
    bioemu2RolloutSteps?: number;
}): number => {
    if (input.backend === 'bioemu2_ensemble' && input.bioemu2SamplingKind === 'propagation') {
        const x0Count = input.bioemu2X0Count ?? 0;
        if (input.targetCount < 1 || x0Count < 1) return 0;
        const stepsMultiplier = input.bioemu2PropagationMode === 'rollout'
            ? Math.max(0, (input.bioemu2RolloutSteps ?? 0) + 1)
            : 1;
        return x0Count * input.seedCount * input.samples * stepsMultiplier;
    }
    if (input.backend === 'protenix_v2_ensemble' || input.backend === 'opendde_v2_ensemble' || input.backend === 'bioemu2_ensemble') {
        return input.targetCount * input.seedCount * input.samples;
    }
    if (input.backend === 'external_import') {
        return input.importCount;
    }

    // Keep this expansion aligned with the backend request builder. MSE uses
    // one coordinate per selected reference; diversity expands saved steps
    // and networks; transfer is one run, one step, and one network.
    const references = input.task === 'mse' ? Math.max(input.referenceCount, 0) : 1;
    const runs = input.task === 'transfer' ? 1 : input.runs;
    const savedSteps = input.task === 'diversity' ? input.savedStepCount : 1;
    const networks = input.task === 'diversity' ? input.networkCount : 1;
    return references * runs * savedSteps * networks * input.samples;
};

const inputClass = 'w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-orange-400 disabled:cursor-not-allowed disabled:opacity-50';
const checkClass = 'h-4 w-4 rounded border-slate-600 bg-slate-950 text-orange-500 focus:ring-orange-500';

export function ConformationalMappingLauncher({ onBack, initialValues, onDraftChange, services }: Props) {
    const navigate = useNavigate();
    const queryClient = useQueryClient();
    const [form, setForm] = useState<LauncherState>(() => hydrateState(initialValues));
    const [frustratometerSelectionSourceId, setFrustratometerSelectionSourceId] = useState('');
    const frustratometerIntegrationQuery = useModelIntegrationConfig(
        'pytorch_frustratometer', services?.loadFrustratometerIntegration,
    );
    const configuredFrustratometerWorkflow = frustratometerIntegrationQuery.data?.workflows?.conformational_mapping;
    const frustratometerConfigurationReady = Boolean(
        !frustratometerIntegrationQuery.isPending
        && !frustratometerIntegrationQuery.isFetching
        && !frustratometerIntegrationQuery.isError
        && configuredFrustratometerWorkflow,
    );
    const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID());
    const [activeSourceTab, setActiveSourceTab] = useState<SourceTab>('upload');
    const [sourceKind, setSourceKind] = useState<CmSourceKind>('complex_snapshot');
    const [sourceFile, setSourceFile] = useState<File | null>(null);
    const [localPreviewUrl, setLocalPreviewUrl] = useState<string | null>(null);
    const [sourceTargetId, setSourceTargetId] = useState('');
    const [sourceState, setSourceState] = useState('reference');
    const [transferKind, setTransferKind] = useState<'confornet_state' | 'mse_state'>('confornet_state');
    const [sourceTestCases, setSourceTestCases] = useState('');
    const [snapshotEditor, setSnapshotEditor] = useState('');
    const [pastedSequence, setPastedSequence] = useState('');
    const [rcsbQuery, setRcsbQuery] = useState('');
    const [rcsbSearchResults, setRcsbSearchResults] = useState<CmRcsbSearchResponse | null>(null);
    const [selectedRcsbEntry, setSelectedRcsbEntry] = useState<CmRcsbEntry | null>(null);
    const [rcsbModelId, setRcsbModelId] = useState('');
    const [rcsbSampleId, setRcsbSampleId] = useState('');
    const [rcsbChainId, setRcsbChainId] = useState('');
    const [rcsbEntityId, setRcsbEntityId] = useState('');
    const [registeredSources, setRegisteredSources] = useState<CmSource[]>([]);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        if (form.backend !== 'external_import' || !sourceFile || sourceKind !== 'structure_upload') {
            setLocalPreviewUrl(null);
            return;
        }
        const url = URL.createObjectURL(sourceFile);
        setLocalPreviewUrl(url);
        return () => URL.revokeObjectURL(url);
    }, [form.backend, sourceFile, sourceKind]);

    const update = <K extends keyof LauncherState>(key: K, value: LauncherState[K]) =>
        setForm((current) => ({ ...current, [key]: value }));
    useEffect(() => { sessionStorage.setItem(STATE_KEY, JSON.stringify(form)); }, [form]);

    const [inspectedSourceId, setInspectedSourceId] = useState('');
    const [sourceSearch, setSourceSearch] = useState('');
    const [sourceFilter, setSourceFilter] = useState<CmSourceKind | ''>('');
    const [sourceCursors, setSourceCursors] = useState<string[]>([]);
    const pageQuery = { search: sourceSearch, source_kind: sourceFilter || undefined, after: sourceCursors.at(-1) };
    // Legacy injected readers remain supported; the production picker only requests summaries.
    const sources = useQuery({
        queryKey: ['cm-sources', pageQuery],
        queryFn: async () => services?.listSources
            ? { sources: await services.listSources(), next_cursor: null, managed_source: null }
            : (services?.listSourcePage || listCmSourcePage)(pageQuery),
    });
    const demandedIds = Array.from(new Set([
        inspectedSourceId, form.snapshotId, form.sequenceId, form.checkpointId, form.configId, form.transferId,
        ...form.importIds, ...form.referenceIds, ...form.bioemu2X0Ids, sources.data?.managed_source?.source_id || '',
    ].filter(Boolean)));
    const sourceDetails = useQueries({ queries: demandedIds.map((id) => ({
        queryKey: ['cm-source-detail', id],
        queryFn: () => (services?.getSource || getCmSource)(id),
        enabled: !services?.listSources && !registeredSources.some((source) => source.source_id === id),
        retry: false,
    })) });
    const sourceRegistry: CmSource[] = Array.from(new Map([
        ...(sources.data?.sources || []),
        ...(sources.data?.managed_source ? [sources.data.managed_source] : []),
        ...sourceDetails.flatMap((detail) => detail.data ? [detail.data] : []),
        ...registeredSources,
    ].map((source) => [source.source_id, source])).values());
    const byKind = (kind: CmSourceKind) => sourceRegistry.filter((source) => source.source_kind === kind);
    const reusableRuns = useQuery({
        queryKey: ['cm-reusable-runs'],
        queryFn: services?.listReusableRuns || listCmReusableRuns,
        enabled: activeSourceTab === 'runs',
        retry: false,
    });
    const structureSources = useMemo(
        () => sourceRegistry.filter((source) => (
            ['structure_upload', 'structure_artifact'].includes(source.source_kind)
            && source.format === 'mmcif'
        )),
        [sourceRegistry],
    );
    useEffect(() => {
        const checkpoints = sources.data?.managed_source ? [sources.data.managed_source]
            : (sources.data?.sources || []).filter((source) => source.source_kind === 'confornets_checkpoint' && source.managed_checkpoint);
        if (checkpoints.length !== 1) return;
        setForm((current) => current.checkpointId ? current : { ...current, checkpointId: checkpoints[0].source_id });
    }, [sources.data, form.checkpointId]);
    // Page/filter absence is not evidence of deletion. Only an exact 404 removes a saved handle.
    useEffect(() => {
        const missing = new Set(demandedIds.filter((_, index) => {
            const error = sourceDetails[index].error as { response?: { status?: number } } | null;
            return error?.response?.status === 404;
        }));
        if (!missing.size) return;
        setForm((current) => ({ ...current,
            snapshotId: missing.has(current.snapshotId) ? '' : current.snapshotId,
            sequenceId: missing.has(current.sequenceId) ? '' : current.sequenceId,
            checkpointId: missing.has(current.checkpointId) ? '' : current.checkpointId,
            configId: missing.has(current.configId) ? '' : current.configId,
            transferId: missing.has(current.transferId) ? '' : current.transferId,
            importIds: current.importIds.filter((id) => !missing.has(id)),
            referenceIds: current.referenceIds.filter((id) => !missing.has(id)),
            bioemu2X0Ids: current.bioemu2X0Ids.filter((id) => !missing.has(id)),
        }));
    }, [sourceDetails.map((detail) => detail.error).join(), demandedIds.join()]);
    const exactSources = sourceRegistry.filter((source) => !source.summary);
    const inspectedSource = exactSources.find((source) => source.source_id === inspectedSourceId);
    const selectedSnapshot = exactSources.find((source) =>
        source.source_id === form.snapshotId && source.source_kind === 'complex_snapshot');
    const isComplexSnapshotBackend = form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble';
    const isBioEmu2Propagation = form.backend === 'bioemu2_ensemble' && form.bioemu2SamplingKind === 'propagation';
    const frustratometerRequestedSourceId = isComplexSnapshotBackend
        ? form.snapshotId
        : form.backend === 'confornets'
            ? form.sequenceId
            : form.importIds[0] || '';
    const selectedSource = exactSources.find((source) => source.source_id === frustratometerRequestedSourceId && (
        (isComplexSnapshotBackend && source.source_kind === 'complex_snapshot')
        || (form.backend === 'confornets' && source.source_kind === 'protein_sequence')
        || (form.backend === 'external_import' && ['structure_upload', 'structure_artifact'].includes(source.source_kind))
    ));
    const frustratometerInspectionSourceId = selectedSource
        && [
            'complex_snapshot',
            'protein_sequence',
            'structure_upload',
            'structure_artifact',
        ].includes(selectedSource.source_kind)
        ? selectedSource.source_id
        : '';
    const frustratometerSourceInspection = useQuery({
        queryKey: ['cm-frustratometer-source-inspection', frustratometerInspectionSourceId],
        queryFn: () => (services?.inspectFrustratometerSource || inspectCmFrustratometerSource)(
            frustratometerInspectionSourceId,
        ),
        enabled: Boolean(form.frustratometerEnabled && frustratometerInspectionSourceId),
        retry: false,
    });
    const frustratometerInspectionReady = Boolean(
        frustratometerRequestedSourceId
        && frustratometerInspectionSourceId === frustratometerRequestedSourceId
        && !frustratometerSourceInspection.isFetching
        && !frustratometerSourceInspection.isError
        && frustratometerSourceInspection.data,
    );
    const previousFrustratometerSourceId = useRef(frustratometerRequestedSourceId);
    useEffect(() => {
        if (previousFrustratometerSourceId.current === frustratometerRequestedSourceId) return;
        previousFrustratometerSourceId.current = frustratometerRequestedSourceId;
        setFrustratometerSelectionSourceId('');
        setForm((current) => {
            if (!current.frustratometerSettings.chains || current.frustratometerSettings.chains.length === 0) return current;
            return {
                ...current,
                frustratometerSettings: enforceCmFrustratometerSettings({
                    ...current.frustratometerSettings,
                    chains: null,
                }),
            };
        });
    }, [frustratometerRequestedSourceId]);
    const updateFrustratometerSettings = (settings: FrustratometerSettings) => {
        const enforced = enforceCmFrustratometerSettings(settings);
        const chainsChanged = JSON.stringify(enforced.chains)
            !== JSON.stringify(form.frustratometerSettings.chains);
        setForm((current) => ({ ...current, frustratometerSettings: enforced }));
        setFrustratometerSelectionSourceId((current) => {
            if (!enforced.chains || enforced.chains.length === 0) return '';
            if (current && current === frustratometerRequestedSourceId) return current;
            return frustratometerInspectionReady && chainsChanged
                ? frustratometerRequestedSourceId
                : '';
        });
    };
    const selectedInputIdentity = useMemo(
        () => selectedSource ? sourceIdentityContext(selectedSource) : null,
        [selectedSource],
    );
    const selectedCheckpoint = exactSources.find((source) =>
        source.source_id === form.checkpointId
        && source.source_kind === 'confornets_checkpoint'
        && source.managed_checkpoint === true);
    const selectedConfig = exactSources.find((source) =>
        source.source_id === form.configId && source.source_kind === 'confornets_config');
    const selectedTransfer = exactSources.find((source) =>
        source.source_id === form.transferId && source.source_kind === 'confornets_state');
    const referenceSources = form.referenceIds.flatMap((id) => {
        const source = exactSources.find((candidate) => candidate.source_id === id);
        return source && ['structure_upload', 'structure_artifact'].includes(source.source_kind) ? [source] : [];
    });
    const availableChainIds = useMemo(() => {
        if (form.backend === 'confornets') {
            return selectedSource?.submission_policy?.chain_id
                ? [selectedSource.submission_policy.chain_id]
                : [];
        }
        return identityStringArray(selectedInputIdentity?.chains);
    }, [form.backend, selectedInputIdentity?.chains, selectedSource?.submission_policy?.chain_id]);
    const inspectedChains = useMemo(() => {
        const data = frustratometerInspectionReady ? frustratometerSourceInspection.data : null;
        if (!data) return availableChainIds;
        const fromInspection = Array.from(new Set(
            data.protein_entities
                .map((entity) => entity.auth_asym_id || entity.label_asym_id || entity.pdb_chain_id || entity.entity_instance_id)
                .filter((value): value is string => Boolean(value && value.trim())),
        ));
        return fromInspection.length > 0 ? fromInspection : availableChainIds;
    }, [availableChainIds, frustratometerInspectionReady, frustratometerSourceInspection.data]);

    const compatibleSources = useMemo(() => sourceRegistry.filter((source) => {
        if (isBioEmu2Propagation) {
            return source.source_kind === 'complex_snapshot'
                || (['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif');
        }
        if (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble') return source.source_kind === 'complex_snapshot';
        if (form.backend === 'confornets') return source.source_kind === 'protein_sequence';
        return ['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif';
    }), [form.backend, isBioEmu2Propagation, sourceRegistry]);
    const tabSources = useMemo(() => compatibleSources.filter((source) => {
        if (activeSourceTab === 'runs') return source.source_kind === 'structure_artifact';
        if (activeSourceTab === 'rcsb') {
            if (source.summary) return Boolean(source.rcsb_source);
            const identity = sourceIdentityContext(source);
            return source.authority_receipt?.authority_kind === 'rcsb_download'
                && identity?.provider === 'RCSB'
                && typeof identity.accession === 'string';
        }
        if (activeSourceTab === 'cached') return source.summary || sourceIdentityContext(source) !== null;
        return false;
    }), [activeSourceTab, compatibleSources]);
    const selectSource = (source: CmSource) => {
        setSourceFile(null);
        setForm((current) => {
            const isMmcifStructure = ['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif';
            const shouldAddX0 = current.backend === 'bioemu2_ensemble'
                && current.bioemu2SamplingKind === 'propagation'
                && isMmcifStructure;
            return {
                ...current,
                snapshotId: source.source_kind === 'complex_snapshot' ? source.source_id : current.snapshotId,
                sequenceId: source.source_kind === 'protein_sequence' ? source.source_id : current.sequenceId,
                importIds: ['structure_upload', 'structure_artifact'].includes(source.source_kind)
                    ? [source.source_id] : current.importIds,
                bioemu2X0Ids: shouldAddX0 && !current.bioemu2X0Ids.includes(source.source_id)
                    ? [...current.bioemu2X0Ids, source.source_id].slice(0, 64)
                    : current.bioemu2X0Ids,
            };
        });
    };
    const seedValues = useMemo(() => integerList(form.seeds), [form.seeds]);
    const stepValues = useMemo(() => integerList(form.savedSteps), [form.savedSteps]);
    const snapshotTargetIds = Array.isArray(selectedSnapshot?.metadata.target_ids)
        ? selectedSnapshot.metadata.target_ids.filter((item): item is string => typeof item === 'string') : [];
    const candidatePoolCount = cmCoordinateCardinality({
        backend: form.backend,
        task: form.task,
        targetCount: Math.max(snapshotTargetIds.length, selectedSnapshot ? 1 : 0),
        seedCount: seedValues?.length || 0,
        samples: form.samples,
        referenceCount: form.referenceIds.length,
        runs: form.runs,
        savedStepCount: stepValues?.length || 0,
        networkCount: form.networks,
        importCount: form.importIds.length,
        bioemu2SamplingKind: form.bioemu2SamplingKind,
        bioemu2PropagationMode: form.bioemu2PropagationMode,
        bioemu2X0Count: form.bioemu2X0Ids.length,
        bioemu2RolloutSteps: form.bioemu2RolloutSteps,
    });
    const expectedCount = form.backend === 'confornets' && form.task === 'diversity'
        ? (form.outputCount ?? candidatePoolCount)
        : candidatePoolCount;
    const selectedInputBytes = form.backend === 'external_import'
        ? form.importIds.reduce((total, id) => total + (sourceRegistry.find((source) => source.source_id === id)?.bytes || 0), 0)
        : selectedSnapshot?.bytes || 0;
    const planningMiBPerCandidate = (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble')
        ? 80
        : form.backend === 'bioemu2_ensemble'
            ? 40
            : form.backend === 'confornets'
                ? 45
                : 24;
    const parsedBioEmu2Contacts = useMemo(() => parseBioEmu2Contacts(form.bioemu2Contacts), [form.bioemu2Contacts]);
    const estimatedStorageGiB = (selectedInputBytes + expectedCount * planningMiBPerCandidate * 1024 * 1024) / (1024 ** 3);

    const validationErrors = useMemo(() => {
        const errors: string[] = [];
        if (form.frustratometerEnabled) {
            if (!frustratometerConfigurationReady) {
                errors.push('PyTorch Frustratometer integration configuration is unavailable. Launch is blocked.');
            }
            if (form.frustratometerSettings.chains && form.frustratometerSettings.chains.length > 0) {
                if (!frustratometerRequestedSourceId
                    || frustratometerSelectionSourceId !== frustratometerRequestedSourceId) {
                    errors.push('Source-specific PyTorch Frustratometer chain selection is not bound to the selected source.');
                }
                if (!frustratometerInspectionReady) {
                    errors.push('Source-specific PyTorch Frustratometer chain selection requires a current exact source inspection.');
                }
            }
            if (form.frustratometerMaxCandidates !== null
                && (!Number.isInteger(form.frustratometerMaxCandidates) || form.frustratometerMaxCandidates < 1)) {
                errors.push('Max candidates to score must be a positive integer or left blank for all candidates.');
            }
        }
        if (!form.name.trim()) errors.push('Request name is required.');
        if (form.notes.length > 4000) errors.push('Notes cannot exceed 4,000 characters.');

        if (!['regenerate_mutated_protein_v1', 'paired_regenerate_changed_protein_v1', 'features_disabled_control_v1'].includes(form.featureMode)) {
            errors.push('Feature policy mode is not an approved contract value.');
        }
        if (!Number.isInteger(form.samples) || form.samples < 1 || form.samples > 100) errors.push('Samples must be an integer from 1 to 100.');
        if (form.backend !== 'external_import') {
            if (!seedValues?.length || new Set(seedValues).size !== seedValues.length) errors.push('Ordered seeds must be unique integers.');
            if (seedValues?.some((seed) => seed < -2147483648 || seed > 2147483647)) errors.push('Seeds must be signed 32-bit integers.');
        }
        if (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') {
            if (!selectedSnapshot) errors.push('Select a registered complete-complex snapshot.');
            const effectiveTemplates = form.backend === 'opendde_v2_ensemble' ? false : form.templates;
            const effectiveRnaMsa = form.backend === 'opendde_v2_ensemble' ? false : form.rnaMsa;
            if (form.featureMode === 'features_disabled_control_v1' && (form.proteinMsa || effectiveTemplates || effectiveRnaMsa)) {
                errors.push('The feature-disabled control cannot enable MSA or templates.');
            }
            if (!form.defaultRuntime && (![form.nCycle, form.nStep].every((value) => Number.isInteger(value) && value > 0))) {
                errors.push('Exact cycle and step controls must be positive integers.');
            }
            if (form.backend === 'opendde_v2_ensemble' && (!Number.isInteger(form.openddeCpSize) || form.openddeCpSize < 1 || form.openddeCpSize > 8)) {
                errors.push('OpenDDE v2 context-parallel GPU count must be an integer from 1 to 8.');
            }
        }
        if (form.backend === 'bioemu2_ensemble') {
            if (!selectedSnapshot) errors.push('Select a registered complete-complex snapshot.');
            if (form.featureMode === 'features_disabled_control_v1' && form.proteinMsa) {
                errors.push('The feature-disabled control cannot enable MSA or templates.');
            }
            if (!Number.isInteger(form.bioemu2NumSteps) || form.bioemu2NumSteps < 1 || form.bioemu2NumSteps > 2000) {
                errors.push('BioEmu2 denoising steps must be an integer from 1 to 2000.');
            }
            if (!Number.isInteger(form.bioemu2BatchSize) || form.bioemu2BatchSize < 1 || form.bioemu2BatchSize > 128) {
                errors.push('BioEmu2 batch size must be an integer from 1 to 128.');
            }
            if (form.bioemu2SamplingKind === 'propagation') {
                if (snapshotTargetIds.length > 1) {
                    errors.push('BioEmu2 time-lagged propagation requires a single target complex.');
                }
                if (form.bioemu2Mode !== 'equilibrium') {
                    errors.push('BioEmu2 time-lagged propagation requires equilibrium mode.');
                }
                if (!BIOEMU2_PROPAGATION_MODES.includes(form.bioemu2PropagationMode)) {
                    errors.push('BioEmu2 propagation mode must be endpoints or rollout.');
                }
                if (typeof form.bioemu2LagTimeNs !== 'number'
                    || !Number.isFinite(form.bioemu2LagTimeNs)
                    || form.bioemu2LagTimeNs <= 0
                    || form.bioemu2LagTimeNs > 1_000_000) {
                    errors.push('BioEmu2 lag time (ns) must be a positive finite number up to 1,000,000.');
                }
                if (form.bioemu2PropagationMode === 'rollout'
                    && (!Number.isInteger(form.bioemu2RolloutSteps)
                        || form.bioemu2RolloutSteps < 1
                        || form.bioemu2RolloutSteps > 2000)) {
                    errors.push('BioEmu2 rollout steps must be an integer from 1 to 2000.');
                }
                if (form.bioemu2X0Ids.length < 1) {
                    errors.push('Select at least one registered mmCIF starting conformation (x0).');
                } else if (form.bioemu2X0Ids.length > 64) {
                    errors.push('BioEmu2 propagation supports at most 64 starting conformations (x0).');
                } else {
                    if (new Set(form.bioemu2X0Ids).size !== form.bioemu2X0Ids.length) {
                        errors.push('Starting conformation (x0) selections must be unique.');
                    }
                    const admissibleX0Ids = new Set(structureSources.map((source) => source.source_id));
                    if (form.bioemu2X0Ids.some((id) => !admissibleX0Ids.has(id))) {
                        errors.push('Starting conformations (x0) must be registered mmCIF structure uploads or prior run structure artifacts.');
                    }
                }
            }
            errors.push(...parsedBioEmu2Contacts.errors);
        }
        if (form.backend === 'external_import') {
            if (form.importIds.length !== 1) errors.push('Select exactly one registered mmCIF handle.');
            if (new Set(form.importIds).size !== form.importIds.length) errors.push('Ordered import handles must be unique.');
            const admissibleIds = new Set(structureSources.map((source) => source.source_id));
            if (form.importIds.some((id) => !admissibleIds.has(id))) {
                errors.push('External import accepts registered mmCIF handles only.');
            }
        }
        if (form.backend === 'confornets') {
            if (!['diversity', 'mse', 'transfer'].includes(form.task)) errors.push('ConforNets task is not supported.');
            if (!form.sequenceId) errors.push('Select a registered single-chain protein sequence.');
            if (!selectedSource?.submission_policy) errors.push('Server-derived ConforNets submission policy is unavailable.');
            if (!selectedCheckpoint) errors.push('Select the installed managed checkpoint.');
            if (form.configId && !selectedConfig) errors.push('Select a registered ConforNets config.');

            if (!Number.isInteger(form.runs) || form.runs < 1) errors.push('Runs must be a positive integer.');
            if (!Number.isInteger(form.samples) || form.samples < 1) errors.push('Samples must be a positive integer.');
            if (!Number.isInteger(form.maxSteps) || form.maxSteps < 1) errors.push('Maximum steps must be a positive integer.');
            if (form.task === 'diversity') {
                if (!Number.isInteger(form.networks) || form.networks < 2) errors.push('Diversity requires at least two networks.');
                if (form.outputCount !== null && (!Number.isInteger(form.outputCount) || form.outputCount < 1 || form.outputCount > candidatePoolCount)) {
                    errors.push('Returned outputs must be a positive integer no greater than the configured candidate pool.');
                }
                if (!stepValues?.length || new Set(stepValues).size !== stepValues.length || stepValues.some((step) => step < 0 || step > form.maxSteps)) {
                    errors.push('Saved steps must be unique non-negative integers no greater than maximum steps.');
                }
            }
            if (form.task === 'mse' && (form.referenceIds.length < 1 || form.referenceIds.length > 2
                || referenceSources.length !== form.referenceIds.length)) errors.push('MSE requires one or two registered references.');
            if (form.task === 'transfer' && !selectedTransfer) errors.push('Transfer requires a registered transfer-state handle.');
            if (![form.numRecycles, form.numDiffusionSteps].every(Number.isInteger) || form.numRecycles < 0 || form.numDiffusionSteps < 1) {
                errors.push('Recycle and diffusion-step controls are invalid.');
            }
            if (form.learningRate <= 0 || form.gradientClip <= 0) errors.push('Learning rate and gradient clip must be positive.');
            if (!seedValues || seedValues.length !== 1) errors.push('ConforNets requires exactly one explicit seed.');
        }
        if (form.frustratometerEnabled && form.stateComparisonMode !== 'off') {
            if (form.backend === 'external_import') {
                errors.push('State-landscape comparison requires at least two planned coordinates.');
            } else if (!form.stateComparisonTargetId.trim()) {
                errors.push('State-landscape comparison target is required.');
            } else if (form.stateComparisonMode === 'reference') {
                if (form.referenceBackend !== form.backend) errors.push('Reference coordinates must use the selected backend.');
                if ((form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble')
                    && (!Number.isInteger(form.referenceOrderedSeed) || !Number.isInteger(form.referenceSampleIndex))) {
                    errors.push('Reference seed and sample must be integers.');
                }
                if (form.backend === 'confornets'
                    && (![form.referenceRunIndex, form.referenceSavedStep, form.referenceConfornetIndex, form.referenceSampleIndex].every(Number.isInteger)
                        || (form.referenceTask === 'mse' && !form.referenceId))) {
                    errors.push('Reference ConforNets coordinates are incomplete.');
                }
            }
        }
        if (expectedCount < 1) errors.push('The current controls produce no candidate coordinates.');
        return errors;
    }, [candidatePoolCount, expectedCount, form, frustratometerConfigurationReady, frustratometerInspectionReady,
        frustratometerRequestedSourceId, frustratometerSelectionSourceId, parsedBioEmu2Contacts.errors, referenceSources.length, seedValues,
        selectedCheckpoint, selectedConfig, selectedSnapshot, selectedSource?.submission_policy, selectedTransfer, snapshotTargetIds.length, stepValues, structureSources]);

    const register = useMutation({
        mutationFn: async ({ file, kind }: { file: File; kind: CmSourceKind }) => (services?.registerSource || registerCmSource)(kind, file, {
            name: file.name,
            ...(sourceTargetId.trim() ? { target_id: sourceTargetId.trim() } : {}),
            ...(kind === 'structure_upload' || kind === 'structure_artifact' ? { state: sourceState.trim() || 'reference' } : {}),
            ...(kind === 'confornets_state' ? { kind: transferKind, source_test_cases: sourceTestCases.trim() } : {}),
        }),
        onSuccess: async (source) => {
            setError(null); setSourceFile(null);
            setRegisteredSources((current) => [...current.filter((item) => item.source_id !== source.source_id), source]);
            if (source.source_kind === 'complex_snapshot') update('snapshotId', source.source_id);
            if (source.source_kind === 'protein_sequence') update('sequenceId', source.source_id);
            if (isBioEmu2Propagation && ['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif') {
                setForm((current) => ({
                    ...current,
                    bioemu2X0Ids: current.bioemu2X0Ids.includes(source.source_id)
                        ? current.bioemu2X0Ids
                        : [...current.bioemu2X0Ids, source.source_id].slice(0, 64),
                }));
            }
            await queryClient.invalidateQueries({ queryKey: ['cm-sources'] });
        },
        onError: (value) => setError(cmApiError(value, 'Source registration failed.')),
    });

    const registerRunArtifactMutation = useMutation({
        mutationFn: async ({ run, artifact }: { run: CmReusableRun; artifact: CmReusableRun['artifacts'][number] }) => {
            const runId = run.request_id || run.run_id;
            if (!runId) throw new Error('The reusable run has no request identity.');
            return (services?.registerRunArtifact || registerCmRunArtifact)(runId, artifact.artifact_id);
        },
        onSuccess: async (source) => {
            setError(null);
            setRegisteredSources((current) => [...current.filter((item) => item.source_id !== source.source_id), source]);
            if (form.backend === 'external_import') update('importIds', [source.source_id]);
            if (form.backend === 'confornets' && form.task === 'mse') {
                update('referenceIds', [source.source_id]);
            }
            if (isBioEmu2Propagation && ['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif') {
                setForm((current) => ({
                    ...current,
                    bioemu2X0Ids: current.bioemu2X0Ids.includes(source.source_id)
                        ? current.bioemu2X0Ids
                        : [...current.bioemu2X0Ids, source.source_id].slice(0, 64),
                }));
            }
            await queryClient.invalidateQueries({ queryKey: ['cm-sources'] });
        },
        onError: (value) => setError(cmApiError(value, 'Run artifact registration failed.')),
    });

    const searchRcsbMutation = useMutation({
        mutationFn: () => {
            const query = rcsbQuery.trim();
            if (query.length < 2) throw new Error('Enter at least two characters for an RCSB search.');
            return (services?.searchRcsb || searchCmRcsb)(query);
        },
        onSuccess: (response) => {
            setRcsbSearchResults(response);
            setSelectedRcsbEntry(null);
            setError(null);
        },
        onError: (value) => setError(cmApiError(value, 'RCSB search failed.')),
    });

    const registerRcsbSelectionMutation = useMutation({
        mutationFn: () => {
            if (!selectedRcsbEntry) throw new Error('Select an RCSB entry before registration.');
            const selection: CmRcsbSelection = {
                accession: selectedRcsbEntry.accession,
                ...(rcsbModelId ? { model_id: rcsbModelId } : {}),
                ...(rcsbSampleId ? { sample_id: rcsbSampleId } : {}),
                ...(rcsbChainId ? { chain_ids: [rcsbChainId] } : {}),
                ...(rcsbEntityId ? { entity_ids: [rcsbEntityId] } : {}),
            };
            return (services?.registerRcsb || registerCmRcsbSelection)(selection);
        },
        onSuccess: async (source) => {
            setError(null);
            setRegisteredSources((current) => [...current.filter((item) => item.source_id !== source.source_id), source]);
            if (form.backend === 'external_import') update('importIds', [source.source_id]);
            if (form.backend === 'confornets' && form.task === 'mse') {
                update('referenceIds', [source.source_id]);
            }
            if (isBioEmu2Propagation && ['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif') {
                setForm((current) => ({
                    ...current,
                    bioemu2X0Ids: current.bioemu2X0Ids.includes(source.source_id)
                        ? current.bioemu2X0Ids
                        : [...current.bioemu2X0Ids, source.source_id].slice(0, 64),
                }));
            }
            await queryClient.invalidateQueries({ queryKey: ['cm-sources'] });
        },
        onError: (value) => setError(cmApiError(value, 'RCSB mmCIF registration failed.')),
    });

    const selectRcsbEntry = (entry: CmRcsbEntry) => {
        setSelectedRcsbEntry(entry);
        setRcsbModelId('');
        setRcsbSampleId('');
        setRcsbChainId('');
        setRcsbEntityId('');
        setError(null);
    };

    const registerSnapshotEditor = () => {
        try {
            const parsed = JSON.parse(snapshotEditor);
            if (!parsed || (typeof parsed !== 'object')) throw new Error('Snapshot JSON must contain an object or ordered array.');
            register.mutate({ file: new File([snapshotEditor], 'complete-complex-snapshot.json', { type: 'application/json' }), kind: 'complex_snapshot' });
        } catch (value) { setError(value instanceof Error ? value.message : 'Snapshot JSON is invalid.'); }
    };
    const registerPastedSequence = () => {
        const canonicalSequence = pastedSequence.replace(/\s+/g, '').toUpperCase();
        if (!canonicalSequence || /[^ACDEFGHIKLMNPQRSTVWY]/.test(canonicalSequence)) {
            setError('Paste one-letter protein residues only (ACDEFGHIKLMNPQRSTVWY); FASTA headers are not part of the registered sequence bytes.');
            return;
        }
        register.mutate({
            file: new File([canonicalSequence], 'protein-sequence.fasta', { type: 'text/plain' }),
            kind: 'protein_sequence',
        });
    };

    const buildPayload = (requireValid = true): CmSubmitRequest => {
        if (requireValid && validationErrors.length) throw new Error(validationErrors.join(' '));
        const featurePolicy: CmFeaturePolicy = form.backend === 'protenix_v2_ensemble'
            ? { mode: form.featureMode, protein_msa_enabled: form.proteinMsa, templates_enabled: form.templates, rna_msa_enabled: form.rnaMsa, msa_settings: form.msaSettings }
            : form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble'
                ? { mode: form.featureMode, protein_msa_enabled: form.proteinMsa, templates_enabled: false, rna_msa_enabled: false, msa_settings: form.msaSettings }
                : { mode: form.featureMode, ...(form.backend === 'confornets' ? { msa_settings: form.msaSettings } : {}) };
        const excludePhysicalityRejected = form.backend === 'bioemu2_ensemble' && form.frustratometerExcludePhysicalityRejected;
        const hasFrustratometerSelection = form.frustratometerMaxCandidates !== null || excludePhysicalityRejected;
        const payload: CmSubmitRequest = {
            name: form.name.trim(), notes: form.notes.trim(), idempotency_key: idempotencyKey, backend: form.backend,

            ordered_seeds: form.backend === 'external_import' ? [0] : seedValues!,
            samples_per_seed: form.backend === 'external_import' ? 1 : form.samples,
            feature_policy: featurePolicy,
            runtime_policy: compileCmRuntimePolicy(form.backend, form.defaultRuntime, form.nCycle, form.nStep),
            // Analysis policy is server-owned. Keep the typed field for the backend
            // contract, but never accept it from editable/session/clone state.
            analysis_policy: CANONICAL_CM_ANALYSIS_POLICY,
            frustratometer_requiredness: !form.frustratometerEnabled
                ? 'disabled'
                : hasFrustratometerSelection
                    ? 'optional'
                    : 'required',
        };
        if (form.frustratometerEnabled) {
            payload.frustratometer_settings = enforceCmFrustratometerSettings(form.frustratometerSettings);
            if (hasFrustratometerSelection) {
                payload.frustratometer_selection = {
                    max_candidates: form.frustratometerMaxCandidates,
                    selection_mode: form.frustratometerMaxCandidates === null ? 'all' : form.frustratometerSelectionMode,
                    exclude_physicality_rejected: excludePhysicalityRejected,
                };
            }
        }
        if (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') {
            payload.registered_snapshot_id = form.snapshotId;
            if (form.backend === 'opendde_v2_ensemble') {
                payload.opendde = {
                    checkpoint: 'opendde_v2',
                    dtype: form.openddeDtype,
                    kernel_mode: form.openddeKernelMode,
                    low_memory: form.openddeLowMemory,
                    numeric_mode: form.openddeNumericMode,
                    enable_tf32: form.openddeEnableTf32,
                    enable_cache: form.openddeEnableCache,
                    enable_fusion: form.openddeEnableFusion,
                    deterministic: form.openddeDeterministic,
                    triatt_kernel: form.openddeTriattKernel,
                    trimul_kernel: form.openddeTrimulKernel,
                    cp_size: form.openddeCpSize,
                };
            }
            if (form.frustratometerEnabled && form.stateComparisonMode !== 'off' && form.stateComparisonTargetId.trim()) {
                if (form.stateComparisonMode === 'reference') {
                    const referenceCoordinates: CmBackendCoordinates = {
                        backend: form.backend,
                        target_id: form.stateComparisonTargetId.trim(),
                        ordered_seed: form.referenceOrderedSeed,
                        sample_index: form.referenceSampleIndex,
                    };
                    payload.state_landscape_comparison = {
                        mode: 'reference', target_id: form.stateComparisonTargetId.trim(),
                        scope: 'all_other_within_target', reference_backend_coordinates: referenceCoordinates,
                    };
                } else if (form.stateComparisonMode === 'pairwise') {
                    payload.state_landscape_comparison = {
                        mode: 'pairwise', target_id: form.stateComparisonTargetId.trim(), scope: 'all_within_target',
                    };
                }
            }
        }
        if (form.backend === 'bioemu2_ensemble') {
            payload.registered_snapshot_id = form.snapshotId;
            if (form.bioemu2SamplingKind === 'propagation') {
                payload.registered_x0_artifact_ids = [...form.bioemu2X0Ids];
                payload.bioemu2 = {
                    mode: 'equilibrium',
                    sampler_preset: form.bioemu2SamplerPreset,
                    num_steps: form.bioemu2NumSteps,
                    batch_size: form.bioemu2BatchSize,
                    precision: form.bioemu2Precision,
                    matmul_precision: form.bioemu2MatmulPrecision,
                    physicality_filter_mode: form.bioemu2PhysicalityFilterMode,
                    contacts: parsedBioEmu2Contacts.contacts,
                    compute_pairwise_rmsd: form.bioemu2ComputePairwiseRmsd,
                    sampling_kind: 'propagation',
                    propagation: {
                        propagation_mode: form.bioemu2PropagationMode,
                        lag_time_ns: form.bioemu2LagTimeNs,
                        rollout_steps: form.bioemu2PropagationMode === 'endpoints' ? 1 : form.bioemu2RolloutSteps,
                    },
                };
            } else {
                payload.bioemu2 = {
                    mode: form.bioemu2Mode,
                    sampler_preset: form.bioemu2SamplerPreset,
                    num_steps: form.bioemu2NumSteps,
                    batch_size: form.bioemu2BatchSize,
                    precision: form.bioemu2Precision,
                    matmul_precision: form.bioemu2MatmulPrecision,
                    physicality_filter_mode: form.bioemu2PhysicalityFilterMode,
                    contacts: parsedBioEmu2Contacts.contacts,
                    compute_pairwise_rmsd: form.bioemu2ComputePairwiseRmsd,
                };
            }
            if (form.frustratometerEnabled && form.stateComparisonMode !== 'off' && form.stateComparisonTargetId.trim()) {
                if (form.stateComparisonMode === 'reference') {
                    const referenceCoordinates: CmBackendCoordinates = {
                        backend: 'bioemu2_ensemble',
                        target_id: form.stateComparisonTargetId.trim(),
                        ordered_seed: form.referenceOrderedSeed,
                        sample_index: form.referenceSampleIndex,
                    };
                    payload.state_landscape_comparison = {
                        mode: 'reference', target_id: form.stateComparisonTargetId.trim(),
                        scope: 'all_other_within_target', reference_backend_coordinates: referenceCoordinates,
                    };
                } else if (form.stateComparisonMode === 'pairwise') {
                    payload.state_landscape_comparison = {
                        mode: 'pairwise', target_id: form.stateComparisonTargetId.trim(), scope: 'all_within_target',
                    };
                }
            }
        }
        if (form.backend === 'external_import') {
            payload.registered_artifact_ids = [form.importIds[0]];
        }
        if (form.backend === 'confornets') {
            payload.registered_sequence_id = form.sequenceId;
            payload.registered_checkpoint_id = form.checkpointId;
            if (form.configId) payload.registered_config_id = form.configId;
            if (form.task === 'mse') payload.registered_reference_ids = form.referenceIds;
            if (form.task === 'transfer') payload.registered_transfer_id = form.transferId;
            const confornets: NonNullable<CmSubmitRequest['confornets']> = {
                task: form.task,
                runs: form.task === 'transfer' ? 1 : form.runs,
                saved_steps: form.task === 'mse' ? [form.maxSteps] : form.task === 'transfer' ? [0] : stepValues!,
                confornet_count: form.task === 'diversity' ? form.networks : 1,
                samples: form.samples,
                max_steps: form.maxSteps, num_recycles: form.numRecycles,
                num_diffusion_steps: form.numDiffusionSteps, learning_rate: form.learningRate, gradient_clip: form.gradientClip,
                skip_msa: form.skipMsa, compute_confidence: form.computeConfidence,
                save_full_confidence: form.saveFullConfidence, compute_evaluation: form.computeEvaluation,
            };
            if (form.task !== 'diversity' || form.outputCount !== null) {
                confornets.output_count = form.task === 'diversity' ? form.outputCount! : candidatePoolCount;
            }
            payload.confornets = confornets;
            if (form.frustratometerEnabled && form.stateComparisonMode !== 'off' && form.stateComparisonTargetId.trim()) {
                const targetId = form.stateComparisonTargetId.trim();
                if (form.stateComparisonMode === 'pairwise') {
                    payload.state_landscape_comparison = {
                        mode: 'pairwise', target_id: targetId, scope: 'all_within_target',
                    };
                } else {
                    const referenceCoordinates: CmBackendCoordinates = {
                        backend: 'confornets', target_id: targetId, task: form.referenceTask,
                        test_case_id: 'bms-canonical-monomer', reference_id: form.referenceTask === 'mse' ? (form.referenceId || null) : null,
                        run_index: form.referenceRunIndex, saved_step: form.referenceSavedStep,
                        confornet_index: form.referenceConfornetIndex, sample_index: form.referenceSampleIndex,
                    };
                    payload.state_landscape_comparison = {
                        mode: 'reference', target_id: targetId, scope: 'all_other_within_target',
                        reference_backend_coordinates: referenceCoordinates,
                    };
                }
            }
        }
        return payload;
    };

    const effectivePayload = validationErrors.length === 0 ? buildPayload() : null;
    const projectDraftJson = JSON.stringify({
        backend: form.backend,
        request: serializeConformationalMappingTemplateDraft(
            form.backend,
            buildPayload(false) as unknown as Record<string, unknown>,
        ),
    });
    useEffect(() => {
        onDraftChange?.(JSON.parse(projectDraftJson) as Record<string, unknown>);
    }, [onDraftChange, projectDraftJson]);
    const analysisPolicySummary = effectivePayload
        ? `analysis ${effectivePayload.analysis_policy.clash_detector_id}/${effectivePayload.analysis_policy.clash_detector_version} · zero ε ${effectivePayload.analysis_policy.sign_zero_epsilon} · support ${effectivePayload.analysis_policy.outer_support_minimum}/${effectivePayload.analysis_policy.inner_support_minimum} · sign ${effectivePayload.analysis_policy.sign_consistency_minimum} · clash-free ${effectivePayload.analysis_policy.clash_free_minimum} · rank ${effectivePayload.analysis_policy.rank_stability_minimum} · common universe ${effectivePayload.analysis_policy.minimum_common_ranked_universe_size}`
        : 'analysis unresolved';
    const scientificSummary = effectivePayload
        ? (() => {
            if (effectivePayload.backend === 'protenix_v2_ensemble' || effectivePayload.backend === 'opendde_v2_ensemble') {
                const feature = effectivePayload.feature_policy;
                const featureSummary = feature.mode === 'features_disabled_control_v1'
                    ? feature.mode
                    : `${feature.mode} · protein MSA ${feature.protein_msa_enabled ? 'on' : 'off'} · templates ${feature.templates_enabled ? 'on' : 'off'} · RNA MSA ${feature.rna_msa_enabled ? 'on' : 'off'}`;
                const runtime = effectivePayload.runtime_policy.use_default_params
                    ? 'installed runtime defaults'
                    : `${effectivePayload.runtime_policy.n_cycle} cycles / ${effectivePayload.runtime_policy.n_step} steps`;
                const comparison = effectivePayload.state_landscape_comparison
                    ? `state comparison ${effectivePayload.state_landscape_comparison.target_id}`
                    : 'state comparison off';
                return `${effectivePayload.ordered_seeds.join(', ')} ordered seeds · ${effectivePayload.samples_per_seed} samples/seed · ${featureSummary} · ${runtime} · ${comparison} · ${analysisPolicySummary}`;
            }
            if (effectivePayload.backend === 'bioemu2_ensemble') {
                const settings = effectivePayload.bioemu2;
                const feature = effectivePayload.feature_policy;
                const featureSummary = feature.mode === 'features_disabled_control_v1'
                    ? feature.mode
                    : `${feature.mode} · protein MSA ${feature.protein_msa_enabled ? 'on' : 'off'}`;
                const comparison = effectivePayload.state_landscape_comparison
                    ? `state comparison ${effectivePayload.state_landscape_comparison.target_id}`
                    : 'state comparison off';
                const propagationSummary = settings?.sampling_kind === 'propagation' && settings.propagation
                    ? `time-lagged propagation (${settings.propagation.propagation_mode}${settings.propagation.propagation_mode === 'rollout' ? `, ${settings.propagation.rollout_steps} rollout steps` : ''}, Δt=${settings.propagation.lag_time_ns} ns, ${(effectivePayload.registered_x0_artifact_ids || []).length} x0 source${(effectivePayload.registered_x0_artifact_ids || []).length === 1 ? '' : 's'}) · `
                    : '';
                return `${propagationSummary}${effectivePayload.ordered_seeds.join(', ')} ordered seeds · ${effectivePayload.samples_per_seed} samples/seed · mode ${String(settings?.mode || 'equilibrium')} · sampler ${String(settings?.sampler_preset || 'default')} · ${String(settings?.num_steps ?? 200)} steps · batch ${String(settings?.batch_size ?? 4)} · ${String(settings?.precision || 'bf16-mixed')} · physicality ${String(settings?.physicality_filter_mode || 'high_quality')} · ${settings?.contacts.length ?? 0} contacts · pairwise CA-RMSD ${settings?.compute_pairwise_rmsd ? 'on' : 'off'} · ${featureSummary} · ${comparison} · ${analysisPolicySummary}`;
            }
            if (effectivePayload.backend === 'confornets') {
                const settings = effectivePayload.confornets;
                const policy = selectedSource?.submission_policy;
                const references = (effectivePayload.registered_reference_ids || []).map((sourceId) => {
                    const source = structureSources.find((item) => item.source_id === sourceId);
                    return source ? `${source.source_id}@${source.sha256}` : `${sourceId}@unresolved`;
                }).join(', ') || 'none';
                const transfer = effectivePayload.registered_transfer_id
                    ? `${effectivePayload.registered_transfer_id}@${sourceRegistry.find((source) => source.source_id === effectivePayload.registered_transfer_id)?.sha256 || 'unresolved'}`
                    : 'none';
                const returnedOutputs = settings?.output_count ?? candidatePoolCount;
                const outputPolicy = settings?.output_count === undefined
                    ? 'full configured pool'
                    : 'explicit returned-output limit';
                return `${String(settings?.task || 'task unresolved')} · seed ${effectivePayload.ordered_seeds[0]} · ${String(returnedOutputs)} returned outputs from ${candidatePoolCount} configured candidates (${outputPolicy}) · ${effectivePayload.samples_per_seed} diffusion samples/network checkpoint · ${String(settings?.runs ?? 'unresolved')} runs · scientific k=${String(settings?.confornet_count ?? 'unresolved')} · steps ${Array.isArray(settings?.saved_steps) ? settings.saved_steps.join(', ') : 'unresolved'} · checkpoint ${selectedCheckpoint ? `${selectedCheckpoint.source_id}@${selectedCheckpoint.sha256}` : 'unresolved'} · config ${selectedConfig ? `${selectedConfig.source_id}@${selectedConfig.sha256}` : 'installed defaults'} · chain ${policy?.chain_id || 'unresolved'} · test ${policy?.test_case_id || 'unresolved'} · benchmark ${policy?.benchmark_name || 'unresolved'} · references ${references} · transfer ${transfer} · ${String(settings?.num_recycles ?? 'unresolved')} recycles · ${String(settings?.num_diffusion_steps ?? 'unresolved')} diffusion steps · LR ${String(settings?.learning_rate ?? 'unresolved')} · clip ${String(settings?.gradient_clip ?? 'unresolved')} · MSA ${settings?.skip_msa ? 'skipped' : 'enabled'} · confidence ${settings?.compute_confidence ? 'on' : 'off'} · full confidence ${settings?.save_full_confidence ? 'on' : 'off'} · evaluation ${settings?.compute_evaluation ? 'on' : 'off'} · ${analysisPolicySummary}`;
            }
            return `${selectedSource ? `${selectedSource.source_id}@${selectedSource.sha256}` : 'source unresolved'} · immutable mmCIF normalized at admission · ${effectivePayload.feature_policy.mode} · installed runtime defaults · ${analysisPolicySummary}`;
        })()
        : 'Resolve blocking issues to compile the normalized request.';
    const excludeRejectedNote = effectivePayload?.frustratometer_selection?.exclude_physicality_rejected
        ? ' (excluding physicality-rejected frames)'
        : '';
    const frustratometerOutputsSummary = effectivePayload?.frustratometer_requiredness === 'disabled'
        ? 'PyTorch Frustratometer skipped'
        : effectivePayload?.frustratometer_requiredness === 'optional' && effectivePayload.frustratometer_selection?.max_candidates != null
            ? `PyTorch Frustratometer landscapes (up to ${effectivePayload.frustratometer_selection.max_candidates} candidates via ${effectivePayload.frustratometer_selection.selection_mode}${excludeRejectedNote}) · support and ranking receipts`
            : `PyTorch Frustratometer landscapes${excludeRejectedNote} · support and ranking receipts`;
    const expectedOutputsSummary = effectivePayload?.backend === 'confornets'
        ? `Native structures · saved-step artifacts · residue maps${effectivePayload.confornets?.compute_confidence ? ' · confidence' : ''}${effectivePayload.confornets?.compute_evaluation ? ' · evaluation' : ''} · ${frustratometerOutputsSummary}`
        : effectivePayload?.backend === 'bioemu2_ensemble'
            ? `${effectivePayload.bioemu2?.sampling_kind === 'propagation' ? 'Time-lagged propagation all-atom conformations' : 'All-atom structures'} · physicality annotations${effectivePayload.bioemu2?.sampling_kind === 'propagation' && effectivePayload.bioemu2.propagation?.propagation_mode === 'rollout' ? ' · rollout CA-RMSD (Stats Toolkit convergence diagnostics)' : ''}${effectivePayload.bioemu2?.compute_pairwise_rmsd ? ' · pairwise CA-RMSD (Stats Toolkit MDS)' : ''} · ${frustratometerOutputsSummary}`
            : effectivePayload?.backend === 'external_import'
                ? `Normalized structure snapshot · residue map · ${frustratometerOutputsSummary}`
                : `Native structures · residue maps · ${frustratometerOutputsSummary}`;

    const submit = useMutation({
        mutationFn: async () => (services?.submitRequest || submitCmRequest)(buildPayload()),
        onSuccess: async (receipt) => {
            setIdempotencyKey(crypto.randomUUID());
            const returnUri = await completeCurrentLaunchContext(receipt);
            navigate(returnUri ?? `/designs/${receipt.request_id}`, { state: { cmSubmissionReceipt: receipt } });
        },
        onError: (value) => setError(cmApiError(value, 'Conformational-mapping submission failed.')),
    });

    const taskChanged = (task: CmTask) => setForm((current) => ({
        ...current, task,
        referenceIds: task === 'mse' ? current.referenceIds : [],
        transferId: task === 'transfer' ? current.transferId : '',
        networks: task === 'diversity' ? Math.max(2, current.networks) : 1,
        runs: task === 'transfer' ? 1 : current.runs,
        savedSteps: task === 'transfer' ? '0' : task === 'mse' ? String(current.maxSteps) : current.savedSteps,
    }));

    const uploadSourceKinds = useMemo(() => SOURCE_KINDS.filter((item) => {
        if (isBioEmu2Propagation) return item.value === 'complex_snapshot' || item.value === 'structure_upload';
        if (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble') return item.value === 'complex_snapshot';
        if (form.backend === 'external_import') {
            // Prior-run authority is issued only by the typed Your Runs
            // registration flow. A caller cannot upload and self-declare it.
            return item.value === 'structure_upload';
        }
        return item.value === 'protein_sequence'
            || (form.task === 'mse' && item.value === 'structure_upload')
            || (form.task === 'transfer' && item.value === 'confornets_state');
    }), [form.backend, form.task, isBioEmu2Propagation]);
    const checkpointSources = byKind('confornets_checkpoint').filter((source) =>
        source.managed_checkpoint === true);
    useEffect(() => {
        if (!uploadSourceKinds.some((item) => item.value === sourceKind)) {
            setSourceKind(uploadSourceKinds[0].value);
        }
    }, [sourceKind, uploadSourceKinds]);
    const sourceAccept = uploadSourceKinds.find((item) => item.value === sourceKind)?.accept;
    const planningWarning = expectedCount > 100 || estimatedStorageGiB > 10;
    const sourcePreviewUrl = localPreviewUrl || (
        selectedSource && ['structure_upload', 'structure_artifact'].includes(selectedSource.source_kind)
            ? cmSourceContentUrl(selectedSource.source_id)
            : null
    );
    const selectedSourceId = selectedSource?.source_id || '';
    const backendLabel = form.backend === 'protenix_v2_ensemble'
        ? 'Protenix v2 ensemble'
        : form.backend === 'opendde_v2_ensemble'
            ? 'OpenDDE v2 ensemble'
        : form.backend === 'bioemu2_ensemble'
            ? 'BioEmu2 (All-Atom Ensemble)'
            : form.backend === 'confornets' ? 'ConforNets' : 'Immutable structure import';
    const cardClass = 'rounded-2xl border border-slate-800 bg-slate-900/70 p-4 sm:p-5';
    const backendChanged = (backend: CmBackend) => {
        setForm((current) => {
            const enteringBioEmu2 = backend === 'bioemu2_ensemble' && current.backend !== 'bioemu2_ensemble';
            const leavingBioEmu2Defaults = current.backend === 'bioemu2_ensemble'
                && backend !== 'bioemu2_ensemble'
                && current.seeds === DEFAULT_BIOEMU2_SEEDS
                && current.samples === DEFAULT_BIOEMU2_SAMPLES;
            const nextSeeds = enteringBioEmu2
                ? DEFAULT_BIOEMU2_SEEDS
                : backend === 'confornets'
                    ? String(integerList(leavingBioEmu2Defaults ? DEFAULT_STATE.seeds : current.seeds)?.[0] ?? 101)
                    : leavingBioEmu2Defaults
                        ? DEFAULT_STATE.seeds
                        : current.seeds;
            const nextSamples = enteringBioEmu2
                ? DEFAULT_BIOEMU2_SAMPLES
                : leavingBioEmu2Defaults
                    ? DEFAULT_STATE.samples
                    : current.samples;
            return {
                ...current,
                backend,
                referenceBackend: backend,
                seeds: nextSeeds,
                samples: nextSamples,
                referenceOrderedSeed: enteringBioEmu2 ? 42 : current.referenceOrderedSeed,
            };
        });
        setSourceKind(backend === 'protenix_v2_ensemble' || backend === 'opendde_v2_ensemble' || backend === 'bioemu2_ensemble'
            ? 'complex_snapshot' : backend === 'confornets' ? 'protein_sequence' : 'structure_upload');
    };
    const addBioEmu2Contact = () => {
        const defaultChainA = availableChainIds[0] || 'A';
        const defaultChainB = availableChainIds[1] || defaultChainA;
        setForm((current) => ({
            ...current,
            bioemu2Contacts: [
                ...current.bioemu2Contacts,
                {
                    id: crypto.randomUUID(),
                    chain_a: defaultChainA,
                    residue_a: '1',
                    chain_b: defaultChainB,
                    residue_b: '2',
                    max_distance_angstrom: '8',
                    min_distance_angstrom: '',
                },
            ],
        }));
    };
    const updateBioEmu2Contact = (id: string, field: keyof Omit<BioEmu2ContactDraft, 'id'>, value: string) => {
        setForm((current) => ({
            ...current,
            bioemu2Contacts: current.bioemu2Contacts.map((row) => row.id === id ? { ...row, [field]: value } : row),
        }));
    };
    const removeBioEmu2Contact = (id: string) => {
        setForm((current) => ({
            ...current,
            bioemu2Contacts: current.bioemu2Contacts.filter((row) => row.id !== id),
        }));
    };
    const selectSourceTab = (tab: SourceTab) => {
        setActiveSourceTab(tab);
        if (tab !== 'upload') setSourceFile(null);
    };
    const handleSourceTabKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>, index: number) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const nextIndex = event.key === 'Home' ? 0
            : event.key === 'End' ? SOURCE_TABS.length - 1
                : (index + (event.key === 'ArrowRight' ? 1 : -1) + SOURCE_TABS.length) % SOURCE_TABS.length;
        const nextTab = SOURCE_TABS[nextIndex].value;
        selectSourceTab(nextTab);
        requestAnimationFrame(() => document.getElementById(`cm-source-tab-${nextTab}`)?.focus());
    };
    const selectedRcsbChain = selectedRcsbEntry?.chains.find((chain) => chain.chain_id === rcsbChainId);
    const rcsbSelectionReady = Boolean(
        selectedRcsbEntry
        && selectedRcsbEntry.models.some((model) => model.model_id === rcsbModelId)
        && selectedRcsbEntry.samples.some((sample) => sample.sample_id === rcsbSampleId)
        && selectedRcsbChain
        && selectedRcsbEntry.entities.some((entity) => entity.entity_id === rcsbEntityId)
        && selectedRcsbChain.entity_id === rcsbEntityId,
    );
    const rcsbSelectionSummary = selectedRcsbEntry
        ? `${selectedRcsbEntry.accession} · model ${rcsbModelId || 'unresolved'} · sample ${rcsbSampleId || 'unresolved'} · chain ${rcsbChainId || 'unresolved'} · entity ${rcsbEntityId || 'unresolved'}`
        : null;
    const runIdentity = (run: CmReusableRun): string => run.request_id || run.run_id || run.job_id;
    const runLabel = (run: CmReusableRun): string => run.name || run.run_name || runIdentity(run);
    const artifactLabel = (artifact: CmReusableRun['artifacts'][number]): string => artifact.name || artifact.candidate_id || artifact.artifact_id;
    const selectedInputContext = selectedInputIdentity ? [
        `provider ${metadataText(selectedInputIdentity.provider)}`,
        `accession ${metadataText(selectedInputIdentity.accession)}`,
        `run ${metadataText(selectedInputIdentity.run)}`,
        `model ${metadataText(selectedInputIdentity.model)}`,
        `sample ${metadataText(selectedInputIdentity.sample)}`,
        `chains ${metadataText(selectedInputIdentity.chains)}`,
        `entities ${metadataText(selectedInputIdentity.entities)}`,
        `coordinate ${metadataText(selectedInputIdentity.coordinate)}`,
    ].filter((item) => !item.endsWith('—')).join(' · ') : 'Server-owned source identity unavailable.';
    const hasSelectedInputContext = Boolean(selectedInputIdentity && [
        selectedInputIdentity.provider,
        selectedInputIdentity.accession,
        selectedInputIdentity.run,
        selectedInputIdentity.model,
        selectedInputIdentity.sample,
        selectedInputIdentity.chains,
        selectedInputIdentity.entities,
    ].some((value) => value != null && value !== '' && (!Array.isArray(value) || value.length > 0)));
    const comparisonControls = form.backend === 'external_import' ? (
        <div className="mt-4 rounded-xl border border-slate-800 bg-slate-950/30 p-3 text-xs text-slate-500">State-landscape comparison is unavailable for a single imported coordinate. Register one immutable structure and compare it in the canonical results viewer.</div>
    ) : (
        <div className="mt-4 space-y-3 rounded-xl border border-slate-800 bg-slate-950/30 p-3">
            <label className="block space-y-1 text-sm">State-landscape comparison<select aria-label="State-landscape comparison mode" disabled={!form.frustratometerEnabled} value={form.frustratometerEnabled ? form.stateComparisonMode : 'off'} onChange={(event) => update('stateComparisonMode', event.target.value as LauncherState['stateComparisonMode'])} className={inputClass}><option value="off">Off</option><option value="pairwise">Pairwise within target</option><option value="reference">Compare against explicit reference coordinate</option></select></label>
            {!form.frustratometerEnabled && <p className="text-xs text-slate-500">State-landscape comparison requires PyTorch Frustratometer. Enable Run PyTorch Frustratometer below to configure pairwise or reference landscape comparisons.</p>}
            {form.frustratometerEnabled && form.stateComparisonMode !== 'off' && <>
                <label className="block space-y-1 text-sm">Comparison target ID<input value={form.stateComparisonTargetId} onChange={(event) => update('stateComparisonTargetId', event.target.value)} placeholder="Target identifier" className={inputClass} /></label>
                {form.stateComparisonMode === 'reference' && (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble') && <div className="grid gap-3 sm:grid-cols-2"><label className="space-y-1 text-sm">Reference ordered seed<input aria-label="Reference ordered seed" type="number" value={form.referenceOrderedSeed} onChange={(event) => update('referenceOrderedSeed', Number(event.target.value))} className={inputClass} /></label><label className="space-y-1 text-sm">Reference sample index<input aria-label="Reference sample index" type="number" min={0} value={form.referenceSampleIndex} onChange={(event) => update('referenceSampleIndex', Number(event.target.value))} className={inputClass} /></label><p className="sm:col-span-2 text-xs text-slate-500">Reference backend: {backendLabel}. The server resolves the registered snapshot and candidate authority.</p></div>}
                {form.stateComparisonMode === 'reference' && form.backend === 'confornets' && <div className="grid gap-3 sm:grid-cols-2"><label className="space-y-1 text-sm">Reference task<select aria-label="Reference ConforNets task" value={form.referenceTask} onChange={(event) => update('referenceTask', event.target.value as CmTask)} className={inputClass}><option value="diversity">Diversity</option><option value="mse">Reference-guided MSE</option><option value="transfer">Transfer state</option></select></label>{form.referenceTask === 'mse' && <label className="space-y-1 text-sm">Reference structure ID<input aria-label="Reference structure ID" value={form.referenceId} onChange={(event) => update('referenceId', event.target.value)} className={inputClass} /></label>}<label className="space-y-1 text-sm">Reference run index<input aria-label="Reference run index" type="number" min={0} value={form.referenceRunIndex} onChange={(event) => update('referenceRunIndex', Number(event.target.value))} className={inputClass} /></label><label className="space-y-1 text-sm">Reference saved step<input aria-label="Reference saved step" type="number" min={0} value={form.referenceSavedStep} onChange={(event) => update('referenceSavedStep', Number(event.target.value))} className={inputClass} /></label><label className="space-y-1 text-sm">Reference ConforNet index<input aria-label="Reference ConforNet index" type="number" min={0} value={form.referenceConfornetIndex} onChange={(event) => update('referenceConfornetIndex', Number(event.target.value))} className={inputClass} /></label><label className="space-y-1 text-sm">Reference sample index<input aria-label="Reference sample index" type="number" min={0} value={form.referenceSampleIndex} onChange={(event) => update('referenceSampleIndex', Number(event.target.value))} className={inputClass} /></label><p className="sm:col-span-2 text-xs text-slate-500">Reference backend: canonical ConforNets. Chain, test case, and benchmark identity remain server-owned.</p></div>}
            </>}
        </div>
    );

    return (
        <div className="w-full space-y-5 text-slate-200" data-bms-cm-launcher="canonical">
            <ExecutionTargetPicker workflowRequest={effectivePayload ? { workflow_type: 'conformational_mapping', request: effectivePayload } : null} />
            <header className="rounded-2xl border border-slate-700 bg-slate-900/80 p-4 sm:p-5">
                <div className="flex flex-wrap items-start justify-between gap-4">
                    <div>
                        <p className="text-xs font-semibold uppercase tracking-[0.18em] text-orange-300">Canonical operator launcher</p>
                        <h2 className="mt-1 text-2xl font-semibold text-white">Conformational Mapping</h2>
                        <p className="mt-2 max-w-5xl text-sm leading-6 text-slate-300">Create structural hypotheses from immutable inputs. Review source identity, scientific settings, and expected output before admission.</p>
                    </div>
                    {onBack && <button type="button" onClick={onBack} className="rounded-lg border border-slate-700 px-3 py-2 text-sm text-slate-300">Back</button>}
                </div>
                <div className="mt-4 grid gap-2 sm:grid-cols-2 xl:grid-cols-4" aria-label="Conformational Mapping workflow stages">
                    {[
                        ['1', 'Complete-complex Protenix v2 / OpenDDE v2 ensembles'],
                        ['2', 'Residue mapping'],
                        ['3', 'PyTorch Frustratometer landscapes'],
                        ['4', 'Support + ranking'],
                    ].map(([number, title]) => <div key={number} className="rounded-xl border border-slate-800 bg-slate-950/40 px-3 py-2 text-xs"><span className="mr-2 text-orange-300">{number}</span>{title}</div>)}
                </div>
                <ModelDocumentationLinks topics={['protenix', 'confornets', 'pytorch_frustratometer']} summary="Primary Protenix v2 ensemble generation, canonical ConforNets, and PyTorch Frustratometer analysis references." compact className="mt-4" />
            </header>

            <div className="grid items-start gap-5 xl:grid-cols-2" data-cm-launcher-columns>
                <div className="min-w-0 space-y-5 self-start" data-cm-launcher-column="record-source">
                    <section className={`${cardClass}`} aria-labelledby="cm-run-record-heading">
                        <div className="flex items-start justify-between gap-3">
                            <div><p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-orange-300">1</p><h3 id="cm-run-record-heading" className="mt-1 font-semibold text-white">Run record</h3><p className="mt-1 text-xs text-slate-500">Name, notes, and derived details</p></div>
                            <span className={`rounded-full px-2.5 py-1 text-[11px] font-medium ${validationErrors.length ? 'bg-amber-500/10 text-amber-200' : 'bg-emerald-500/10 text-emerald-200'}`}>{validationErrors.length ? 'Draft' : 'Ready'}</span>
                        </div>
                        <div className="mt-4 grid gap-4 lg:grid-cols-2">
                            <label className="space-y-1 text-sm">Run name<input value={form.name} maxLength={255} onChange={(event) => update('name', event.target.value)} className={inputClass} /></label>
                            <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-3 text-xs"><span className="text-slate-500">Effective workflow</span><div className="mt-1 font-medium text-white">{backendLabel}</div><span className="mt-2 block text-slate-500">Planned output</span><div className="mt-1 text-white">{expectedCount.toLocaleString()} candidate{expectedCount === 1 ? '' : 's'}</div></div>
                            <label className="space-y-1 text-sm lg:col-span-2">Notes<textarea value={form.notes} maxLength={4000} rows={5} onChange={(event) => update('notes', event.target.value)} className={inputClass} placeholder="Purpose, hypothesis, or handling context" /><span className="block text-right text-[11px] text-slate-600">{form.notes.length.toLocaleString()} / 4,000</span></label>
                        </div>
                        <div className="mt-3 grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-4">
                            <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Owner</span><div className="mt-1 text-slate-200">Personal workflow</div></div>
                            <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Input</span><div className="mt-1 truncate text-slate-200">{selectedSource ? sourceLabel(selectedSource) : 'Not selected'}</div></div>
                            <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Chains</span><div className="mt-1 text-slate-200">{availableChainIds.join(', ') || 'Derived at server normalization'}</div></div>
                            <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Validation</span><div className="mt-1 text-slate-200">{validationErrors.length ? `${validationErrors.length} blocking` : 'Typed request ready'}</div></div>
                        </div>
                    </section>

                    <section className={`${cardClass}`} aria-labelledby="cm-source-browser-heading">
                        <div className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-orange-300">3</p><h3 id="cm-source-browser-heading" className="mt-1 font-semibold text-white">Source browser</h3><p className="mt-1 text-xs text-slate-500">Choose an immutable input</p></div><span className="text-xs text-slate-500">{sources.data?.sources.length || 0} on this page</span></div>
                        <div className="mt-4 flex flex-wrap gap-2" role="tablist" aria-label="CM input sources">{SOURCE_TABS.map((tab, index) => <button key={tab.value} id={`cm-source-tab-${tab.value}`} aria-controls={`cm-source-panel-${tab.value}`} type="button" role="tab" aria-selected={activeSourceTab === tab.value} tabIndex={activeSourceTab === tab.value ? 0 : -1} onClick={() => selectSourceTab(tab.value)} onKeyDown={(event) => handleSourceTabKeyDown(event, index)} className={`rounded-lg border px-3 py-2 text-xs font-medium ${activeSourceTab === tab.value ? 'border-orange-400/60 bg-orange-500/10 text-orange-100' : 'border-slate-800 text-slate-400'}`}>{tab.label}</button>)}</div>
                        {activeSourceTab === 'upload' && <div id="cm-source-panel-upload" role="tabpanel" aria-labelledby="cm-source-tab-upload" className="mt-4 space-y-4">
                            <div className="grid gap-3 sm:grid-cols-2"><label className="space-y-1 text-xs text-slate-400">Source type<select value={sourceKind} onChange={(event) => setSourceKind(event.target.value as CmSourceKind)} className={inputClass}>{uploadSourceKinds.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select></label><label className="space-y-1 text-xs text-slate-400">Local file<input type="file" accept={sourceAccept} onChange={(event) => { const file = event.target.files?.[0] || null; setSourceFile(file); if (file && form.backend === 'external_import' && sourceKind === 'structure_upload') update('importIds', []); }} className={inputClass} /></label><label className="space-y-1 text-xs text-slate-400">{sourceKind === 'protein_sequence' ? 'Target ID' : 'Optional source label'}<input value={sourceTargetId} onChange={(event) => setSourceTargetId(event.target.value)} className={inputClass} /></label><button type="button" disabled={!sourceFile || register.isPending} onClick={() => sourceFile && register.mutate({ file: sourceFile, kind: sourceKind })} className="self-end rounded-lg bg-orange-500 px-4 py-2 text-sm font-semibold text-slate-950 disabled:opacity-40">Register</button></div>
                            {sourceKind === 'structure_upload' && <label className="block max-w-sm space-y-1 text-xs text-slate-400">Reference state label<input value={sourceState} onChange={(event) => setSourceState(event.target.value)} className={inputClass} /></label>}
                            {sourceKind === 'confornets_state' && <div className="grid max-w-2xl gap-3 sm:grid-cols-2"><label className="space-y-1 text-xs text-slate-400">Transfer-state kind<select value={transferKind} onChange={(event) => setTransferKind(event.target.value as typeof transferKind)} className={inputClass}><option value="confornet_state">ConforNet state</option><option value="mse_state">MSE state</option></select></label><label className="space-y-1 text-xs text-slate-400">Source test cases<input value={sourceTestCases} onChange={(event) => setSourceTestCases(event.target.value)} className={inputClass} /></label></div>}
                            {sourceKind === 'protein_sequence' && <section className="rounded-xl border border-sky-500/25 bg-sky-500/5 p-3" aria-label="Paste protein sequence"><div className="flex items-center justify-between gap-2"><h4 className="text-sm font-medium text-sky-100">Paste protein sequence</h4><span className="text-xs text-slate-500">{pastedSequence.replace(/\s+/g, '').length.toLocaleString()} residues</span></div><textarea value={pastedSequence} onChange={(event) => setPastedSequence(event.target.value)} rows={5} spellCheck={false} className={`${inputClass} mt-3 font-mono text-xs`} placeholder="MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIFAGKQLEDGRTLSDYNIQKESTLHLVLRLRGG" /><button type="button" disabled={!pastedSequence.trim() || register.isPending} onClick={registerPastedSequence} className="mt-3 rounded-lg border border-sky-400/40 px-3 py-2 text-sm text-sky-100 disabled:opacity-40">Register and select sequence</button></section>}
                            {sourceKind === 'complex_snapshot' && <details className="rounded-xl border border-slate-800 bg-slate-950/40 p-3"><summary className="cursor-pointer text-sm font-medium text-slate-300">Complete-complex snapshot editor</summary><textarea value={snapshotEditor} onChange={(event) => setSnapshotEditor(event.target.value)} rows={8} spellCheck={false} className={`${inputClass} mt-3 font-mono text-xs`} placeholder='{"schema_name":"cm_complex_snapshot",...}' /><button type="button" disabled={!snapshotEditor.trim() || register.isPending} onClick={registerSnapshotEditor} className="mt-3 rounded-lg border border-orange-400/40 px-3 py-2 text-sm text-orange-200 disabled:opacity-40">Validate and register snapshot</button></details>}
                        </div>}
                        {activeSourceTab === 'runs' && <div id="cm-source-panel-runs" role="tabpanel" aria-labelledby="cm-source-tab-runs" className="mt-4 space-y-3">
                            <div className="rounded-xl border border-sky-500/20 bg-sky-500/5 p-3 text-xs leading-5 text-sky-100">Completed artifacts remain discoverable here, but they become CM input authority only after you explicitly register one artifact.</div>
                            <label className="block max-w-sm space-y-1 text-xs text-slate-400">Upload source type<select aria-label="CM upload source type" value={sourceKind} onChange={(event) => setSourceKind(event.target.value as CmSourceKind)} className={inputClass}>{uploadSourceKinds.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select></label>
                            {reusableRuns.isLoading && <p className="text-sm text-slate-500">Loading your completed runs…</p>}
                            {reusableRuns.isError && <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">{cmApiError(reusableRuns.error, 'Unable to load your completed runs.')}</div>}
                            {!reusableRuns.isLoading && !reusableRuns.isError && !reusableRuns.data?.length && <div className="rounded-xl border border-dashed border-slate-800 p-6 text-center text-sm text-slate-500">No completed reusable runs are available.</div>}
                            {reusableRuns.data?.map((run) => <article key={runIdentity(run)} className="rounded-xl border border-slate-800 bg-slate-950/30 p-3">
                                <div className="flex flex-wrap items-start justify-between gap-2"><div><h4 className="text-sm font-medium text-white">{runLabel(run)}</h4><p className="mt-1 text-xs text-slate-500">{run.workflow} · {run.status}{run.completed_at ? ` · completed ${run.completed_at}` : ''}</p></div><span className="font-mono text-[11px] text-slate-600">{runIdentity(run)}</span></div>
                                <div className="mt-3 space-y-2">{run.artifacts.map((artifact) => <div key={artifact.artifact_id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 p-3"><div className="min-w-0"><div className="truncate text-sm text-slate-200">{artifactLabel(artifact)}</div><div className="mt-1 text-[11px] leading-5 text-slate-500">{artifact.format} · {artifact.sha256} · model {artifact.model_id || '—'} · sample {artifact.sample_id || '—'} · chain {(artifact.chain_ids || []).join(', ') || '—'} · entity {(artifact.entity_ids || []).join(', ') || '—'}</div></div><button type="button" disabled={registerRunArtifactMutation.isPending || artifact.available === false} onClick={() => registerRunArtifactMutation.mutate({ run, artifact })} className="shrink-0 rounded-lg border border-sky-400/40 px-3 py-2 text-xs text-sky-100 disabled:opacity-40">Use {artifactLabel(artifact)}</button></div>)}</div>
                            </article>)}
                        </div>}
                        {activeSourceTab === 'rcsb' && <div id="cm-source-panel-rcsb" role="tabpanel" aria-labelledby="cm-source-tab-rcsb" className="mt-4 rounded-xl border border-violet-500/25 bg-violet-500/5 p-3">
                            <h4 className="text-sm font-medium text-violet-100">RCSB PDB tie-in</h4>
                            <p className="mt-1 text-xs text-slate-400">Search the RCSB catalogue, inspect entry metadata, select the exact model/sample/chain/entity context, then register the immutable mmCIF.</p>
                            <div className="mt-3 flex max-w-xl gap-2"><input aria-label="RCSB accession or keyword" value={rcsbQuery} onChange={(event) => setRcsbQuery(event.target.value)} onKeyDown={(event) => { if (event.key === 'Enter') searchRcsbMutation.mutate(); }} placeholder="4HHB or deoxyhaemoglobin" className={inputClass} /><button type="button" disabled={searchRcsbMutation.isPending || rcsbQuery.trim().length < 2} onClick={() => searchRcsbMutation.mutate()} className="shrink-0 rounded-lg border border-violet-400/40 px-3 py-2 text-sm text-violet-100 disabled:opacity-40">{searchRcsbMutation.isPending ? 'Searching…' : 'Search RCSB'}</button></div>
                            {rcsbSearchResults && <div className="mt-4 space-y-2" aria-label="RCSB search results">{rcsbSearchResults.results.length ? rcsbSearchResults.results.map((entry) => <article key={entry.accession} className="rounded-xl border border-slate-800 bg-slate-950/30 p-3"><div className="flex flex-wrap items-start justify-between gap-3"><div><h5 className="text-sm font-medium text-white">{entry.title}</h5><p className="mt-1 text-xs text-slate-400">{entry.accession} · {entry.method || 'method unavailable'} · resolution {entry.resolution ?? '—'} Å · {entry.organism || 'organism unavailable'} · released {entry.release_date || '—'}</p></div><button type="button" onClick={() => selectRcsbEntry(entry)} className="shrink-0 rounded-lg border border-violet-400/40 px-3 py-2 text-xs text-violet-100">Select {entry.accession}</button></div></article>) : <p className="text-sm text-slate-500">No RCSB entries matched this search.</p>}</div>}
                            {selectedRcsbEntry && <div className="mt-4 rounded-xl border border-violet-400/30 bg-violet-500/5 p-3"><div className="text-xs font-semibold text-violet-100">Selected entry: {selectedRcsbEntry.accession}</div><div className="mt-1 text-xs text-slate-400">{selectedRcsbEntry.title} · {selectedRcsbEntry.method || 'method unavailable'} · {selectedRcsbEntry.organism || 'organism unavailable'}</div><div className="mt-3 grid gap-3 sm:grid-cols-2"><label className="space-y-1 text-xs text-slate-400">Model<select aria-label="RCSB model" value={rcsbModelId} onChange={(event) => setRcsbModelId(event.target.value)} className={inputClass}><option value="">Select model…</option>{selectedRcsbEntry.models.map((model) => <option key={model.model_id} value={model.model_id}>{model.label || `Model ${model.model_id}`}</option>)}</select></label><label className="space-y-1 text-xs text-slate-400">Sample<select aria-label="RCSB sample" value={rcsbSampleId} onChange={(event) => setRcsbSampleId(event.target.value)} className={inputClass}><option value="">Select sample…</option>{selectedRcsbEntry.samples.map((sample) => <option key={sample.sample_id} value={sample.sample_id}>{sample.label || sample.sample_id}</option>)}</select></label><label className="space-y-1 text-xs text-slate-400">Chain<select aria-label="RCSB chain" value={rcsbChainId} onChange={(event) => setRcsbChainId(event.target.value)} className={inputClass}><option value="">Select chain…</option>{selectedRcsbEntry.chains.map((chain) => <option key={chain.chain_id} value={chain.chain_id}>{chain.label || chain.chain_id} · entity {chain.entity_id}</option>)}</select></label><label className="space-y-1 text-xs text-slate-400">Entity<select aria-label="RCSB entity" value={rcsbEntityId} onChange={(event) => setRcsbEntityId(event.target.value)} className={inputClass}><option value="">Select entity…</option>{selectedRcsbEntry.entities.map((entity) => <option key={entity.entity_id} value={entity.entity_id}>{entity.label || entity.entity_id} · {entity.entity_type}</option>)}</select></label></div><div className="mt-3 flex flex-wrap items-center justify-between gap-3"><span className="text-xs text-slate-400">{rcsbSelectionSummary}</span><button type="button" disabled={!rcsbSelectionReady || registerRcsbSelectionMutation.isPending} onClick={() => registerRcsbSelectionMutation.mutate()} className="rounded-lg border border-violet-400/40 px-3 py-2 text-sm text-violet-100 disabled:opacity-40">{registerRcsbSelectionMutation.isPending ? 'Registering…' : 'Register selected RCSB mmCIF'}</button></div></div>}
                            <div className="mt-4 space-y-2">{tabSources.length ? tabSources.map((source) => <button key={source.source_id} type="button" onClick={() => selectSource(source)} aria-pressed={selectedSourceId === source.source_id} className={`w-full rounded-xl border p-3 text-left ${selectedSourceId === source.source_id ? 'border-orange-400/60 bg-orange-500/10' : 'border-slate-800 bg-slate-950/30'}`}><span className="block text-sm font-medium text-white">{source.source_id}</span><span className="mt-1 block text-[11px] text-slate-400">{sourceCardAuthority(source)}</span></button>) : <div className="rounded-lg border border-dashed border-violet-500/20 p-3 text-xs text-slate-500">No registered RCSB sources are available.</div>}</div>
                        </div>}
                        {activeSourceTab === 'cached' && <div id="cm-source-panel-cached" role="tabpanel" aria-labelledby="cm-source-tab-cached" className="mt-4 space-y-2">{tabSources.length ? tabSources.map((source) => <button key={source.source_id} type="button" onClick={() => selectSource(source)} aria-pressed={selectedSourceId === source.source_id} className={`w-full rounded-xl border p-3 text-left ${selectedSourceId === source.source_id ? 'border-orange-400/60 bg-orange-500/10' : 'border-slate-800 bg-slate-950/30'}`}><span className="block text-sm font-medium text-white">{source.source_id}</span><span className="mt-1 block text-[11px] text-slate-400">{sourceCardAuthority(source)}</span></button>) : <div className="rounded-xl border border-dashed border-slate-800 p-6 text-center text-sm text-slate-500">No compatible sources are available in this view.</div>}</div>}
                        {sources.isError && <div role="alert" className="mt-4 rounded-xl border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">{cmApiError(sources.error, 'Unable to load the authenticated source registry.')}</div>}
                    </section>
                    <section className={cardClass}>
                        <div className="mt-4 space-y-3" aria-label="Registered source inventory">
                            <label className="block text-xs">Search registered source IDs<input aria-label="Search registered source IDs" value={sourceSearch} onChange={(event) => { setSourceSearch(event.target.value); setSourceCursors([]); }} className={inputClass} /></label>
                            <label className="block text-xs">Inventory source kind<select aria-label="Inventory source kind" value={sourceFilter} onChange={(event) => { setSourceFilter(event.target.value as CmSourceKind | ''); setSourceCursors([]); }} className={inputClass}><option value="">All source kinds</option>{SOURCE_KINDS.map((kind) => <option key={kind.value} value={kind.value}>{kind.label}</option>)}<option value="confornets_checkpoint">Managed checkpoint</option></select></label>
                            <div className="flex gap-3"><button type="button" disabled={!sourceCursors.length || sources.isFetching} onClick={() => setSourceCursors((current) => current.slice(0, -1))}>Previous sources</button><button type="button" disabled={!sources.data?.next_cursor || sources.isFetching} onClick={() => setSourceCursors((current) => [...current, sources.data!.next_cursor!])}>Next sources</button></div>
                            <details><summary className="cursor-pointer text-xs">Complete page inventory</summary><ul className="mt-2 space-y-2">{sources.data?.sources.map((source) => <li key={source.source_id} className="text-xs"><span>{source.source_kind} · {sourceLabel(source)}</span><button type="button" className="ml-2" onClick={() => setInspectedSourceId(source.source_id)}>Inspect {source.source_id}</button></li>)}</ul></details>
                            {inspectedSource && <details open><summary className="text-xs">Exact source detail: {inspectedSource.source_id}</summary><pre className="max-h-64 overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify({ metadata: inspectedSource.metadata, authority_receipt: inspectedSource.authority_receipt }, null, 2)}</pre></details>}
                            <p className="text-xs text-slate-500">Selected sources remain available outside the current page and search. Use the native scientific selectors for checkpoints, configurations, references, and transfer states.</p>
                        </div>
                    </section>

                </div>
                <div className="min-w-0 space-y-5 self-start" data-cm-launcher-column="science-preview">
                    <section className={`${cardClass}`} aria-labelledby="cm-science-heading">
                        <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-orange-300">2</p><h3 id="cm-science-heading" className="mt-1 font-semibold text-white">Scientific controls</h3><p className="mt-1 text-xs text-slate-500">One workflow and backend authority</p>
                        <div className="mt-4 grid gap-2 sm:grid-cols-2">
                            {([
                                ['protenix_v2_ensemble', 'Complete-complex ensemble', 'Target × seed × sample'],
                                ['opendde_v2_ensemble', 'OpenDDE v2 ensemble', 'Unbiased v2 Target × seed × sample'],
                                ['bioemu2_ensemble', 'BioEmu2 (All-Atom Ensemble)', 'All-atom sampling + physicality'],
                                ['confornets', 'Canonical ConforNets', 'One explicit seed and chain'],
                                ['external_import', 'Immutable import', 'One registered protein mmCIF'],
                            ] as const).map(([value, title, detail]) => <button key={value} type="button" onClick={() => backendChanged(value)} aria-pressed={form.backend === value} className={`rounded-xl border p-3 text-left ${form.backend === value ? 'border-orange-400/60 bg-orange-500/10' : 'border-slate-800 bg-slate-950/30 hover:border-slate-700'}`}><span className="text-sm font-medium text-white">{title}</span><span className="mt-1 block text-xs text-slate-500">{detail}</span></button>)}
                        </div>
                        {(form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') && <div className="mt-4 space-y-4">
                            <div className="grid gap-4 md:grid-cols-2"><label className="space-y-1 text-sm">Ordered seeds<input value={form.seeds} onChange={(event) => update('seeds', event.target.value)} className={inputClass} inputMode="numeric" /></label><label className="space-y-1 text-sm">Samples per seed<span className="flex items-center gap-3"><input type="range" min={1} max={100} value={form.samples} onChange={(event) => update('samples', Number(event.target.value))} className="w-full accent-orange-500" /><output className="w-10 text-right text-white">{form.samples}</output></span></label><label className="space-y-1 text-sm md:col-span-2">Feature policy<select value={form.featureMode} onChange={(event) => update('featureMode', event.target.value as CmFeaturePolicy['mode'])} className={inputClass}><option value="regenerate_mutated_protein_v1">Regenerate changed protein</option><option value="paired_regenerate_changed_protein_v1">Regenerate matched WT and mutant</option><option value="features_disabled_control_v1">Feature-disabled control</option></select></label></div>
                            {form.backend === 'protenix_v2_ensemble' ? <div className="grid gap-2 sm:grid-cols-3">{([['proteinMsa', 'Protein MSA'], ['templates', 'Templates'], ['rnaMsa', 'RNA MSA']] as const).map(([key, label]) => <label key={key} className="flex items-center gap-2 rounded-lg border border-slate-800 p-3 text-sm"><input type="checkbox" checked={form[key]} onChange={(event) => update(key, event.target.checked)} className={checkClass} />{label}</label>)}</div> : <div className="space-y-2"><label className="flex items-center gap-2 rounded-lg border border-slate-800 p-3 text-sm"><input type="checkbox" checked={form.proteinMsa} onChange={(event) => update('proteinMsa', event.target.checked)} className={checkClass} />Protein MSA (controller-prepared Neurosnap / ColabFold)</label><p className="text-xs text-slate-500">OpenDDE v2 CM runs unbiased with templates and RNA MSA disabled (--use_template false --use_rna_msa false).</p></div>}
                            <HostedMsaControls value={form.msaSettings} onChange={value => update('msaSettings', value)} />
                            {form.backend === 'protenix_v2_ensemble' && form.rnaMsa && <p role="alert">RNA MSA is selected and preserved, but is not supported by the hosted protein-MSA consumer. Execution will reject this selection; it is never silently disabled.</p>}
                            {comparisonControls}
                        </div>}
                        {form.backend === 'bioemu2_ensemble' && <div className="mt-4 space-y-4" data-bioemu2-controls="true">
                            <div className="grid gap-4 md:grid-cols-2">
                                <label className="space-y-1 text-sm md:col-span-2">Sampling workflow<select aria-label="BioEmu2 sampling workflow" value={form.bioemu2SamplingKind} onChange={(event) => { const nextKind = event.target.value as CmBioEmu2SamplingKind; setForm((current) => ({ ...current, bioemu2SamplingKind: nextKind, bioemu2Mode: nextKind === 'propagation' ? 'equilibrium' : current.bioemu2Mode })); }} className={inputClass}><option value="equilibrium">Equilibrium / Structure</option><option value="propagation">Time-lagged propagation</option></select></label>
                                <label className="space-y-1 text-sm">Ordered seeds<input aria-label="Ordered seeds" value={form.seeds} onChange={(event) => update('seeds', event.target.value)} className={inputClass} inputMode="numeric" /></label>
                                <label className="space-y-1 text-sm">Samples per seed<span className="flex items-center gap-3"><input aria-label="Samples per seed" type="range" min={1} max={100} value={form.samples} onChange={(event) => update('samples', Number(event.target.value))} className="w-full accent-orange-500" /><output className="w-10 text-right text-white">{form.samples}</output></span></label>
                                <label className="space-y-1 text-sm">Mode<select aria-label="BioEmu2 mode" value={form.bioemu2SamplingKind === 'propagation' ? 'equilibrium' : form.bioemu2Mode} disabled={form.bioemu2SamplingKind === 'propagation'} onChange={(event) => update('bioemu2Mode', event.target.value as CmBioEmu2Mode)} className={inputClass}><option value="equilibrium">Equilibrium sampling</option><option value="structure">Structure prediction</option></select>{form.bioemu2SamplingKind === 'propagation' && <span className="block text-[11px] text-indigo-200">Locked to equilibrium mode for time-lagged propagation.</span>}</label>
                                <label className="space-y-1 text-sm">Sampler preset<select aria-label="BioEmu2 sampler preset" value={form.bioemu2SamplerPreset} onChange={(event) => update('bioemu2SamplerPreset', event.target.value as CmBioEmu2SamplerPreset)} className={inputClass}><option value="default">Default</option><option value="physicality">Physicality steering</option></select></label>
                                <label className="space-y-1 text-sm">Denoising steps<input aria-label="BioEmu2 denoising steps" type="number" min={1} max={2000} step={1} value={form.bioemu2NumSteps} onChange={(event) => update('bioemu2NumSteps', Number(event.target.value))} className={inputClass} /></label>
                                <label className="space-y-1 text-sm">Batch size<input aria-label="BioEmu2 batch size" type="number" min={1} max={128} step={1} value={form.bioemu2BatchSize} onChange={(event) => update('bioemu2BatchSize', Number(event.target.value))} className={inputClass} /></label>
                                <label className="space-y-1 text-sm">Precision<select aria-label="BioEmu2 precision" value={form.bioemu2Precision} onChange={(event) => update('bioemu2Precision', event.target.value as CmBioEmu2Precision)} className={inputClass}><option value="bf16-mixed">bf16-mixed</option><option value="32-true">32-true</option></select></label>
                                <label className="space-y-1 text-sm">Physicality check mode<select aria-label="BioEmu2 physicality check mode" value={form.bioemu2PhysicalityFilterMode} onChange={(event) => update('bioemu2PhysicalityFilterMode', event.target.value as CmBioEmu2PhysicalityMode)} className={inputClass}><option value="high_quality">High quality</option><option value="high_quality_per_residue">High quality per residue</option><option value="no_violations">No violations</option><option value="no_filter">No filter</option></select><span className="block text-[11px] text-slate-500">All generated frames are retained in the ensemble with physicality status annotations.</span></label>
                            </div>
                            {form.bioemu2SamplingKind === 'propagation' && (
                                <div className="space-y-3 rounded-xl border border-indigo-500/30 bg-indigo-500/5 p-3" data-bioemu2-propagation-controls="true">
                                    <div>
                                        <h4 className="text-sm font-medium text-white">Time-lagged propagation &amp; rollouts</h4>
                                        <p className="text-xs text-slate-400">Condition propagation on verified registered mmCIF starting conformations (x0), including promoted prior CM equilibrium candidates.</p>
                                    </div>
                                    <div className="grid gap-3 md:grid-cols-2">
                                        <label className="space-y-1 text-sm">Propagation mode
                                            <select aria-label="BioEmu2 propagation mode" value={form.bioemu2PropagationMode} onChange={(event) => update('bioemu2PropagationMode', event.target.value as CmBioEmu2PropagationMode)} className={inputClass}>
                                                <option value="endpoints">Endpoints (single lag step)</option>
                                                <option value="rollout">Sequential rollout (multi-step)</option>
                                            </select>
                                        </label>
                                        <label className="space-y-1 text-sm">Lag time (ns)
                                            <input aria-label="BioEmu2 lag time (ns)" type="number" min={0.001} max={1000000} step="any" value={Number.isFinite(form.bioemu2LagTimeNs) ? form.bioemu2LagTimeNs : ''} onChange={(event) => update('bioemu2LagTimeNs', event.target.value === '' ? Number.NaN : Number(event.target.value))} className={inputClass} />
                                        </label>
                                        {form.bioemu2PropagationMode === 'rollout' && (
                                            <label className="space-y-1 text-sm md:col-span-2">Rollout steps
                                                <input aria-label="BioEmu2 rollout steps" type="number" min={1} max={2000} step={1} value={Number.isFinite(form.bioemu2RolloutSteps) ? form.bioemu2RolloutSteps : ''} onChange={(event) => update('bioemu2RolloutSteps', event.target.value === '' ? Number.NaN : Number(event.target.value))} className={inputClass} />
                                                <span className="block text-[11px] text-slate-400">≥ 11 steps yields 12+ frames (including step 0) for BioModStack Stats Toolkit convergence diagnostics.</span>
                                            </label>
                                        )}
                                    </div>
                                    <div className="space-y-2" data-bioemu2-x0-picker="true">
                                        <label className="block space-y-1 text-sm">Starting conformations (x0)
                                            <select
                                                multiple
                                                aria-label="Starting conformations (x0)"
                                                value={form.bioemu2X0Ids}
                                                onChange={(event) => update(
                                                    'bioemu2X0Ids',
                                                    Array.from(event.target.selectedOptions, (option) => option.value).slice(0, 64),
                                                )}
                                                className={`${inputClass} min-h-24`}
                                            >
                                                {structureSources.map((source) => (
                                                    <option key={source.source_id} value={source.source_id}>
                                                        {x0SourceOptionLabel(source)}
                                                    </option>
                                                ))}
                                            </select>
                                            <span className="block text-[11px] text-slate-400">Select 1 to 64 registered mmCIF structure uploads or prior CM equilibrium structure artifacts.</span>
                                        </label>
                                        {structureSources.length === 0 && (
                                            <p className="text-xs text-amber-200">No registered mmCIF starting conformations available yet. Upload an mmCIF or register a prior run artifact in Source browser.</p>
                                        )}
                                        {form.bioemu2X0Ids.length > 0 && (
                                            <div className="flex flex-wrap gap-1.5" data-bioemu2-x0-selected="true">
                                                {form.bioemu2X0Ids.map((id, idx) => {
                                                    const matched = structureSources.find((source) => source.source_id === id);
                                                    return (
                                                        <span key={id} className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-400/40 bg-slate-950/70 px-2 py-1 text-[11px] text-indigo-100">
                                                            <span>x0 #{idx + 1}: {matched ? x0SourceOptionLabel(matched) : id}</span>
                                                            <button
                                                                type="button"
                                                                aria-label={`Remove x0 ${id}`}
                                                                onClick={() => update('bioemu2X0Ids', form.bioemu2X0Ids.filter((item) => item !== id))}
                                                                className="text-rose-300 hover:text-rose-200"
                                                            >
                                                                ×
                                                            </button>
                                                        </span>
                                                    );
                                                })}
                                            </div>
                                        )}
                                    </div>
                                </div>
                            )}
                            <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-800 p-3 text-sm"><input type="checkbox" aria-label="Compute pairwise CA-RMSD" checked={form.bioemu2ComputePairwiseRmsd} onChange={(event) => update('bioemu2ComputePairwiseRmsd', event.target.checked)} className={checkClass} />Compute pairwise CA-RMSD (for controller Stats Toolkit MDS)</label>
                            <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3" data-bioemu2-contacts-editor="true">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <div><h4 className="text-sm font-medium text-white">Contact conditioning</h4><p className="text-xs text-slate-500">Optional declarative inter-residue distance constraints (Å).</p></div>
                                    <button type="button" onClick={addBioEmu2Contact} className="rounded-lg border border-orange-400/40 px-3 py-1.5 text-xs font-medium text-orange-200 hover:border-orange-400">Add contact</button>
                                </div>
                                {form.bioemu2Contacts.length === 0 ? (
                                    <p className="text-xs text-slate-500">No contact constraints configured.</p>
                                ) : (
                                    <div className="space-y-2">
                                        {form.bioemu2Contacts.map((row, idx) => (
                                            <div key={row.id} data-bioemu2-contact-row={idx} className="grid gap-2 rounded-lg border border-slate-800 bg-slate-900/60 p-2.5 sm:grid-cols-6">
                                                <label className="space-y-1 text-[11px] text-slate-400">Chain A<input aria-label={`Contact ${idx + 1} chain A`} value={row.chain_a} onChange={(event) => updateBioEmu2Contact(row.id, 'chain_a', event.target.value)} className={inputClass} /></label>
                                                <label className="space-y-1 text-[11px] text-slate-400">Residue A<input aria-label={`Contact ${idx + 1} residue A`} type="number" min={1} step={1} value={row.residue_a} onChange={(event) => updateBioEmu2Contact(row.id, 'residue_a', event.target.value)} className={inputClass} /></label>
                                                <label className="space-y-1 text-[11px] text-slate-400">Chain B<input aria-label={`Contact ${idx + 1} chain B`} value={row.chain_b} onChange={(event) => updateBioEmu2Contact(row.id, 'chain_b', event.target.value)} className={inputClass} /></label>
                                                <label className="space-y-1 text-[11px] text-slate-400">Residue B<input aria-label={`Contact ${idx + 1} residue B`} type="number" min={1} step={1} value={row.residue_b} onChange={(event) => updateBioEmu2Contact(row.id, 'residue_b', event.target.value)} className={inputClass} /></label>
                                                <label className="space-y-1 text-[11px] text-slate-400">Max dist (Å)<input aria-label={`Contact ${idx + 1} max distance (Å)`} type="number" min={0.1} max={200} step={0.5} value={row.max_distance_angstrom} onChange={(event) => updateBioEmu2Contact(row.id, 'max_distance_angstrom', event.target.value)} className={inputClass} /></label>
                                                <div className="flex items-end gap-1.5">
                                                    <label className="min-w-0 flex-1 space-y-1 text-[11px] text-slate-400">Min dist (Å)<input aria-label={`Contact ${idx + 1} min distance (Å)`} type="number" min={0} max={200} step={0.5} placeholder="Opt" value={row.min_distance_angstrom} onChange={(event) => updateBioEmu2Contact(row.id, 'min_distance_angstrom', event.target.value)} className={inputClass} /></label>
                                                    <button type="button" aria-label={`Remove contact ${idx + 1}`} onClick={() => removeBioEmu2Contact(row.id)} className="rounded-lg border border-red-500/40 px-2.5 py-2 text-xs text-red-200 hover:border-red-400">Remove</button>
                                                </div>
                                            </div>
                                        ))}
                                    </div>
                                )}
                            </div>
                            <label className="block space-y-1 text-sm">Feature policy<select value={form.featureMode} onChange={(event) => update('featureMode', event.target.value as CmFeaturePolicy['mode'])} className={inputClass}><option value="regenerate_mutated_protein_v1">Regenerate changed protein</option><option value="paired_regenerate_changed_protein_v1">Regenerate matched WT and mutant</option><option value="features_disabled_control_v1">Feature-disabled control</option></select></label>
                            <label className="flex items-center gap-2 rounded-lg border border-slate-800 p-3 text-sm"><input type="checkbox" checked={form.proteinMsa} onChange={(event) => update('proteinMsa', event.target.checked)} className={checkClass} />Protein MSA (via BMS MSA policy)</label>
                            <HostedMsaControls value={form.msaSettings} onChange={value => update('msaSettings', value)} />
                            {comparisonControls}
                        </div>}
                        {form.backend === 'confornets' && <div className="mt-4 space-y-4">
                            <HostedMsaControls value={form.msaSettings} onChange={value => update('msaSettings', value)} />
                            <div className="grid gap-4 md:grid-cols-2"><label className="space-y-1 text-sm">Task<select value={form.task} onChange={(event) => taskChanged(event.target.value as CmTask)} className={inputClass}><option value="diversity">Diversity</option><option value="mse">Reference-guided MSE</option><option value="transfer">Transfer state</option></select></label><label className="space-y-1 text-sm">Explicit seed<input type="number" value={form.seeds} onChange={(event) => update('seeds', event.target.value)} className={inputClass} /></label><label className="space-y-1 text-sm">Diffusion samples per network checkpoint<span className="flex items-center gap-3"><input type="range" min={1} max={100} value={form.samples} onChange={(event) => update('samples', Number(event.target.value))} className="w-full accent-orange-500" /><output className="w-10 text-right text-white">{form.samples}</output></span></label>{form.task === 'diversity' && <label className="space-y-1 text-sm">Returned outputs<input type="number" min={1} max={candidatePoolCount} value={form.outputCount ?? ''} placeholder="Full pool" onChange={(event) => update('outputCount', event.target.value === '' ? null : Number(event.target.value))} className={inputClass} /><span className="block text-xs text-slate-500">{form.outputCount === null ? 'Legacy full-pool behavior is preserved.' : `Selected from ${candidatePoolCount.toLocaleString()} configured run/checkpoint/network/sample candidates.`}</span></label>}</div>
                            {(form.task === 'diversity' || form.task === 'mse') && <div className="grid gap-4 md:grid-cols-2"><label className="space-y-1 text-sm">Runs<input type="number" min={1} value={form.runs} onChange={(event) => update('runs', Number(event.target.value))} className={inputClass} /></label>{form.task === 'diversity' && <label className="space-y-1 text-sm">Scientific ConforNet count (k)<input type="number" min={2} value={form.networks} onChange={(event) => update('networks', Number(event.target.value))} className={inputClass} /></label>}{form.task === 'diversity' && <label className="space-y-1 text-sm">Saved steps<input value={form.savedSteps} onChange={(event) => update('savedSteps', event.target.value)} className={inputClass} /></label>}<label className="space-y-1 text-sm">Maximum step index<input type="number" min={1} value={form.maxSteps} onChange={(event) => update('maxSteps', Number(event.target.value))} className={inputClass} /></label></div>}
                            {form.task === 'mse' && <label className="block space-y-1 text-sm">One or two registered references<select multiple value={form.referenceIds} onChange={(event) => update('referenceIds', Array.from(event.target.selectedOptions, (option) => option.value).slice(0, 2))} className={`${inputClass} min-h-24`}>{structureSources.map((source) => <option key={source.source_id} value={source.source_id}>{sourceLabel(source)}</option>)}</select></label>}
                            {form.task === 'transfer' && <label className="block space-y-1 text-sm">Registered transfer state<select value={form.transferId} onChange={(event) => update('transferId', event.target.value)} className={inputClass}><option value="">Select…</option>{byKind('confornets_state').map((source) => <option key={source.source_id} value={source.source_id}>{sourceLabel(source)}</option>)}</select></label>}
                            {comparisonControls}
                        </div>}
                        {form.backend === 'external_import' && <div className="mt-4 rounded-xl border border-sky-500/20 bg-sky-500/5 p-3 text-sm text-sky-100"><strong>External import accepts registered mmCIF handles only.</strong><p className="mt-1 text-xs leading-5 text-slate-400">Snapshot and residue identity are derived server-side from immutable staged bytes. Ambiguous structures fail closed.</p></div>}
                        <div className="mt-4 rounded-xl border border-cyan-500/20 bg-cyan-500/5 p-3" data-model-integration="pytorch_frustratometer">
                            <label className="flex cursor-pointer items-start gap-2.5 text-sm text-slate-100">
                                <input
                                    type="checkbox"
                                    aria-label="Run PyTorch Frustratometer"
                                    checked={form.frustratometerEnabled}
                                    onChange={(event) => {
                                        const enabled = event.target.checked;
                                        setForm((current) => ({
                                            ...current,
                                            frustratometerEnabled: enabled,
                                            stateComparisonMode: enabled ? current.stateComparisonMode : 'off',
                                        }));
                                    }}
                                    className={`${checkClass} mt-0.5`}
                                />
                                <span>
                                    <span className="block font-medium text-white">Run PyTorch Frustratometer</span>
                                    <span className="block text-xs text-slate-400">
                                        {form.frustratometerEnabled
                                            ? 'Post-hoc PyTorch Frustratometer scoring will run on the ensemble.'
                                            : 'Optional (off by default). Enable to compute post-hoc frustration landscapes, cross-conformer analysis, or state-landscape comparisons.'}
                                    </span>
                                </span>
                            </label>
                            {form.frustratometerEnabled && (
                                <div className="mt-3 space-y-3">
                                    {frustratometerConfigurationReady ? (
                                        <>
                                            <FrustratometerSettingsPanel
                                                value={form.frustratometerSettings}
                                                onChange={updateFrustratometerSettings}
                                                availableChains={inspectedChains}
                                                lockSingleresidueScan
                                                title="PyTorch Frustratometer settings"
                                            />
                                            <div className="grid gap-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3 sm:grid-cols-2">
                                                <label className="space-y-1 text-xs text-slate-300">
                                                    Max candidates to score
                                                    <input
                                                        aria-label="Max candidates to score"
                                                        type="number"
                                                        min={1}
                                                        step={1}
                                                        value={form.frustratometerMaxCandidates ?? ''}
                                                        placeholder="All candidates"
                                                        onChange={(event) => {
                                                            const raw = event.target.value.trim();
                                                            update('frustratometerMaxCandidates', raw === '' ? null : Number(raw));
                                                        }}
                                                        className={inputClass}
                                                    />
                                                    <span className="block text-[11px] text-slate-500">Leave blank to score all candidates. Set a positive integer to cap candidate fanout.</span>
                                                </label>
                                                {form.frustratometerMaxCandidates !== null && (
                                                    <label className="space-y-1 text-xs text-slate-300">
                                                        Candidate selection mode
                                                        <select
                                                            aria-label="Selection mode"
                                                            value={form.frustratometerSelectionMode}
                                                            onChange={(event) => update('frustratometerSelectionMode', event.target.value as 'evenly_spaced' | 'first_n')}
                                                            className={inputClass}
                                                        >
                                                            <option value="evenly_spaced">Evenly spaced</option>
                                                            <option value="first_n">First N</option>
                                                        </select>
                                                        <span className="block text-[11px] text-slate-500">Deterministic subset order over canonical ensemble candidates.</span>
                                                    </label>
                                                )}
                                                {form.backend === 'bioemu2_ensemble' && (
                                                    <label className="sm:col-span-2 flex cursor-pointer items-start gap-2.5 rounded-lg border border-slate-800 bg-slate-900/50 p-2.5 text-xs text-slate-200">
                                                        <input
                                                            type="checkbox"
                                                            aria-label="Exclude physicality-rejected frames from Frustratometer"
                                                            checked={form.frustratometerExcludePhysicalityRejected}
                                                            onChange={(event) => update('frustratometerExcludePhysicalityRejected', event.target.checked)}
                                                            className={`${checkClass} mt-0.5`}
                                                        />
                                                        <span>
                                                            <span className="block font-medium text-white">Exclude physicality-rejected frames from Frustratometer</span>
                                                            <span className="block text-[11px] text-slate-400">Opt-in filter (off by default). Rejected frames remain retained in the canonical ensemble; enabling this skips them during PyTorch Frustratometer scoring.</span>
                                                        </span>
                                                    </label>
                                                )}
                                            </div>
                                            {frustratometerSourceInspection.isFetching && (
                                                <p className="mt-2 text-xs text-cyan-100" role="status">Resolving exact source sequence identities…</p>
                                            )}
                                            {frustratometerSourceInspection.isError && (
                                                <div role="alert" className="mt-2 rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-200">
                                                    {cmApiError(frustratometerSourceInspection.error, 'PyTorch Frustratometer source inspection failed.')}
                                                </div>
                                            )}
                                            {!frustratometerInspectionSourceId && (
                                                <p className="mt-2 text-xs text-slate-400">Chain controls require one registered protein source. All-chain single-residue analysis remains available for this input.</p>
                                            )}
                                        </>
                                    ) : (
                                        <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-200">PyTorch Frustratometer integration configuration is loading or unavailable. Launch remains blocked.</div>
                                    )}
                                </div>
                            )}
                        </div>
                        {form.backend !== 'external_import' && <details className="mt-4 rounded-xl border border-slate-800 p-3">
                            <summary className="cursor-pointer text-sm font-medium text-slate-300">Advanced settings</summary>
                            {(form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') && <label className="mt-3 flex items-center gap-2 text-xs"><input type="checkbox" checked={form.defaultRuntime} onChange={(event) => update('defaultRuntime', event.target.checked)} className={checkClass} />Use installed runtime defaults</label>}
                            {!form.defaultRuntime && (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') && <div className="mt-3 grid gap-3 sm:grid-cols-2"><label className="space-y-1 text-xs text-slate-400">Recycling cycles<input type="number" min={1} value={form.nCycle} onChange={(event) => update('nCycle', Number(event.target.value))} className={inputClass} /></label><label className="space-y-1 text-xs text-slate-400">Sampling steps<input type="number" min={1} value={form.nStep} onChange={(event) => update('nStep', Number(event.target.value))} className={inputClass} /></label></div>}
                            {form.backend === 'opendde_v2_ensemble' && <div className="mt-3 grid gap-3 sm:grid-cols-2"><label className="space-y-1 text-xs text-slate-400">OpenDDE dtype<select aria-label="OpenDDE dtype" value={form.openddeDtype} onChange={(event) => update('openddeDtype', event.target.value as CmOpenDDEControls['dtype'])} className={inputClass}><option value="bf16">bf16</option><option value="fp32">fp32</option></select></label><label className="space-y-1 text-xs text-slate-400">Kernel mode<select aria-label="OpenDDE kernel mode" value={form.openddeKernelMode} onChange={(event) => update('openddeKernelMode', event.target.value as CmOpenDDEControls['kernel_mode'])} className={inputClass}><option value="auto">auto</option><option value="1">1 (OpenDDE-Kernel)</option><option value="0">0 (PyTorch fallback)</option></select></label><label className="space-y-1 text-xs text-slate-400">Numeric mode<select aria-label="OpenDDE numeric mode" value={form.openddeNumericMode} onChange={(event) => update('openddeNumericMode', event.target.value as CmOpenDDEControls['numeric_mode'])} className={inputClass}><option value="default">default</option><option value="compat">compat</option></select></label><label className="space-y-1 text-xs text-slate-400">Context-parallel GPUs<input aria-label="OpenDDE context-parallel GPUs" type="number" min={1} max={8} value={form.openddeCpSize} onChange={(event) => update('openddeCpSize', Number(event.target.value))} className={inputClass} /></label><label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={form.openddeLowMemory} onChange={(event) => update('openddeLowMemory', event.target.checked)} className={checkClass} />Low-memory kernel mode</label><label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={form.openddeDeterministic} onChange={(event) => update('openddeDeterministic', event.target.checked)} className={checkClass} />Deterministic kernels</label></div>}
                            {form.backend === 'bioemu2_ensemble' && (
                                <label className="mt-3 block max-w-xs space-y-1 text-xs text-slate-400">
                                    Matmul precision
                                    <select
                                        aria-label="BioEmu2 matmul precision"
                                        value={form.bioemu2MatmulPrecision}
                                        onChange={(event) => update('bioemu2MatmulPrecision', event.target.value as CmBioEmu2MatmulPrecision)}
                                        className={inputClass}
                                    >
                                        <option value="high">high</option>
                                        <option value="highest">highest</option>
                                        <option value="medium">medium</option>
                                    </select>
                                </label>
                            )}
                            {form.backend === 'confornets' && <>
                                {checkpointSources.length > 1 ? <label className="mt-3 block space-y-1 text-xs text-slate-400">Checkpoint authority<select value={form.checkpointId} onChange={(event) => update('checkpointId', event.target.value)} className={inputClass}><option value="">Select…</option>{checkpointSources.map((source) => <option key={source.source_id} value={source.source_id}>{sourceLabel(source)}</option>)}</select></label> : <div className="mt-3 rounded-lg border border-slate-800 p-3 text-xs"><span className="text-slate-500">Canonical checkpoint</span><div className="mt-1 text-slate-200">{checkpointSources[0] ? sourceLabel(checkpointSources[0]) : 'No registered checkpoint authority'}</div></div>}
                                <label className="mt-3 block space-y-1 text-xs text-slate-400">Registered ConforNets config<select aria-label="Registered ConforNets config" value={form.configId} onChange={(event) => update('configId', event.target.value)} className={inputClass}><option value="">Installed defaults</option>{byKind('confornets_config').map((source) => <option key={source.source_id} value={source.source_id}>{sourceLabel(source)}</option>)}</select></label>
                                <div className="mt-3 grid gap-3 sm:grid-cols-2"><label className="space-y-1 text-xs text-slate-400">Recycles<input type="number" min={0} value={form.numRecycles} onChange={(event) => update('numRecycles', Number(event.target.value))} className={inputClass} /></label><label className="space-y-1 text-xs text-slate-400">Diffusion steps<input type="number" min={1} value={form.numDiffusionSteps} onChange={(event) => update('numDiffusionSteps', Number(event.target.value))} className={inputClass} /></label><label className="space-y-1 text-xs text-slate-400">Learning rate<input type="number" min="0.0000001" step="0.0001" value={form.learningRate} onChange={(event) => update('learningRate', Number(event.target.value))} className={inputClass} /></label><label className="space-y-1 text-xs text-slate-400">Gradient clip<input type="number" min="0.0000001" value={form.gradientClip} onChange={(event) => update('gradientClip', Number(event.target.value))} className={inputClass} /></label></div>
                                <div className="mt-3 grid gap-2 sm:grid-cols-2">{([['skipMsa', 'Skip MSA'], ['computeConfidence', 'Compute confidence'], ['saveFullConfidence', 'Save full confidence'], ['computeEvaluation', 'Compute evaluation']] as const).map(([key, label]) => <label key={key} className="flex items-center gap-2 text-xs"><input type="checkbox" checked={form[key]} onChange={(event) => update(key, event.target.checked)} className={checkClass} />{label}</label>)}</div>
                            </>}
                            <p className="mt-3 text-xs text-slate-500">Backend identity, detector identity, benchmark IDs, and admission policy remain server-derived.</p>
                        </details>}
                    </section>

                    <section className={`${cardClass}`} aria-labelledby="cm-preview-heading">
                        <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-orange-300">4</p><h3 id="cm-preview-heading" className="mt-1 font-semibold text-white">Input preview</h3><p className="mt-1 text-xs text-slate-500">Resolved structure and selection context</p>
                        <div className="mt-4 overflow-hidden rounded-xl border border-slate-800 bg-slate-950/50">{sourcePreviewUrl ? <MolstarViewer structureUrl={sourcePreviewUrl} format="cif" height={340} hideControls label="Selected CM input preview" /> : <div className="flex h-[340px] items-center justify-center px-6 text-center text-sm text-slate-500">{selectedSource ? 'This immutable source has no browser-safe preview URL. Its identity remains available below.' : 'Select a structure source or choose a local mmCIF file to preview it.'}</div>}</div>
                        <div className="mt-4 grid gap-3 sm:grid-cols-2"><div className="rounded-xl border border-slate-800 p-3 text-xs"><span className="text-slate-500">Selected input</span><div className="mt-1 break-words text-white">{selectedSource?.source_id || sourceFile?.name || 'None'}</div></div><div className="rounded-xl border border-slate-800 p-3 text-xs"><span className="text-slate-500">Immutable provenance</span><div className="mt-1 break-all font-mono text-white">{selectedSource?.sha256 || 'Created after registration'}</div></div></div>
                        {selectedSource && <div className="mt-3 rounded-xl border border-slate-800 p-3 text-xs" aria-label="Preview source identity"><span className="text-slate-500">Server-owned source identity</span><div className="mt-1 break-words leading-5 text-slate-200">{selectedInputContext}</div></div>}
                        <div className="mt-4"><div className="text-xs text-slate-500">{form.backend === 'confornets' ? 'Server-canonical chain' : 'Retained source chains'}</div>{availableChainIds.length ? <div className="mt-2 flex flex-wrap gap-2">{availableChainIds.map((chainId) => <span key={chainId} className="rounded-lg border border-slate-800 px-3 py-2 text-xs text-slate-300">Chain {chainId}</span>)}</div> : <p className="mt-2 text-xs text-slate-500">Chain identities are derived after server-side source normalization.</p>}</div>
                        <p className="mt-4 rounded-lg border border-sky-500/20 bg-sky-500/5 p-3 text-xs leading-5 text-sky-100">{CM_SCIENTIFIC_LIMIT}</p>
                    </section>
                </div>
            </div>

            <section className={`${cardClass} ${planningWarning ? 'border-amber-500/40' : ''}`} aria-labelledby="cm-summary-heading">
                <div className="flex flex-wrap items-start justify-between gap-3"><div><p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-orange-300">5</p><h3 id="cm-summary-heading" className="mt-1 font-semibold text-white">Pre-submit summary</h3><p className="mt-1 text-xs text-slate-500">Effective request</p></div><span className={`rounded-full px-3 py-1 text-xs font-medium ${validationErrors.length ? 'bg-red-500/10 text-red-200' : 'bg-emerald-500/10 text-emerald-200'}`}>{validationErrors.length ? `${validationErrors.length} blocking issue${validationErrors.length === 1 ? '' : 's'}` : 'Ready for typed admission'}</span></div>
                <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-7"><div className="rounded-xl border border-slate-800 p-3 text-xs"><span className="text-slate-500">Run</span><div className="mt-1 text-white">{effectivePayload?.name || form.name || 'Unnamed'}</div></div><div className="rounded-xl border border-slate-800 p-3 text-xs"><span className="text-slate-500">Workflow</span><div className="mt-1 text-white">{backendLabel}</div></div><div className="rounded-xl border border-slate-800 p-3 text-xs"><span className="text-slate-500">Input authority</span><div className="mt-1 truncate text-white">{selectedSource?.source_id || 'Not selected'}</div><div className="mt-1 truncate font-mono text-[11px] text-slate-400">{selectedSourceId || 'Source unresolved'}</div><div className="mt-1 truncate font-mono text-[11px] text-slate-500">{selectedSource ? `${selectedSource.source_kind} · ${selectedSource.sha256}` : 'Source unresolved'}</div><div className="mt-1 text-[11px] text-slate-500">{[form.backend === 'confornets' && selectedSource?.submission_policy && `server-canonical chain ${selectedSource.submission_policy.chain_id}`, form.backend !== 'confornets' && availableChainIds.length > 0 && `retained chains ${availableChainIds.join(', ')}`].filter(Boolean).join(' · ') || (hasSelectedInputContext ? 'Server-owned source context shown here' : 'Source identity unavailable')}</div></div><div className="rounded-xl border border-slate-800 p-3 text-xs" aria-label="Selected input context"><span className="text-slate-500">Selected input context</span><div className="mt-1 break-words leading-5 text-slate-200">{selectedInputContext}</div></div><div className="rounded-xl border border-slate-800 p-3 text-xs"><span className="text-slate-500">Candidate coordinates</span><div className="mt-1 text-white">{expectedCount.toLocaleString()}</div></div><div className="rounded-xl border border-slate-800 p-3 text-xs"><span className="text-slate-500">Planning storage</span><div className="mt-1 text-white">~{estimatedStorageGiB.toFixed(2)} GiB</div></div><div className="rounded-xl border border-slate-800 p-3 text-xs"><span className="text-slate-500">Notes</span><div className="mt-1 text-white">{effectivePayload?.notes ? 'Included in immutable run record' : 'None'}</div></div></div>
                <div className="mt-3 grid gap-3 lg:grid-cols-2"><div className="rounded-xl border border-slate-800 p-3 text-xs"><span className="text-slate-500">Effective scientific settings</span><div className="mt-1 leading-5 text-slate-200">{scientificSummary}</div></div><div className="rounded-xl border border-slate-800 p-3 text-xs"><span className="text-slate-500">Expected outputs</span><div className="mt-1 leading-5 text-slate-200">{expectedOutputsSummary}</div></div></div>
                {validationErrors.length > 0 && <ul className="mt-4 grid gap-2 text-sm text-red-200 sm:grid-cols-2">{validationErrors.map((message) => <li key={message} className="rounded-lg border border-red-500/20 bg-red-500/5 px-3 py-2">{message}</li>)}</ul>}
                {planningWarning && <p className="mt-4 text-xs font-medium text-amber-200">Large request: confirm GPU queue capacity and durable result storage before submission.</p>}
                {error && <div role="alert" className="mt-4 rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-sm text-red-200">{error}</div>}
                <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-slate-800 pt-4"><p className="max-w-3xl text-xs leading-5 text-slate-500">Submission uses <code>/api/conformational-mapping/requests</code>. The request persists notes, selected-input identity, source hash, model/sample context, chains, backend settings, and expected cardinality.</p><button type="button" disabled={validationErrors.length > 0 || submit.isPending || sources.isError} onClick={() => { setError(null); submit.mutate(); }} className="rounded-lg bg-orange-500 px-5 py-2.5 font-semibold text-slate-950 disabled:opacity-40">{submit.isPending ? 'Submitting authenticated request…' : 'Launch conformational mapping'}</button></div>
            </section>
        </div>
    );
}

export default ConformationalMappingLauncher;
