import type {
    OntBarcodeSampleInput,
    OntBarcodeSampleType,
    OntHostInfo,
    OntLiveDevice,
    OntProtocolOption,
    OntProtocolOptions,
    OntReferenceValidationResponse,
    OntRunIntentPayload,
    OntRunSummary,
    OntRunUntilCriteria,
} from '../../lib/api';
import type { NativeWorkspace } from '../../lib/nativeProjectWorkspace';

export interface OntSampleOption {
    id: string;
    current_revision_id?: string | null;
}

export interface OntProjectOption {
    id: string;
    name: string;
}

export interface OntRunSetupWizardProps {
    // Destination & Sample
    projects: OntProjectOption[];
    selectedProject?: OntProjectOption;
    choices: NativeWorkspace[];
    destination?: NativeWorkspace;
    destinationsLoading: boolean;
    destinationsError: boolean;
    onRetryDestinations: () => void;
    onChooseDestination: (projectId: string | null, choice?: NativeWorkspace) => void;
    domainIntentBlocker: string | null;
    exactDomainExperimentId: string | null;
    samples: OntSampleOption[];
    samplesLoadedCount: number;
    samplesTotalCount: number | null;
    samplesLoading: boolean;
    samplesHasNextPage: boolean;
    samplesFetchingNextPage: boolean;
    samplesErrorMessage: string | null;
    onFetchMoreSamples: () => void;
    selectedSample: OntSampleOption | null;
    onSelectSample: (sampleId: string | null) => void;

    // Device & Protocol Options
    selectedDevice?: OntLiveDevice;
    hostInfo?: OntHostInfo | null;
    effectiveProtocolOptions?: OntProtocolOptions;
    selectedOption?: OntProtocolOption;
    instrumentEvidenceError: boolean;

    // Protocol selection state lifted to parent so query keys stay synchronized
    selectedKit: string;
    onSelectKit: (kit: string) => void;
    selectedExpansionKits: string[];
    onChangeExpansionKits: (kits: string[]) => void;
    selectedProtocolId: string;
    onSelectProtocolId: (protocolId: string) => void;
    basecallingEnabled: boolean;
    onChangeBasecallingEnabled: (enabled: boolean) => void;
    runHours: number;
    onChangeRunHours: (hours: number) => void;

    // Actions & Status
    startPending: boolean;
    onSubmitRun: (buildPayload: () => Promise<OntRunIntentPayload>) => void;
    activeRuns: OntRunSummary[];
    stopPending: boolean;
    onStopRun: (runId: string) => void;
    message: string;
}

export type KitCategory = 'all' | 'dna' | 'rna' | 'multiplexing';
export type AdaptiveMode = '' | 'enrich' | 'deplete' | 'barcode_balance';
export type TriStateMode = 'default' | 'on' | 'off';

export interface UploadedRefBundle {
    refFile: File;
    refPath: string;
    bedFile: File | null;
    bedPath?: string;
}

export interface MolbioRefSelection {
    id: string;
    name: string;
    length: number;
    sequence_type: 'dna' | 'rna';
    is_circular: boolean;
    revision_id?: string | null;
}

export interface RefValidationState {
    loading: boolean;
    result: OntReferenceValidationResponse | null;
    error: string | null;
}

export interface RunUntilFormDraft {
    runtimeHours: string;
    estimatedBasesGb: string;
    passedBasesGb: string;
    availablePoresPercent: string;
    numberAvailablePores: string;
    coverage: string;
    barcodeCoverage: string;
    bedCoverage: string;
    bedBarcodeCoverage: string;
    readCount: string;
    barcodeReadCount: string;
}

export const emptyRunUntilForm = (): RunUntilFormDraft => ({
    runtimeHours: '',
    estimatedBasesGb: '',
    passedBasesGb: '',
    availablePoresPercent: '',
    numberAvailablePores: '',
    coverage: '',
    barcodeCoverage: '',
    bedCoverage: '',
    bedBarcodeCoverage: '',
    readCount: '',
    barcodeReadCount: '',
});

export const ONT_SETUP_BOUNDS = {
    minQscoreMin: 0,
    minQscoreMax: 30,
    minDuplexQscoreMin: 0,
    minDuplexQscoreMax: 30,
    barcodeAliasMaxLen: 64,
    runHoursMin: 0.5,
    runHoursMax: 168,
    outputSubdirMaxLen: 120,
} as const;

