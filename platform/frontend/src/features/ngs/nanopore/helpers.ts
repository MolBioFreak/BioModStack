import { type MolBioSequenceRevision } from '../../../lib/api';
import { isNanoporeWorkflowKey } from '../../../lib/nanoporeWorkflow';
import { type WorkflowKey } from '../../../components/ngs/NanoporeWorkflowChooser';
import {
    FASTQ_DEFAULT_MINIMAP_PRESET,
    FASTQ_SUPPORTED_MINIMAP_PRESETS,
    LEGACY_REFERENCE_LIBRARY_STORAGE_KEY,
    QSCORE_LABELS,
    type DoradoMode,
    type DoradoMolecule,
    type InputSource,
    type MinimapPreset,
    type PathFilter,
    type PooledTargetDraft,
    type SavedReferenceEntry,
} from './types';

export function getQscoreLabel(q: number): string {
    const keys = Object.keys(QSCORE_LABELS).map(Number).sort((a, b) => a - b);
    for (let i = keys.length - 1; i >= 0; i--) {
        if (q >= keys[i]) return QSCORE_LABELS[keys[i]];
    }
    return QSCORE_LABELS[keys[0]];
}

export function normalizeFastqMinimapPreset(value: unknown): MinimapPreset {
    return typeof value === 'string' && FASTQ_SUPPORTED_MINIMAP_PRESETS.has(value as MinimapPreset)
        ? (value as MinimapPreset)
        : FASTQ_DEFAULT_MINIMAP_PRESET;
}

export function coerceIntegerInput(value: unknown, fallback: number, min: number, max: number): number {
    const parsed = typeof value === 'number'
        ? value
        : Number.parseInt(String(value ?? ''), 10);
    if (!Number.isFinite(parsed)) return fallback;
    return Math.min(max, Math.max(min, Math.trunc(parsed)));
}

export function coerceNumberInput(value: unknown, fallback: number, min: number, max: number): number {
    const parsed = typeof value === 'number' ? value : Number.parseFloat(String(value ?? ''));
    if (!Number.isFinite(parsed)) return fallback;
    return Math.min(max, Math.max(min, parsed));
}

export function isIntegerInRange(value: number, min: number, max: number): boolean {
    return Number.isFinite(value) && Number.isInteger(value) && value >= min && value <= max;
}

export function sanitizeFileStem(value: string): string {
    const cleaned = value
        .toLowerCase()
        .replace(/[^a-z0-9._-]+/g, '_')
        .replace(/^_+|_+$/g, '');
    return cleaned || 'reference';
}

export function normalizeFastaText(raw: string): string | null {
    const trimmed = raw.trim();
    if (!trimmed) return null;

    const lines = trimmed
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter((line) => line.length > 0);
    if (lines.length === 0) return null;

    // If user pasted plain sequence without header, wrap it as a FASTA entry.
    if (!lines[0].startsWith('>')) {
        const seq = lines.join('').replace(/\s+/g, '').toUpperCase();
        if (!seq || /[^ACGTN]/i.test(seq)) return null;
        return `>reference\n${seq}\n`;
    }

    let sawHeader = false;
    let sawBases = false;
    const normalized: string[] = [];
    for (const line of lines) {
        if (line.startsWith('>')) {
            sawHeader = true;
            normalized.push(line);
            continue;
        }
        const seq = line.replace(/\s+/g, '').toUpperCase();
        if (!seq || /[^ACGTN]/i.test(seq)) return null;
        sawBases = true;
        normalized.push(seq);
    }
    if (!sawHeader || !sawBases) return null;
    return `${normalized.join('\n')}\n`;
}

function readFirstString(record: Record<string, unknown>, keys: string[]): string | undefined {
    for (const key of keys) {
        const value = record[key];
        if (typeof value === 'string' && value.trim()) {
            return value.trim();
        }
    }
    return undefined;
}

function inferReferenceNameFromFasta(fasta: string): string | null {
    const firstHeader = fasta
        .split(/\r?\n/)
        .map((line) => line.trim())
        .find((line) => line.startsWith('>'));
    if (!firstHeader) return null;
    const name = firstHeader.replace(/^>\s*/, '').trim();
    if (!name) return null;
    return name.slice(0, 80);
}

function inferReferenceNameFromPath(path: string): string | null {
    const normalized = path.trim().replace(/\\/g, '/');
    if (!normalized) return null;
    const leaf = normalized.split('/').filter(Boolean).pop() || '';
    if (!leaf) return null;
    return leaf.replace(/\.(fasta|fa|fna)(\.gz)?$/i, '').slice(0, 80) || leaf.slice(0, 80);
}

