import {
    protenixEntityKey,
    type ProtenixBond,
    type ProtenixComponent,
} from '../../../components/protenixChemistry';

export const OPENDDE_MODEL_ID = 'opendde' as const;
export const OPENDDE_V2_CHECKPOINTS = ['opendde_v2', 'opendde_v2_co'] as const;
export type OpenDDECheckpoint = (typeof OPENDDE_V2_CHECKPOINTS)[number];

export const OPENDDE_CHECKPOINT_LABELS: Record<OpenDDECheckpoint, string> = {
    opendde_v2: 'OpenDDE v2 (opendde_v2.pt — general structure & constraints)',
    opendde_v2_co: 'OpenDDE v2 CO (opendde_v2_co.pt — design-optimized)',
};

export const OPENDDE_DTYPES = ['bf16', 'fp32'] as const;
export type OpenDDEDtype = (typeof OPENDDE_DTYPES)[number];

export const OPENDDE_KERNEL_MODES = ['auto', '1', '0'] as const;
export type OpenDDEKernelMode = (typeof OPENDDE_KERNEL_MODES)[number];

export const OPENDDE_NUMERIC_MODES = ['default', 'compat'] as const;
export type OpenDDENumericMode = (typeof OPENDDE_NUMERIC_MODES)[number];

export const OPENDDE_TRIANGLE_KERNELS = ['auto', 'cuequivariance', 'torch'] as const;
export type OpenDDETriangleKernel = (typeof OPENDDE_TRIANGLE_KERNELS)[number];

export const OPENDDE_MSA_BACKENDS = ['auto', 'colabfold_api', 'neurosnap_api', 'none'] as const;
export type OpenDDEMsaBackend = (typeof OPENDDE_MSA_BACKENDS)[number];

export const OPENDDE_LAYERNORM_TYPES = ['torch', 'fast_layernorm'] as const;
export type OpenDDELayerNormType = (typeof OPENDDE_LAYERNORM_TYPES)[number];

export const OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM = 32;
export const OPENDDE_WEIGHTS_LICENSE = 'OpenDDE-v2 Community License';
export const OPENDDE_CODE_LICENSE = 'Apache-2.0';

export type OpenDDEComponent = ProtenixComponent;
export type OpenDDEBond = ProtenixBond;

export interface OpenDDESettings {
    opendde_checkpoint: OpenDDECheckpoint;
    opendde_use_msa: boolean;
    opendde_msa_backend: OpenDDEMsaBackend;
    opendde_use_template: boolean;
    opendde_use_rna_msa: boolean;
    opendde_layernorm_type: OpenDDELayerNormType;
    opendde_seeds: string;
    opendde_n_sample: number;
    opendde_n_step: number;
    opendde_n_cycle: number;
    opendde_dtype: OpenDDEDtype;
    opendde_enable_cache: boolean;
    opendde_enable_fusion: boolean;
    opendde_enable_tf32: boolean;
    opendde_deterministic: boolean;
    opendde_kernel_mode: OpenDDEKernelMode;
    opendde_low_memory: boolean;
    opendde_numeric_mode: OpenDDENumericMode;
    opendde_triatt_kernel: OpenDDETriangleKernel;
    opendde_trimul_kernel: OpenDDETriangleKernel;
    opendde_use_tfg_guidance: boolean;
    opendde_tfg_rigid: string[];
    opendde_need_atom_confidence: boolean;
    opendde_cp_size: number;
}

export const DEFAULT_OPENDDE_SETTINGS: OpenDDESettings = {
    opendde_checkpoint: 'opendde_v2',
    opendde_use_msa: true,
    opendde_msa_backend: 'auto',
    opendde_use_template: false,
    opendde_use_rna_msa: false,
    opendde_layernorm_type: 'torch',
    opendde_seeds: '101',
    opendde_n_sample: 5,
    opendde_n_step: 200,
    opendde_n_cycle: 10,
    opendde_dtype: 'bf16',
    opendde_enable_cache: true,
    opendde_enable_fusion: true,
    opendde_enable_tf32: true,
    opendde_deterministic: false,
    opendde_kernel_mode: 'auto',
    opendde_low_memory: false,
    opendde_numeric_mode: 'default',
    opendde_triatt_kernel: 'auto',
    opendde_trimul_kernel: 'auto',
    opendde_use_tfg_guidance: false,
    opendde_tfg_rigid: [],
    opendde_need_atom_confidence: true,
    opendde_cp_size: 1,
};

export interface OpenDDEDistanceSelector {
    entity?: number;
    copy?: number;
    positions?: number[];
}

export interface OpenDDESiteConstraint {
    source: OpenDDEDistanceSelector[];
    site: OpenDDEDistanceSelector[];
    max_distance?: number;
}

export interface OpenDDEPairConstraint {
    left: OpenDDEDistanceSelector[];
    right: OpenDDEDistanceSelector[];
    min_distance?: number;
    max_distance?: number;
}

export interface OpenDDEDistanceConstraint {
    site?: OpenDDESiteConstraint[];
    pair?: OpenDDEPairConstraint[];
}

export interface OpenDDETfgContact {
    entity1?: number | string;
    copy1?: number;
    position1?: number | string;
    atom1?: string | number;
    entity2?: number | string;
    copy2?: number;
    position2?: number | string;
    atom2?: string | number;
    min_distance?: number;
    max_distance?: number;
}

export interface OpenDDETfgEpitopeResidue {
    entity?: number | string;
    copy?: number;
    position?: number | string;
    residue?: string;
}

export type OpenDDETfgParatope =
    | 'all'
    | 'cdr'
    | { windows: Record<string, Array<[number, number]>> };

export interface OpenDDETfgEpitope {
    residues: OpenDDETfgEpitopeResidue[];
    paratope?: OpenDDETfgParatope;
    min_fraction?: number;
}

export interface OpenDDETfgConstraint {
    movable_chains?: string[];
    contact?: OpenDDETfgContact[];
    epitope?: OpenDDETfgEpitope;
}

export function isAllowedOpenDDECheckpoint(value: unknown): value is OpenDDECheckpoint {
    return typeof value === 'string' && (OPENDDE_V2_CHECKPOINTS as readonly string[]).includes(value);
}

export function normalizeOpenDDECheckpoint(value: unknown): OpenDDECheckpoint {
    const normalized = String(value ?? '').trim().toLowerCase();
    if (normalized === 'opendde_v2_co') return 'opendde_v2_co';
    return 'opendde_v2';
}

export { protenixEntityKey as openddeEntityKey };