export const BULK_CONTENT_OPTIONS = [
    'raw',
    'events',
    'reads',
    'multiplex',
    'channel_states',
    'device_metadata',
    'device_commands',
] as const;

export const SAMPLE_TYPE_OPTIONS: Array<{ value: OntBarcodeSampleType; label: string }> = [
    { value: 'test_sample', label: 'Test sample' },
    { value: 'positive_control', label: 'Positive control' },
    { value: 'negative_control', label: 'Negative control' },
    { value: 'no_template_control', label: 'No template control' },
];

export const SUBDIR_REGEX = /^[A-Za-z0-9._-]{1,120}$/;
const BARCODE_ALIAS_REGEX = /^[A-Za-z0-9_-]{1,64}$/;

export function buildCriteriaFromForm(form: RunUntilFormDraft): OntRunUntilCriteria | undefined {
    const out: OntRunUntilCriteria = {};
    const num = (v: string) => (v.trim() !== '' && Number.isFinite(Number(v)) ? Number(v) : null);
    const rt = num(form.runtimeHours);
    if (rt != null && rt > 0) out.runtime_seconds = Math.round(rt * 3600);
    const est = num(form.estimatedBasesGb);
    if (est != null && est > 0) out.estimated_bases = Math.round(est * 1e9);
    const pass = num(form.passedBasesGb);
    if (pass != null && pass > 0) out.passed_basecalled_bases = Math.round(pass * 1e9);
    const pct = num(form.availablePoresPercent);
    if (pct != null && pct >= 0) out.available_pores_percent = pct;
    const pores = num(form.numberAvailablePores);
    if (pores != null && pores >= 0) out.number_available_pores = Math.round(pores);
    const cov = num(form.coverage);
    if (cov != null && cov > 0) out.coverage = cov;
    const bCov = num(form.barcodeCoverage);
    if (bCov != null && bCov > 0) out.barcode_coverage = bCov;
    const bedCov = num(form.bedCoverage);
    if (bedCov != null && bedCov > 0) out.bed_coverage = bedCov;
    const bedBCov = num(form.bedBarcodeCoverage);
    if (bedBCov != null && bedBCov > 0) out.bed_barcode_coverage = bedBCov;
    const reads = num(form.readCount);
    if (reads != null && reads > 0) out.read_count = Math.round(reads);
    const bReads = num(form.barcodeReadCount);
    if (bReads != null && bReads > 0) out.barcode_read_count = Math.round(bReads);
    return Object.keys(out).length ? out : undefined;
}

export function countNonEmpty(values: Array<string | boolean | undefined>): number {
    return values.filter((v) => (typeof v === 'boolean' ? v : Boolean(v && v.trim()))).length;
}

export function errorDetail(error: unknown, fallback: string): string {
    if (error && typeof error === 'object') {
        const resp = (error as { response?: { data?: { detail?: unknown } } }).response;
        const detail = resp?.data?.detail;
        if (typeof detail === 'string') return detail;
        if (detail && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string') {
            return (detail as { message: string }).message;
        }
        if (error instanceof Error) return error.message;
    }
    return fallback;
}

export function normalizeSampleType(raw?: string): OntBarcodeSampleType | undefined {
    const cleaned = (raw ?? '').trim().toLowerCase().replace(/[\s-]+/g, '_');
    if (cleaned === 'positive_control' || cleaned === 'positive') return 'positive_control';
    if (cleaned === 'negative_control' || cleaned === 'negative') return 'negative_control';
    if (cleaned === 'no_template_control' || cleaned === 'ntc') return 'no_template_control';
    if (cleaned === 'test_sample' || cleaned === 'test') return 'test_sample';
    return undefined;
}

export function formatLength(bp: number | null): string {
    if (bp == null) return '—';
    if (bp >= 1e9) return `${(bp / 1e9).toFixed(2)} Gb`;
    if (bp >= 1e6) return `${(bp / 1e6).toFixed(2)} Mb`;
    if (bp >= 1e3) return `${(bp / 1e3).toFixed(1)} kb`;
    return `${bp} bp`;
}