function normalizeReferenceLabel(name: string): string {
    const trimmed = name.trim().replace(/\s+/g, ' ');
    if (!trimmed) return 'reference';
    return trimmed.slice(0, 80);
}

export function readLegacyReferenceImportHints(): SavedReferenceEntry[] {
    if (typeof window === 'undefined') return [];
    try {
        const raw = window.localStorage.getItem(LEGACY_REFERENCE_LIBRARY_STORAGE_KEY);
        if (!raw) return [];
        const parsed = JSON.parse(raw);
        const list = Array.isArray(parsed)
            ? parsed
            : (
                (parsed && typeof parsed === 'object'
                    && (
                        Array.isArray((parsed as Record<string, unknown>).entries)
                        || Array.isArray((parsed as Record<string, unknown>).references)
                        || Array.isArray((parsed as Record<string, unknown>).items)
                    ))
                    ? (
                        ((parsed as Record<string, unknown>).entries as unknown[])
                        || ((parsed as Record<string, unknown>).references as unknown[])
                        || ((parsed as Record<string, unknown>).items as unknown[])
                    )
                    : []
            );
        if (!Array.isArray(list)) return [];
        return list
            .map((item) => {
                if (!item || typeof item !== 'object') return null;
                const record = item as Record<string, unknown>;
                const rawSource = typeof record.source === 'string'
                    ? record.source.trim().toLowerCase()
                    : '';
                const legacyFasta = readFirstString(record, [
                    'fasta',
                    'fastaText',
                    'sequence',
                    'content',
                    'reference_fasta_text',
                    'referenceText',
                ]);
                const legacyPath = readFirstString(record, [
                    'path',
                    'referencePath',
                    'reference_path',
                    'reference_fasta',
                    'filePath',
                ]);
                const normalizedLegacyFasta = legacyFasta ? (normalizeFastaText(legacyFasta) || legacyFasta) : undefined;

                let source: 'fasta' | 'path' | null = null;
                if (rawSource === 'path') {
                    source = 'path';
                } else if (rawSource === 'fasta' || rawSource === 'create' || rawSource === 'created') {
                    source = 'fasta';
                } else if (normalizedLegacyFasta) {
                    source = 'fasta';
                } else if (legacyPath) {
                    source = 'path';
                }

                const name = String(record.name || '').trim()
                    || (legacyPath ? (inferReferenceNameFromPath(legacyPath) || '') : '')
                    || (normalizedLegacyFasta ? (inferReferenceNameFromFasta(normalizedLegacyFasta) || '') : '')
                    || 'reference';
                const id = String(record.id || '').trim()
                    || `${sanitizeFileStem(name || legacyPath || 'reference')}_${String(record.createdAt || record.updatedAt || 'legacy').replace(/[^a-zA-Z0-9._-]+/g, '_')}`;
                if (!id || !source) return null;
                return {
                    id,
                    name: normalizeReferenceLabel(name),
                    source,
                    fasta: source === 'fasta' ? normalizedLegacyFasta : undefined,
                    path: source === 'path' ? legacyPath : undefined,
                    createdAt: typeof record.createdAt === 'string' ? record.createdAt : new Date().toISOString(),
                    updatedAt: typeof record.updatedAt === 'string' ? record.updatedAt : new Date().toISOString(),
                } as SavedReferenceEntry;
            })
            .filter((item): item is SavedReferenceEntry => item !== null);
    } catch {
        return [];
    }
}

export function normalizeBrowserPath(path: string): string {
    const trimmed = path.trim();
    if (!trimmed || trimmed === '/') return '/';
    return trimmed.replace(/^\/+/, '');
}

export function parentBrowserPath(path: string): string {
    const normalized = normalizeBrowserPath(path);
    if (normalized === '/') return '/';
    const parts = normalized.split('/').filter(Boolean);
    parts.pop();
    return parts.length > 0 ? parts.join('/') : '/';
}

export function formatPathDisplay(path: string): string {
    if (!path) return '';
    return path.split('/').filter(Boolean).pop() || 'Selected input';
}

export function matchesPathFilter(fileName: string, filter: PathFilter): boolean {
    const name = fileName.toLowerCase();
    if (filter === 'unknown') return true;
    if (filter === 'bam') return name.endsWith('.bam');
    if (filter === 'fastq') return /\.(fastq|fq)(\.gz)?$/i.test(name);
    return true;
}

