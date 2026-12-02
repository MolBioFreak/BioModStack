export const TASK_FLOW_PANEL = 'rounded-2xl border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-5 shadow-[var(--shadow-card)]';
export const TASK_FLOW_CARD = 'min-w-0 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-4';
export const TASK_FLOW_LABEL = 'text-[11px] font-bold uppercase tracking-[0.14em] text-[var(--text-secondary)]';

export type DoradoModel = 'sup' | 'hac' | 'fast';
export type DoradoMolecule = 'dna' | 'rna';
export type DoradoMode = 'simplex' | 'duplex';
export type AssemblyTool = 'flye' | 'canu';
export type FlyeReadQuality = 'nano-hq' | 'nano-corr' | 'nano-raw';
export type MinimapPreset = 'map-ont' | 'map-hifi' | 'map-pb' | 'sr';
export type InputSource = 'pod5' | 'bam' | 'fastq';
export type CloneFileField = 'wfClonePrimers' | 'wfCloneInsertReference' | 'wfCloneHostReference' | 'wfCloneRegionsBedfile';
export type PathField = 'pod5Dir' | 'bamPath' | 'fastqPath' | CloneFileField;
export type PathPickerMode = 'file' | 'directory';
export type ReferenceTab = 'managed' | 'paste' | 'create' | 'legacy';
export type PathFilter = 'unknown' | 'bam' | 'fastq';
export type BarcodeKit = '' | 'SQK-RBK114-24' | 'SQK-RBK114-96' | 'SQK-NBD114-24' | 'SQK-NBD114-96';

export interface SavedReferenceEntry {
    id: string;
    name: string;
    source: 'fasta' | 'path';
    fasta?: string;
    path?: string;
    createdAt: string;
    updatedAt: string;
}

export interface PathPickerState {
    field: PathField;
    title: string;
    mode: PathPickerMode;
    filter: PathFilter;
}

export interface ApprovedComparisonPanel {
    id: string;
    version: number;
    status: 'APPROVED';
    label: string;
    snapshot_sha256: string;
}

export interface NanoporeTemplateProps {
    onBack: () => void;
    initialValues?: Record<string, unknown>;
}

export interface PooledTargetDraft {
    id: string;
    targetId: string;
    label: string;
    indistinguishableGroup: string;
    sequenceId: string;
    revisionId: string;
}

export const DORADO_MODELS: Record<DoradoModel, { label: string; description: string }> = {
    sup: { label: 'Super Accurate (SUP)', description: 'Highest basecalling accuracy; slower.' },
    hac: { label: 'High Accuracy (HAC)', description: 'Balanced speed/accuracy.' },
    fast: { label: 'Fast', description: 'Fastest; lower accuracy.' },
};

export const QSCORE_LABELS: Record<number, string> = {
    5: 'Very permissive',
    7: 'Permissive',
    10: 'Standard',
    15: 'Strict',
    20: 'Very strict',
    30: 'Ultra-strict',
};

export const FASTQ_DEFAULT_MINIMAP_PRESET: MinimapPreset = 'map-ont';
export const FASTQ_MAX_EXPECTED_PLASMID_SIZE_BP = 100_000_000;
export const FASTQ_DEFAULT_MIN_READ_LENGTH_BP = 0;
export const FASTQ_MAX_MIN_READ_LENGTH_BP = 10_000_000;
export const FASTQ_DEFAULT_IGV_TRACK_WINDOW_BP = 100;
export const FASTQ_MAX_IGV_TRACK_WINDOW_BP = 100_000;
export const FASTQ_DEFAULT_IGV_REPORT_MAX_SITES = 40;
export const FASTQ_MAX_IGV_REPORT_MAX_SITES = 10_000;
export const FASTQ_DEFAULT_IGV_REPORT_FLANKING_BP = 200;
export const FASTQ_MAX_IGV_REPORT_FLANKING_BP = 100_000;

export const FASTQ_MINIMAP_PRESETS: Record<MinimapPreset, string> = {
    'map-ont': 'map-ont (ONT reads)',
    'map-hifi': 'map-hifi (PacBio HiFi)',
    'map-pb': 'map-pb (PacBio CLR)',
    'sr': 'sr (short reads)',
};

export const FASTQ_SUPPORTED_MINIMAP_PRESETS = new Set<MinimapPreset>(Object.keys(FASTQ_MINIMAP_PRESETS) as MinimapPreset[]);

export const LEGACY_REFERENCE_LIBRARY_STORAGE_KEY = 'bms.nanopore.referenceLibrary.v1';