export function filterKitsByCategory(
    kitCatalog: NonNullable<OntProtocolOptions['kit_catalog']>,
    availableKits: string[],
    kitCategory: KitCategory,
    selectedKit: string,
): string[] {
    if (!kitCatalog.length) return availableKits;
    const matched = kitCatalog
        .filter((entry) => {
            if (kitCategory === 'all') return true;
            const filtersLower = entry.filters.map((f) => f.toLowerCase());
            if (kitCategory === 'multiplexing') return entry.is_barcoding || filtersLower.some((f) => f.includes('multiplex') || f.includes('barcod'));
            if (kitCategory === 'rna') return filtersLower.some((f) => f.includes('rna')) || entry.id.toUpperCase().includes('RNA');
            return filtersLower.some((f) => f.includes('dna')) || !entry.id.toUpperCase().includes('RNA');
        })
        .map((entry) => entry.id);
    if (selectedKit && !matched.includes(selectedKit) && availableKits.includes(selectedKit)) {
        return [selectedKit, ...matched];
    }
    return matched;
}

export function getVisibleExpansionKits(
    expansionCatalog: NonNullable<OntProtocolOptions['expansion_kit_catalog']>,
    selectedKitMeta?: NonNullable<OntProtocolOptions['kit_catalog']>[number],
): NonNullable<OntProtocolOptions['expansion_kit_catalog']> {
    if (!expansionCatalog.length) return [];
    if (selectedKitMeta?.expansion_kits?.length) {
        const allowed = new Set(selectedKitMeta.expansion_kits);
        const compat = expansionCatalog.filter((ek) => allowed.has(ek.id));
        if (compat.length) return compat;
    }
    return expansionCatalog;
}

export function parseBarcodeSamples(
    barcodingKit: boolean,
    barcodeSampleText: string,
    barcodeSampleTypes: Record<string, OntBarcodeSampleType>,
): OntBarcodeSampleInput[] {
    if (!barcodingKit) return [];
    return barcodeSampleText
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean)
        .map((line) => {
            const [barcode = '', alias = ''] = line.split(/[\t,]/).map((value) => value.trim());
            const sampleType = barcodeSampleTypes[barcode];
            return sampleType && sampleType !== 'test_sample'
                ? { barcode, alias, sample_type: sampleType }
                : { barcode, alias };
        });
}

export function getBarcodeSampleError(barcodeSamples: OntBarcodeSampleInput[]): string {
    return barcodeSamples.some(
        (item) => !/^barcode\d{2,3}$/.test(item.barcode) || !BARCODE_ALIAS_REGEX.test(item.alias),
    )
        ? 'Use one line per barcode: barcode01, then a comma or tab, then a name of up to 64 letters, numbers, _ or -.'
        : '';
}

export function parseBarcodeCsvText(
    text: string,
    existingTypes: Record<string, OntBarcodeSampleType>,
    fileName: string,
): { text?: string; nextTypes?: Record<string, OntBarcodeSampleType>; note: string } {
    const lines = text.split(/\r?\n/).map((l) => l.trim()).filter(Boolean);
    if (!lines.length) {
        return { note: 'CSV file is empty.' };
    }
    const firstCols = lines[0].split(/[,\t]/).map((c) => c.trim().toLowerCase());
    const hasHeader = firstCols.some((c) => ['barcode', 'barcode_id', 'alias', 'sample_id', 'type'].includes(c));
    const barcodeCol = hasHeader ? Math.max(0, firstCols.findIndex((c) => c === 'barcode' || c === 'barcode_id')) : 0;
    const aliasCol = hasHeader ? Math.max(1, firstCols.findIndex((c) => c === 'alias' || c === 'sample_id' || c === 'sample')) : 1;
    const typeCol = hasHeader ? firstCols.findIndex((c) => c === 'type' || c === 'sample_type') : 2;

    const dataLines = hasHeader ? lines.slice(1) : lines;
    const parsedLines: string[] = [];
    const nextTypes: Record<string, OntBarcodeSampleType> = { ...existingTypes };
    for (const row of dataLines) {
        const cols = row.split(/[,\t]/).map((c) => c.trim().replace(/^"|"$/g, ''));
        const bc = cols[barcodeCol] ?? '';
        const al = cols[aliasCol] ?? '';
        if (!bc || !al) continue;
        parsedLines.push(`${bc},${al}`);
        if (typeCol >= 0 && cols[typeCol]) {
            const norm = normalizeSampleType(cols[typeCol]);
            if (norm) nextTypes[bc] = norm;
        }
    }
    if (!parsedLines.length) {
        return { note: 'No valid barcode,alias rows found in CSV.' };
    }
    return {
        text: parsedLines.join('\n'),
        nextTypes,
        note: `Imported ${parsedLines.length} barcode entries from ${fileName}.`,
    };
}