export function extractApiErrorMessage(err: unknown): string {
    const fallback = err instanceof Error ? err.message : 'Request failed';
    if (!err || typeof err !== 'object') {
        return fallback;
    }

    const maybe = err as {
        response?: {
            status?: number;
            data?: {
                detail?: {
                    validation_errors?: unknown;
                } | string;
            };
        };
        message?: string;
    };

    if (maybe.response?.status === 422) {
        const detail = maybe.response.data?.detail;
        if (detail && typeof detail === 'object') {
            const errors = (detail as { validation_errors?: unknown }).validation_errors;
            if (Array.isArray(errors) && errors.length > 0) {
                return errors.map((item) => String(item)).join(' | ');
            }
        }
        if (typeof detail === 'string' && detail.trim()) {
            return detail;
        }
    }

    return maybe.message || fallback;
}

export function newIdempotencyKey(prefix: string): string {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
        return `${prefix}-${crypto.randomUUID()}`;
    }
    return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export function revisionLabel(revision: MolBioSequenceRevision): string {
    return `r${revision.revision_number} · ${revision.is_current ? 'current' : 'historical'}`;
}

export function createPooledTarget(index: number): PooledTargetDraft {
    const number = String(index + 1).padStart(2, '0');
    return {
        id: `pooled-target-${index}-${Date.now()}`,
        targetId: `target_${number}`,
        label: `Target ${index + 1}`,
        indistinguishableGroup: '',
        sequenceId: '',
        revisionId: '',
    };
}

export function resolveInitialWorkflow(initialValues?: Record<string, unknown>): WorkflowKey {
    if (isNanoporeWorkflowKey(initialValues?.selectedWorkflow)) return initialValues.selectedWorkflow;
    if (initialValues?.selectedWorkflow === 'constructScreening' || initialValues?.ontWorkflowId === 'ont_construct_screening') return 'constructScreening';
    if (initialValues?.selectedWorkflow === 'fastqQc' || initialValues?.ontWorkflowId === 'ont_fastq_qc') return 'fastqQc';
    if (initialValues?.runAssembly === true || initialValues?.ontWorkflowId === 'wf_clone_validation') return 'clone';
    if (initialValues?.ontWorkflowId === 'ont_basecall_dna') return 'dna';
    if (initialValues?.ontWorkflowId === 'ont_methylation_analysis') return 'modified';
    if (initialValues?.inputSource === 'bam') return 'plasmidQc';
    if (initialValues?.inputSource === 'fastq') return 'plasmidQc';
    if (initialValues?.doradoMolecule === 'rna') return 'rna';
    if (initialValues?.runModkit === true) return 'modified';
    return 'dna';
}

export function resolveWorkflowId(selectedWorkflow: WorkflowKey): string {
    if (selectedWorkflow === 'clone') return 'wf_clone_validation';
    if (selectedWorkflow === 'constructScreening') return 'ont_construct_screening';
    if (selectedWorkflow === 'fastqQc') return 'ont_fastq_qc';
    if (selectedWorkflow === 'plasmidQc') return 'ont_plasmid_qc';
    if (selectedWorkflow === 'rna') return 'ont_basecall_rna';
    if (selectedWorkflow === 'modified') return 'ont_methylation_analysis';
    return 'ont_basecall_dna';
}

export function polyAFlank(value: string): string {
    return value.replace(/\s+/g, '').toUpperCase();
}

export function computeReviewWorkflowLabel(selectedWorkflow: WorkflowKey): string {
    if (selectedWorkflow === 'constructScreening') return 'CONSTRUCT SCREENING';
    if (selectedWorkflow === 'plasmidQc') return 'PLASMID QC';
    if (selectedWorkflow === 'fastqQc') return 'ONT FASTQ QC';
    if (selectedWorkflow === 'clone') return 'CLONE VALIDATION';
    return selectedWorkflow.replace(/([A-Z])/g, ' $1').toUpperCase();
}

export function computeReviewModeLabel(inputSource: InputSource, doradoMolecule: DoradoMolecule, doradoMode: DoradoMode): string {
    if (inputSource === 'pod5') return `${doradoMolecule.toUpperCase()} ${doradoMode.toUpperCase()}`;
    if (inputSource === 'bam') return 'ALIGNED READS';
    return 'ALREADY BASECALLED';
}

export function computeReviewGpuLabel(
    inputSource: InputSource,
    effectiveDoradoDevice: string,
    executionTargetId: string | null,
    pinnedGpus: number[],
): string {
    if (inputSource === 'fastq' || effectiveDoradoDevice === 'cpu') {
        return executionTargetId ? 'WORKER CPU' : 'LOCAL CPU';
    }
    if (executionTargetId) return 'WORKER SCHEDULER';
    return pinnedGpus.length === 1 ? `GPU ${pinnedGpus[0]}` : 'AUTO GPU';
}
