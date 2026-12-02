import type {
    CmBackend,
    CmBioEmu2MatmulPrecision,
    CmBioEmu2Mode,
    CmBioEmu2PhysicalityMode,
    CmBioEmu2Precision,
    CmBioEmu2PropagationMode,
    CmBioEmu2SamplerPreset,
    CmBioEmu2SamplingKind,
    CmFeaturePolicy,
    CmOpenDDEControls,
    CmSourceKind,
    CmTask,
    getCmSource,
    inspectCmFrustratometerSource,
    listCmReusableRuns,
    listCmSourcePage,
    listCmSources,
    registerCmRcsbSelection,
    registerCmRunArtifact,
    registerCmSource,
    searchCmRcsb,
    submitCmRequest,
} from '../conformationalMappingApi';
import type { ModelIntegrationLoader } from '../../ModelIntegrationControl';
import {
    hydrateFrustratometerSettings,
    type FrustratometerMode,
    type FrustratometerSettings,
} from '../../../lib/frustratometerApi';
import { hydrateHostedMsaSettings, type HostedMsaSettings } from '../../../lib/msaPolicy';
import {
    BIOEMU2_CM_DEFAULT_LAG_TIME_NS,
    BIOEMU2_CM_DEFAULT_ORDERED_SEEDS,
    BIOEMU2_CM_DEFAULT_ROLLOUT_STEPS,
    BIOEMU2_CM_DEFAULT_SAMPLES_PER_SEED,
    BIOEMU2_CM_DEFAULT_SETTINGS,
} from '../../jobSubmissionTemplateState';

export type CmInitialValuesSource = 'defaults' | 'project' | 'clone' | 'explicit';

export interface ConformationalMappingLauncherProps {
    onBack?: () => void;
    initialValues?: Record<string, unknown>;
    initialValuesSource?: CmInitialValuesSource;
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

export interface BioEmu2ContactDraft {
    id: string;
    chain_a: string;
    residue_a: string;
    chain_b: string;
    residue_b: string;
    max_distance_angstrom: string;
    min_distance_angstrom: string;
}

export interface LauncherState {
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

export type SourceTab = 'upload' | 'runs' | 'rcsb' | 'cached';

export type CmSourceIdentityContext = {
    provider: unknown;
    accession: unknown;
    run: unknown;
    model: unknown;
    sample: unknown;
    chains: unknown;
    entities: unknown;
    coordinate: unknown;
};

export const DEFAULT_OUTPUT_COUNT = 5;
export const STATE_KEY = 'bms.conformational-mapping.launcher.v1';
export const CM_BACKENDS: readonly CmBackend[] = ['protenix_v2_ensemble', 'opendde_v2_ensemble', 'bioemu2_ensemble', 'confornets', 'external_import'];
export const DEFAULT_BIOEMU2_SEEDS = BIOEMU2_CM_DEFAULT_ORDERED_SEEDS.join(',');
export const DEFAULT_BIOEMU2_SAMPLES = BIOEMU2_CM_DEFAULT_SAMPLES_PER_SEED;
export const BIOEMU2_CHAIN_ID_RE = /^[A-Za-z0-9_.-]{1,16}$/;
export const BIOEMU2_CONTACT_MIN_MAX_DISTANCE = 4.0;
export const BIOEMU2_CONTACT_MAX_MAX_DISTANCE = 20.0;
export const BIOEMU2_MODES: readonly CmBioEmu2Mode[] = ['equilibrium', 'structure'];
export const BIOEMU2_SAMPLING_KINDS: readonly CmBioEmu2SamplingKind[] = ['equilibrium', 'propagation'];
export const BIOEMU2_PROPAGATION_MODES: readonly CmBioEmu2PropagationMode[] = ['endpoints', 'rollout'];
export const BIOEMU2_SAMPLER_PRESETS: readonly CmBioEmu2SamplerPreset[] = ['default', 'physicality'];
export const BIOEMU2_PRECISIONS: readonly CmBioEmu2Precision[] = ['bf16-mixed', '32-true'];
export const BIOEMU2_MATMUL_PRECISIONS: readonly CmBioEmu2MatmulPrecision[] = ['high', 'highest', 'medium'];
export const BIOEMU2_PHYSICALITY_MODES: readonly CmBioEmu2PhysicalityMode[] = [
    'high_quality',
    'high_quality_per_residue',
    'no_violations',
    'no_filter',
];

export const SOURCE_KINDS: Array<{ value: CmSourceKind; label: string; accept: string }> = [
    { value: 'complex_snapshot', label: 'Complete-complex snapshot JSON', accept: '.json,application/json' },
    { value: 'structure_upload', label: 'Protein mmCIF upload', accept: '.cif,.mmcif' },
    { value: 'structure_artifact', label: 'Protein mmCIF artifact', accept: '.cif,.mmcif' },
    { value: 'protein_sequence', label: 'Protein sequence', accept: '.txt,.fa,.fasta,text/plain' },
    { value: 'confornets_config', label: 'ConforNets config', accept: '.json,.yaml,.yml' },
    { value: 'confornets_state', label: 'ConforNets transfer state', accept: '.pt,.pth,.ckpt' },
];

export const SOURCE_TABS: Array<{ value: SourceTab; label: string }> = [
    { value: 'upload', label: 'Upload' },
    { value: 'runs', label: 'Your Runs' },
    { value: 'rcsb', label: 'RCSB' },
    { value: 'cached', label: 'Cached' },
];

export const DEFAULT_STATE: LauncherState = {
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
    frustratometerSettings: (() => {
        const hydrated = hydrateFrustratometerSettings(undefined);
        const modes: FrustratometerMode[] = hydrated.modes.includes('singleresidue')
            ? hydrated.modes : ['singleresidue', ...hydrated.modes];
        return { ...hydrated, modes, singleresidue_scan: true };
    })(),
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

export const inputClass = 'w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none focus:border-orange-400 disabled:cursor-not-allowed disabled:opacity-50';
export const checkClass = 'h-4 w-4 rounded border-slate-600 bg-slate-950 text-orange-500 focus:ring-orange-500';
export const cardClass = 'rounded-2xl border border-slate-800 bg-slate-900/70 p-4 sm:p-5';
