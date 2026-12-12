import { useEffect, useMemo, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';

import {
    createExternalImport,
    fetchExternalImport,
    fetchJobById,
    importProteinBaseBundle,
    previewExternalImport,
    uploadFile,
} from '../lib/api';
import type { ExternalImportPreview, Job } from '../lib/api';
import { batchPullJobResults, resolveJobChainLabels } from '../lib/api/proteinChainLabels';
import FrustratometerUploadPanel from './frustratometer/FrustratometerUploadPanel';
import { isNativeBinderGeneration } from '../lib/nativeBinderResults';
import { remoteResultsState } from './remoteResultsState';

type RequestedFormat = 'auto' | 'proteinbase_bundle' | 'tabular_csv' | 'jsonl_records' | 'boltz_api_run';
type ResolvedFormat = 'proteinbase_csv' | 'proteinbase_jsonl' | 'tabular_csv' | 'jsonl_records' | 'unknown';

type PreviewFieldMap = {
    sequence: string | null;
    plddt: string | null;
    structure: string | null;
};

type ImportPreview = {
    resolvedFormat: ResolvedFormat;
    label: string;
    importable: boolean;
    recordCount: number | null;
    columns: string[];
    detectedFields: PreviewFieldMap;
    notes: string[];
    warnings: string[];
    sampleNames: string[];
};

type FeedbackMessage = {
    kind: 'error' | 'success';
    text: string;
};

type DataViewerLandingProps = {
    jobs: Job[];
    jobsLoading: boolean;
    onBrowseJobs: () => void;
    onSelectJob: (jobId: string) => void;
    onImportComplete: (job: Job) => void;
};

const SEQUENCE_COLUMN_PATTERNS = [/^sequence$/i, /aa.*seq/i, /protein.*sequence/i, /binder.*sequence/i];
const PLDDT_COLUMN_PATTERNS = [/plddt/i, /confidence/i, /mean.*lddt/i];
const STRUCTURE_COLUMN_PATTERNS = [/structure/i, /pdb/i, /cif/i, /mmcif/i, /url/i, /path/i];

function isRecordObject(value: unknown): value is Record<string, unknown> {
    return Boolean(value) && typeof value === 'object' && !Array.isArray(value);
}

function slugify(value: string): string {
    return value
        .trim()
        .replace(/\.[^.]+$/, '')
        .replace(/[^a-zA-Z0-9._-]+/g, '_')
        .replace(/^[_.-]+|[_.-]+$/g, '')
        || 'proteinbase_import';
}

function prettifyFileStem(fileName: string): string {
    const stem = fileName.replace(/\.[^.]+$/, '');
    return stem
        .split(/[_\-.]+/)
        .filter(Boolean)
        .map((chunk) => chunk.charAt(0).toUpperCase() + chunk.slice(1))
        .join(' ')
        || 'Imported Dataset';
}

function pickLikelyColumn(columns: string[], patterns: RegExp[]): string | null {
    return columns.find((column) => patterns.some((pattern) => pattern.test(column))) ?? null;
}

function splitDelimitedLine(line: string, delimiter: string): string[] {
    const cells: string[] = [];
    let current = '';
    let inQuotes = false;

    for (let index = 0; index < line.length; index += 1) {
        const char = line[index];

        if (char === '"') {
            if (inQuotes && line[index + 1] === '"') {
                current += '"';
                index += 1;
            } else {
                inQuotes = !inQuotes;
            }
            continue;
        }

        if (char === delimiter && !inQuotes) {
            cells.push(current.trim());
            current = '';
            continue;
        }

        current += char;
    }

    cells.push(current.trim());
    return cells;
}

function detectDelimiter(line: string): string | null {
    const candidates = [',', '\t', ';'];
    let bestDelimiter: string | null = null;
    let bestCount = 1;

    candidates.forEach((candidate) => {
        const columns = splitDelimitedLine(line, candidate);
        if (columns.length > bestCount) {
            bestCount = columns.length;
            bestDelimiter = candidate;
        }
    });

    return bestDelimiter;
}

function nonEmptyLines(text: string): string[] {
    return text
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter(Boolean);
}

function detectJsonlPreview(text: string): ImportPreview {
    const lines = nonEmptyLines(text);
    if (lines.length === 0) {
        return {
            resolvedFormat: 'unknown',
            label: 'Empty file',
            importable: false,
            recordCount: 0,
            columns: [],
            detectedFields: { sequence: null, plddt: null, structure: null },
            notes: [],
            warnings: ['The selected file is empty.'],
            sampleNames: [],
        };
    }

    const parsedObjects: Record<string, unknown>[] = [];
    let parseFailures = 0;

    lines.slice(0, 25).forEach((line) => {
        try {
            const parsed = JSON.parse(line) as unknown;
            if (isRecordObject(parsed)) {
                parsedObjects.push(parsed);
            } else {
                parseFailures += 1;
            }
        } catch {
            parseFailures += 1;
        }
    });

    if (parsedObjects.length === 0) {
        return {
            resolvedFormat: 'unknown',
            label: 'Unrecognized text file',
            importable: false,
            recordCount: lines.length,
            columns: [],
            detectedFields: { sequence: null, plddt: null, structure: null },
            notes: [],
            warnings: ['Could not parse the file as JSONL records.'],
            sampleNames: [],
        };
    }

    const columnSet = new Set<string>();
    parsedObjects.forEach((record) => Object.keys(record).forEach((key) => columnSet.add(key)));
    const columns = Array.from(columnSet).sort();

    return {
        resolvedFormat: 'jsonl_records',
        label: 'Generic JSONL records',
        importable: false,
        recordCount: lines.length,
        columns,
        detectedFields: {
            sequence: pickLikelyColumn(columns, SEQUENCE_COLUMN_PATTERNS),
            plddt: pickLikelyColumn(columns, PLDDT_COLUMN_PATTERNS),
            structure: pickLikelyColumn(columns, STRUCTURE_COLUMN_PATTERNS),
        },
        notes: [
            'JSONL structure detected. This preview shows likely sequence / confidence columns for future importers.',
        ],
        warnings: parseFailures > 0
            ? ['Some sampled lines were not valid JSON objects.']
            : ['Generic JSONL preview is available, but only ProteinBase bundles import end-to-end today.'],
        sampleNames: parsedObjects
            .map((record) => (typeof record.name === 'string' ? record.name : typeof record.id === 'string' ? record.id : null))
            .filter((value): value is string => Boolean(value))
            .slice(0, 3),
    };
}

function detectProteinBasePreview(text: string): ImportPreview {
    const genericJsonl = detectJsonlPreview(text);
    if (genericJsonl.resolvedFormat !== 'jsonl_records') {
        return genericJsonl;
    }

    const lines = nonEmptyLines(text);
    const parsedObjects: Record<string, unknown>[] = [];
    lines.slice(0, 25).forEach((line) => {
        try {
            const parsed = JSON.parse(line) as unknown;
            if (isRecordObject(parsed)) {
                parsedObjects.push(parsed);
            }
        } catch {
            // Ignore here; genericJsonl already reported the parse failure if relevant.
        }
    });

    const metricNames = new Set<string>();
    parsedObjects.forEach((record) => {
        const evaluations = Array.isArray(record.evaluations) ? record.evaluations : [];
        evaluations.forEach((evaluation) => {
            if (!isRecordObject(evaluation)) {
                return;
            }
            const metric = evaluation.metric;
            if (typeof metric === 'string' && metric.trim()) {
                metricNames.add(metric.trim());
            }
        });
    });

    const metrics = Array.from(metricNames);
    const hasProteinBaseStructureMetric = metrics.some((metric) => /^(boltz2|esmfold)_structure_prediction$/i.test(metric));
    const hasProteinBaseMetadata = parsedObjects.some((record) => typeof record.sequence === 'string'
        || typeof record.protein_url === 'string'
        || typeof record.length_aa === 'number'
        || typeof record.author === 'string');
    const looksProteinBase = parsedObjects.some((record) => Array.isArray(record.evaluations))
        && hasProteinBaseStructureMetric
        && hasProteinBaseMetadata;

    if (!looksProteinBase) {
        return genericJsonl;
    }

    const plddtMetric = metrics.find((metric) => /plddt/i.test(metric)) ?? null;
    const structureMetric = metrics.find((metric) => /structure_prediction/i.test(metric)) ?? null;

    return {
        resolvedFormat: 'proteinbase_jsonl',
        label: 'ProteinBase JSONL bundle',
        importable: true,
        recordCount: lines.length,
        columns: genericJsonl.columns,
        detectedFields: {
            sequence: genericJsonl.detectedFields.sequence ?? 'sequence',
            plddt: plddtMetric,
            structure: structureMetric ?? 'evaluations[*].value.url',
        },
        notes: [
            'ProteinBase evaluation payload detected. Import will create a synthetic completed job in the existing Results Viewer.',
            'Structure metrics map into existing design analytics fields.',
            'Rows without a structure prediction URL are skipped during import so malformed edge cases do not blank the viewer.',
        ],
        warnings: structureMetric
            ? []
            : ['No structure_prediction metric was found in the sampled rows. Records without structure URLs will be skipped.'],
        sampleNames: parsedObjects
            .map((record) => (typeof record.name === 'string' ? record.name : typeof record.id === 'string' ? record.id : null))
            .filter((value): value is string => Boolean(value))
            .slice(0, 3),
    };
}

function detectTabularPreview(text: string): ImportPreview {
    const lines = nonEmptyLines(text);
    if (lines.length === 0) {
        return {
            resolvedFormat: 'unknown',
            label: 'Empty file',
            importable: false,
            recordCount: 0,
            columns: [],
            detectedFields: { sequence: null, plddt: null, structure: null },
            notes: [],
            warnings: ['The selected file is empty.'],
            sampleNames: [],
        };
    }

    const delimiter = detectDelimiter(lines[0]);
    if (!delimiter) {
        return {
            resolvedFormat: 'unknown',
            label: 'Unrecognized text file',
            importable: false,
            recordCount: lines.length,
            columns: [],
            detectedFields: { sequence: null, plddt: null, structure: null },
            notes: [],
            warnings: ['Could not detect CSV/TSV-style columns in the selected file.'],
            sampleNames: [],
        };
    }

    const columns = splitDelimitedLine(lines[0], delimiter)
        .map((column) => column.replace(/^"|"$/g, '').trim())
        .filter(Boolean);
    const looksProteinBaseCsv = columns.includes('id')
        && columns.includes('name')
        && columns.includes('sequence')
        && columns.includes('author')
        && columns.includes('designMethod')
        && columns.includes('evaluations');

    if (looksProteinBaseCsv) {
        return {
            resolvedFormat: 'proteinbase_csv',
            label: 'ProteinBase CSV bundle',
            importable: true,
            recordCount: Math.max(lines.length - 1, 0),
            columns,
            detectedFields: {
                sequence: 'sequence',
                plddt: 'evaluations[*].metric',
                structure: 'evaluations[*].value.url',
            },
            notes: [
                'Current ProteinBase CSV export detected. Import will create a completed job in the Results Viewer.',
                'Structure and confidence metrics are read from the evaluations column.',
            ],
            warnings: [],
            sampleNames: [],
        };
    }

    return {
        resolvedFormat: 'tabular_csv',
        label: delimiter === '\t' ? 'TSV / tabular dataset' : 'CSV / tabular dataset',
        importable: false,
        recordCount: Math.max(lines.length - 1, 0),
        columns,
        detectedFields: {
            sequence: pickLikelyColumn(columns, SEQUENCE_COLUMN_PATTERNS),
            plddt: pickLikelyColumn(columns, PLDDT_COLUMN_PATTERNS),
            structure: pickLikelyColumn(columns, STRUCTURE_COLUMN_PATTERNS),
        },
        notes: [
            'Columns auto-detected; sequence / pLDDT / structure hints are shown when present.',
        ],
        warnings: [
            'Generic CSV / TSV import preview is available, but this table is not a ProteinBase export.',
        ],
        sampleNames: [],
    };
}

function detectImportPreview(file: File, text: string, requestedFormat: RequestedFormat): ImportPreview {
    if (requestedFormat === 'proteinbase_bundle') {
        const extension = file.name.split('.').pop()?.toLowerCase() ?? '';
        const preview = extension === 'csv' ? detectTabularPreview(text) : detectProteinBasePreview(text);
        return preview.resolvedFormat === 'proteinbase_jsonl' || preview.resolvedFormat === 'proteinbase_csv'
            ? preview
            : {
                ...preview,
                warnings: [
                    'ProteinBase was selected manually, but the file did not match the current CSV or legacy JSONL shape.',
                    ...preview.warnings,
                ],
            };
    }

    if (requestedFormat === 'tabular_csv') {
        return detectTabularPreview(text);
    }

    if (requestedFormat === 'jsonl_records') {
        return detectJsonlPreview(text);
    }

    const extension = file.name.split('.').pop()?.toLowerCase() ?? '';
    const firstNonEmptyLine = nonEmptyLines(text)[0] ?? '';
    const looksLikeJsonl = firstNonEmptyLine.startsWith('{') || firstNonEmptyLine.startsWith('[');

    if (extension === 'csv' || extension === 'tsv') {
        return detectTabularPreview(text);
    }

    if (looksLikeJsonl || extension === 'jsonl' || extension === 'ndjson' || extension === 'json') {
        return detectProteinBasePreview(text);
    }

    const proteinBasePreview = detectProteinBasePreview(text);
    if (proteinBasePreview.resolvedFormat === 'proteinbase_jsonl') {
        return proteinBasePreview;
    }

    const tabularPreview = detectTabularPreview(text);
    if (tabularPreview.resolvedFormat === 'tabular_csv') {
        return tabularPreview;
    }

    return proteinBasePreview;
}

function formatRelativeTime(timestamp: string): string {
    const millis = Date.parse(timestamp);
    if (Number.isNaN(millis)) {
        return timestamp;
    }

    const deltaMs = Date.now() - millis;
    const deltaHours = Math.round(deltaMs / (1000 * 60 * 60));
    if (Math.abs(deltaHours) < 24) {
        return `${Math.max(deltaHours, 0)}h ago`;
    }

    const deltaDays = Math.round(deltaHours / 24);
    return `${Math.max(deltaDays, 0)}d ago`;
}

function formatJobSubtitle(job: Job): string {
    const source = job.selection_dataset_name || job.stage_mode || job.model_id || job.mode;
    // Registered native generations and standalone PyTorch Frustratometer jobs publish native results, not Design rows.
    const isNativeResultJob = isNativeBinderGeneration(job) || job.model_id === 'pytorch_frustratometer';
    const count = !job.design_count && isNativeResultJob ? 'native results' : `${(job.design_count ?? 0).toLocaleString()} designs`;
    const chainEntries = Object.entries(resolveJobChainLabels(job));
    const chainSummary = chainEntries.length > 0
        ? ` • ${chainEntries.slice(0, 3).map(([id, name]) => `${id}: ${name}`).join(', ')}`
        : '';
    return `${source} • ${count}${chainSummary} • ${formatRelativeTime(job.created_at)}`;
}

function isPullReadyJob(job: Job): boolean {
    const remote = remoteResultsState(job);
    if (remote) return !remote.busy;
    return (job.remote_state === 'results_available' || job.remote_state === 'result_pull_failed')
        && !['completed', 'running', 'cancelled'].includes(job.status);
}

function getJobBatchId(job: Job): string | null {
    const fromField = typeof job.batch_id === 'string' ? job.batch_id.trim() : '';
    if (fromField) return fromField;
    const fromParams = typeof job.params?.batch_id === 'string' ? job.params.batch_id.trim() : '';
    return fromParams || null;
}

function getJobBatchName(job: Job, batchId: string): string {
    const fromField = typeof job.batch_name === 'string' ? job.batch_name.trim() : '';
    if (fromField) return fromField;
    const fromParams = typeof job.params?.batch_name === 'string' ? job.params.batch_name.trim() : '';
    return fromParams || batchId;
}

type JobListEntry =
    | { kind: 'batch'; batchId: string; batchName: string; jobs: Job[]; readyIds: string[]; latestAt: number }
    | { kind: 'single'; job: Job; latestAt: number };

export function DataViewerLanding({
    jobs,
    jobsLoading,
    onBrowseJobs,
    onSelectJob,
    onImportComplete,
}: DataViewerLandingProps) {
    const queryClient = useQueryClient();
    const [requestedFormat, setRequestedFormat] = useState<RequestedFormat>('auto');
    const [selectedFile, setSelectedFile] = useState<File | null>(null);
    const [boltzSourcePath, setBoltzSourcePath] = useState('');
    const [boltzPreview, setBoltzPreview] = useState<ExternalImportPreview | null>(null);
    const [datasetName, setDatasetName] = useState('');
    const [jobName, setJobName] = useState('');
    const [datasetNameTouched, setDatasetNameTouched] = useState(false);
    const [jobNameTouched, setJobNameTouched] = useState(false);
    const [preview, setPreview] = useState<ImportPreview | null>(null);
    const [previewBusy, setPreviewBusy] = useState(false);
    const [feedback, setFeedback] = useState<FeedbackMessage | null>(null);
    const [listMode, setListMode] = useState<'grouped' | 'flat'>('grouped');
    const [collapsedBatches, setCollapsedBatches] = useState<Record<string, boolean>>({});
    const [pullFeedback, setPullFeedback] = useState<FeedbackMessage | null>(null);

    // Show every available job chronologically — never cap at 6 or hide non-_msa batch runs.
    const allJobs = useMemo(
        () => [...jobs].sort((left, right) => Date.parse(right.created_at) - Date.parse(left.created_at)),
        [jobs],
    );

    const pullReadyJobs = useMemo(() => allJobs.filter(isPullReadyJob), [allJobs]);

    const groupedEntries = useMemo<JobListEntry[]>(() => {
        const batches = new Map<string, { batchId: string; batchName: string; jobs: Job[]; readyIds: string[]; latestAt: number }>();
        const singles: Array<{ kind: 'single'; job: Job; latestAt: number }> = [];
        for (const job of allJobs) {
            const timestamp = Date.parse(job.created_at) || 0;
            const batchId = getJobBatchId(job);
            if (!batchId) {
                singles.push({ kind: 'single', job, latestAt: timestamp });
                continue;
            }
            let group = batches.get(batchId);
            if (!group) {
                group = {
                    batchId,
                    batchName: getJobBatchName(job, batchId),
                    jobs: [],
                    readyIds: [],
                    latestAt: timestamp,
                };
                batches.set(batchId, group);
            }
            group.jobs.push(job);
            if (isPullReadyJob(job)) group.readyIds.push(job.id);
            if (timestamp > group.latestAt) group.latestAt = timestamp;
        }
        const entries: JobListEntry[] = [
            ...Array.from(batches.values(), (group) => ({ kind: 'batch' as const, ...group })),
            ...singles,
        ];
        entries.sort((left, right) => right.latestAt - left.latestAt);
        return entries;
    }, [allJobs]);

    const batchPullMutation = useMutation({
        mutationFn: async (jobIds: string[]) => (await batchPullJobResults(jobIds, 3)).data,
        onMutate: () => {
            setPullFeedback(null);
        },
        onSuccess: async (result) => {
            const parts: string[] = [];
            if (result.accepted.length > 0) parts.push(`Queued pull for ${result.accepted.length} job${result.accepted.length === 1 ? '' : 's'}`);
            if (result.skipped.length > 0) parts.push(`${result.skipped.length} skipped`);
            if (result.errors.length > 0) parts.push(`${result.errors.length} failed`);
            setPullFeedback({
                kind: result.errors.length > 0 && result.accepted.length === 0 ? 'error' : 'success',
                text: parts.join(' · ') || 'Batch pull request accepted.',
            });
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: ['jobs'] }),
                queryClient.invalidateQueries({ queryKey: ['queue'] }),
            ]);
        },
        onError: (error) => {
            setPullFeedback({
                kind: 'error',
                text: error instanceof Error ? error.message : 'Batch pull failed.',
            });
        },
    });

    useEffect(() => {
        let cancelled = false;

        if (requestedFormat === 'boltz_api_run' || !selectedFile) {
            setPreview(null);
            setPreviewBusy(false);
            return () => {
                cancelled = true;
            };
        }

        setPreviewBusy(true);
        setPreview(null);

        const nextDatasetName = prettifyFileStem(selectedFile.name);
        if (!datasetNameTouched) {
            setDatasetName(nextDatasetName);
        }
        if (!jobNameTouched) {
            setJobName(`${nextDatasetName} Import`);
        }

        void (async () => {
            try {
                const text = await selectedFile.text();
                const nextPreview = detectImportPreview(selectedFile, text, requestedFormat);
                if (!cancelled) {
                    setPreview(nextPreview);
                }
            } catch (error) {
                if (!cancelled) {
                    setPreview({
                        resolvedFormat: 'unknown',
                        label: 'Unreadable file',
                        importable: false,
                        recordCount: null,
                        columns: [],
                        detectedFields: { sequence: null, plddt: null, structure: null },
                        notes: [],
                        warnings: [error instanceof Error ? error.message : 'Failed to read the selected file.'],
                        sampleNames: [],
                    });
                }
            } finally {
                if (!cancelled) {
                    setPreviewBusy(false);
                }
            }
        })();

        return () => {
            cancelled = true;
        };
    }, [datasetNameTouched, jobNameTouched, requestedFormat, selectedFile]);

    const boltzPreviewMutation = useMutation({
        mutationFn: async () => {
            const sourcePath = boltzSourcePath.trim();
            if (!sourcePath) {
                throw new Error('Enter the downloaded Boltz API run directory.');
            }
            return (await previewExternalImport(sourcePath)).data;
        },
        onMutate: () => {
            setFeedback(null);
            setBoltzPreview(null);
        },
        onSuccess: (result) => {
            setBoltzPreview(result);
            if (!datasetNameTouched) {
                setDatasetName(`Boltz API ${result.provider_job_id}`);
            }
            if (!jobNameTouched) {
                setJobName(`Imported ${result.provider_job_id}`);
            }
            if (!result.importable) {
                setFeedback({
                    kind: 'error',
                    text: `${result.error_code ?? 'RESOURCE_UNSUPPORTED'}: ${result.errors.join('; ')}`,
                });
            }
        },
        onError: (error) => {
            setFeedback({
                kind: 'error',
                text: error instanceof Error ? error.message : 'Boltz API run preview failed.',
            });
        },
    });

    const importMutation = useMutation({
        mutationFn: async () => {
            const trimmedDatasetName = datasetName.trim();
            if (!trimmedDatasetName) {
                throw new Error('Dataset name is required.');
            }

            if (requestedFormat === 'boltz_api_run') {
                if (!boltzPreview?.importable) {
                    throw new Error(`${boltzPreview?.error_code ?? 'RESOURCE_UNSUPPORTED'}: Preview an importable Boltz API run first.`);
                }
                const queued = await createExternalImport({
                    source_path: boltzSourcePath.trim(),
                    provider: 'boltz_api',
                    preview_fingerprint: boltzPreview.source_fingerprint,
                    dataset_name: trimmedDatasetName,
                    job_name: jobName.trim() || undefined,
                });
                for (let attempt = 0; attempt < 180; attempt += 1) {
                    const current = (await fetchExternalImport(queued.data.id)).data;
                    if (current.state === 'failed') {
                        throw new Error(`${current.failure_code ?? 'IMPORT_FAILED'}: ${current.failure_message ?? 'Boltz API import failed.'}`);
                    }
                    if (current.state === 'completed' && current.bms_job_id) {
                        return (await fetchJobById(current.bms_job_id)).data;
                    }
                    await new Promise((resolve) => window.setTimeout(resolve, 1000));
                }
                throw new Error('Boltz API import is still running after three minutes. It remains durable and can be reopened from recent jobs.');
            }

            if (!selectedFile) {
                throw new Error('Choose a dataset file first.');
            }
            if (!preview?.importable) {
                throw new Error('Only ProteinBase CSV/JSONL and validated Boltz API runs import today.');
            }

            const uploadTarget = `inputs/data_imports/${Date.now()}_${slugify(selectedFile.name)}`;
            const uploadResponse = await uploadFile(uploadTarget, selectedFile);
            const importResponse = await importProteinBaseBundle({
                bundle_path: uploadResponse.data.path,
                dataset_name: trimmedDatasetName,
                job_name: jobName.trim() || undefined,
            });
            return importResponse.data;
        },
        onMutate: () => {
            setFeedback(null);
        },
        onSuccess: async (job) => {
            setFeedback({
                kind: 'success',
                text: `Imported ${job.name} (${job.design_count.toLocaleString()} designs). Opening Results...`,
            });
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: ['jobs'] }),
                queryClient.invalidateQueries({ queryKey: ['job', job.id] }),
            ]);
            onImportComplete(job);
        },
        onError: (error) => {
            setFeedback({
                kind: 'error',
                text: error instanceof Error ? error.message : 'Import failed.',
            });
        },
    });

    return (
        <div data-testid="data-viewer-landing" className="mb-8 w-full">
            <section className="overflow-hidden rounded-3xl border border-slate-800 bg-gradient-to-br from-slate-900/95 via-slate-900/80 to-cyan-950/20 p-5 shadow-2xl shadow-slate-950/40 ring-1 ring-white/[0.025] backdrop-blur sm:p-6">
                <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
                    <div>
                        <div className="text-xs font-semibold uppercase tracking-[0.24em] text-cyan-300">Data hub</div>
                        <h2 className="mt-2 text-2xl font-semibold text-white">Import into Results Viewer</h2>
                        <p className="mt-2 max-w-3xl text-sm text-slate-300">
                            Choose file → preview fields → import completed dataset, or open existing jobs.
                        </p>
                    </div>
                    <button
                        type="button"
                        onClick={onBrowseJobs}
                        className="inline-flex items-center justify-center gap-2 rounded-xl border border-slate-700 bg-slate-950/50 px-4 py-2.5 text-sm font-medium text-slate-100 transition-colors hover:border-cyan-500/40 hover:bg-slate-900"
                    >
                        <span className="text-cyan-300">⌕</span>
                        Open workflow
                    </button>
                </div>

                <div className="mt-5 grid gap-2 rounded-2xl border border-slate-800/80 bg-slate-950/45 p-2 sm:grid-cols-3">
                    {[
                        ['01', 'Choose source', 'Select format and file'],
                        ['02', 'Verify mapping', 'Preview fields and warnings'],
                        ['03', 'Import', 'Create a viewer-ready job'],
                    ].map(([step, title, detail]) => (
                        <div key={step} className="flex items-center gap-3 rounded-xl px-3 py-2.5">
                            <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-cyan-500/20 bg-cyan-500/10 text-xs font-semibold text-cyan-200">
                                {step}
                            </span>
                            <div className="min-w-0">
                                <div className="text-sm font-medium text-slate-100">{title}</div>
                                <div className="truncate text-xs text-slate-500">{detail}</div>
                            </div>
                        </div>
                    ))}
                </div>

                <div className="mt-5 grid items-start gap-5 lg:grid-cols-[minmax(0,1.15fr)_minmax(320px,0.85fr)]">
                    <div className="space-y-4 rounded-2xl border border-slate-800 bg-slate-950/65 p-4 sm:p-5">
                        <div className="grid gap-4 md:grid-cols-2">
                            <label className="space-y-2 text-sm text-slate-200">
                                <span className="block font-medium text-slate-100">Import format</span>
                                <select
                                    value={requestedFormat}
                                    onChange={(event) => setRequestedFormat(event.target.value as RequestedFormat)}
                                    className="w-full rounded-xl border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:border-cyan-500"
                                >
                                    <option value="auto">Auto-detect</option>
                                    <option value="boltz_api_run">Boltz API downloaded run</option>
                                    <option value="proteinbase_bundle">ProteinBase CSV / JSONL bundle</option>
                                    <option value="tabular_csv">Generic CSV / TSV table</option>
                                    <option value="jsonl_records">Generic JSONL records</option>
                                </select>
                            </label>

                            {requestedFormat === 'boltz_api_run' ? (
                                <div className="space-y-2 text-sm text-slate-200">
                                    <span className="block font-medium text-slate-100">Downloaded run directory</span>
                                    <div className="flex gap-2">
                                        <input
                                            type="text"
                                            value={boltzSourcePath}
                                            onChange={(event) => {
                                                setFeedback(null);
                                                setBoltzPreview(null);
                                                setBoltzSourcePath(event.target.value);
                                            }}
                                            placeholder="data/boltz_results/api_runs/sab_pred_..."
                                            className="min-w-0 flex-1 rounded-xl border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none placeholder:text-slate-500 focus:border-cyan-500"
                                        />
                                        <button
                                            type="button"
                                            onClick={() => boltzPreviewMutation.mutate()}
                                            disabled={boltzPreviewMutation.isPending || !boltzSourcePath.trim()}
                                            className="rounded-xl border border-cyan-500/40 bg-cyan-500/10 px-3 py-2 text-sm font-medium text-cyan-100 hover:bg-cyan-500/20 disabled:cursor-not-allowed disabled:opacity-50"
                                        >
                                            {boltzPreviewMutation.isPending ? 'Inspecting…' : 'Preview run'}
                                        </button>
                                    </div>
                                    <p className="text-xs text-slate-500">Use an allowed server path such as data/boltz_results/…. Absolute and escaping paths are rejected.</p>
                                </div>
                            ) : (
                                <label className="space-y-2 text-sm text-slate-200">
                                    <span className="block font-medium text-slate-100">Dataset file</span>
                                    <input
                                        type="file"
                                        accept=".jsonl,.ndjson,.json,.csv,.tsv,.txt"
                                        onChange={(event) => {
                                            setFeedback(null);
                                            setDatasetNameTouched(false);
                                            setJobNameTouched(false);
                                            setSelectedFile(event.target.files?.[0] ?? null);
                                        }}
                                        className="block w-full cursor-pointer rounded-xl border border-dashed border-slate-700 bg-slate-900 px-3 py-2 text-sm text-slate-300 file:mr-4 file:cursor-pointer file:rounded-lg file:border-0 file:bg-cyan-500/20 file:px-3 file:py-1.5 file:text-sm file:font-medium file:text-cyan-200"
                                    />
                                </label>
                            )}
                        </div>

                        <div className="grid gap-4 md:grid-cols-2">
                            <label className="space-y-2 text-sm text-slate-200">
                                <span className="block font-medium text-slate-100">Dataset name</span>
                                <input
                                    type="text"
                                    value={datasetName}
                                    onChange={(event) => {
                                        setDatasetNameTouched(true);
                                        setDatasetName(event.target.value);
                                    }}
                                    placeholder="ProteinBase RBX1 Selected Submissions"
                                    className="w-full rounded-xl border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none placeholder:text-slate-500 focus:border-cyan-500"
                                />
                            </label>

                            <label className="space-y-2 text-sm text-slate-200">
                                <span className="block font-medium text-slate-100">Import job name</span>
                                <input
                                    type="text"
                                    value={jobName}
                                    onChange={(event) => {
                                        setJobNameTouched(true);
                                        setJobName(event.target.value);
                                    }}
                                    placeholder="ProteinBase RBX1 Import"
                                    className="w-full rounded-xl border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none placeholder:text-slate-500 focus:border-cyan-500"
                                />
                            </label>
                        </div>

                        <div className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4">
                            <div className="flex flex-wrap items-center gap-2">
                                <span className="text-sm font-medium text-white">Preview</span>
                                {previewBusy && (
                                    <span className="rounded-full border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-[11px] text-cyan-200">
                                        Inspecting file...
                                    </span>
                                )}
                                {preview && !previewBusy && (
                                    <span className={`rounded-full border px-2 py-0.5 text-[11px] ${preview.importable
                                        ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200'
                                        : 'border-amber-500/30 bg-amber-500/10 text-amber-200'
                                        }`}>
                                        {preview.label}
                                    </span>
                                )}
                                {boltzPreview && requestedFormat === 'boltz_api_run' && (
                                    <span className={`rounded-full border px-2 py-0.5 text-[11px] ${boltzPreview.importable
                                        ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200'
                                        : 'border-rose-500/30 bg-rose-500/10 text-rose-200'
                                        }`}>
                                        {boltzPreview.importable ? 'Server validated' : boltzPreview.error_code ?? 'Not importable'}
                                    </span>
                                )}
                            </div>

                            {requestedFormat === 'boltz_api_run' && !boltzPreview && (
                                <p className="mt-3 text-sm text-slate-400">
                                    Enter an allowed downloaded-run directory and preview it. The server validates run metadata, archive safety, samples, structures, PAE, and provenance before enabling import.
                                </p>
                            )}

                            {requestedFormat === 'boltz_api_run' && boltzPreview && (
                                <div className="mt-4 space-y-4">
                                    <div className="grid gap-3 md:grid-cols-4">
                                        <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3">
                                            <div className="text-[11px] uppercase tracking-[0.18em] text-slate-500">Remote job</div>
                                            <div className="mt-1 truncate text-sm font-medium text-white">{boltzPreview.provider_job_id}</div>
                                        </div>
                                        <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3">
                                            <div className="text-[11px] uppercase tracking-[0.18em] text-slate-500">Resource</div>
                                            <div className="mt-1 text-sm font-medium text-slate-100">{boltzPreview.resource_type}</div>
                                        </div>
                                        <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3">
                                            <div className="text-[11px] uppercase tracking-[0.18em] text-slate-500">Model</div>
                                            <div className="mt-1 text-sm font-medium text-slate-100">{boltzPreview.model ?? 'not reported'}</div>
                                        </div>
                                        <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3">
                                            <div className="text-[11px] uppercase tracking-[0.18em] text-slate-500">Samples</div>
                                            <div className="mt-1 text-lg font-semibold text-white">{boltzPreview.sample_count}</div>
                                        </div>
                                    </div>
                                    <div className="rounded-xl border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs text-slate-300">
                                        <span className="font-semibold text-slate-100">Immutable fingerprint:</span>{' '}
                                        <span className="font-mono">{boltzPreview.source_fingerprint.slice(0, 16)}…</span>
                                    </div>
                                    <div className="flex flex-wrap gap-2">
                                        {boltzPreview.entities.flatMap((entity, entityIndex) => {
                                            const chains = Array.isArray(entity.chain_ids) ? entity.chain_ids.join(', ') : 'unknown';
                                            return [
                                                <span key={`${entityIndex}-${chains}`} className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-300">
                                                    {String(entity.molecule_type ?? 'entity')} · chain {chains}
                                                </span>,
                                            ];
                                        })}
                                    </div>
                                    {boltzPreview.errors.length > 0 && (
                                        <ul className="space-y-2 text-sm text-rose-200">
                                            {boltzPreview.errors.map((message) => (
                                                <li key={message} className="rounded-xl border border-rose-500/30 bg-rose-500/10 px-3 py-2">{message}</li>
                                            ))}
                                        </ul>
                                    )}
                                </div>
                            )}

                            {requestedFormat !== 'boltz_api_run' && !selectedFile && (
                                <p className="mt-3 text-sm text-slate-400">
                                    Drop a dataset file to auto-detect ProteinBase, JSONL, or CSV/TSV.
                                </p>
                            )}

                            {requestedFormat !== 'boltz_api_run' && selectedFile && preview && (
                                <div className="mt-4 space-y-4">
                                    <div className="grid gap-3 md:grid-cols-4">
                                        <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3">
                                            <div className="text-[11px] uppercase tracking-[0.18em] text-slate-500">Rows</div>
                                            <div className="mt-1 text-lg font-semibold text-white">{preview.recordCount ?? '—'}</div>
                                        </div>
                                        <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3">
                                            <div className="text-[11px] uppercase tracking-[0.18em] text-slate-500">Sequence field</div>
                                            <div className="mt-1 text-sm font-medium text-slate-100">{preview.detectedFields.sequence ?? 'not found'}</div>
                                        </div>
                                        <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3">
                                            <div className="text-[11px] uppercase tracking-[0.18em] text-slate-500">pLDDT field</div>
                                            <div className="mt-1 text-sm font-medium text-slate-100">{preview.detectedFields.plddt ?? 'not found'}</div>
                                        </div>
                                        <div className="rounded-xl border border-slate-800 bg-slate-950/80 p-3">
                                            <div className="text-[11px] uppercase tracking-[0.18em] text-slate-500">Structure field</div>
                                            <div className="mt-1 text-sm font-medium text-slate-100">{preview.detectedFields.structure ?? 'not found'}</div>
                                        </div>
                                    </div>

                                    {preview.columns.length > 0 && (
                                        <div>
                                            <div className="mb-2 text-[11px] font-semibold uppercase tracking-[0.18em] text-slate-500">Detected columns</div>
                                            <div className="flex flex-wrap gap-2">
                                                {preview.columns.slice(0, 12).map((column) => (
                                                    <span
                                                        key={column}
                                                        className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-300"
                                                    >
                                                        {column}
                                                    </span>
                                                ))}
                                                {preview.columns.length > 12 && (
                                                    <span className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-400">
                                                        +{preview.columns.length - 12} more
                                                    </span>
                                                )}
                                            </div>
                                        </div>
                                    )}

                                    {preview.sampleNames.length > 0 && (
                                        <div>
                                            <div className="mb-2 text-[11px] font-semibold uppercase tracking-[0.18em] text-slate-500">Sample entries</div>
                                            <div className="flex flex-wrap gap-2">
                                                {preview.sampleNames.map((sampleName) => (
                                                    <span
                                                        key={sampleName}
                                                        className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-1 text-xs text-slate-300"
                                                    >
                                                        {sampleName}
                                                    </span>
                                                ))}
                                            </div>
                                        </div>
                                    )}

                                    <div className="grid gap-4 md:grid-cols-2">
                                        <div>
                                            <div className="mb-2 text-[11px] font-semibold uppercase tracking-[0.18em] text-slate-500">Import handling</div>
                                            <ul className="space-y-2 text-sm text-slate-300">
                                                {preview.notes.map((note) => (
                                                    <li key={note} className="rounded-xl border border-slate-800 bg-slate-950/70 px-3 py-2">
                                                        {note}
                                                    </li>
                                                ))}
                                            </ul>
                                        </div>
                                        <div>
                                            <div className="mb-2 text-[11px] font-semibold uppercase tracking-[0.18em] text-slate-500">Warnings / edge cases</div>
                                            <ul className="space-y-2 text-sm text-slate-300">
                                                {(preview.warnings.length > 0 ? preview.warnings : ['No sampled warnings.']).map((warning) => (
                                                    <li key={warning} className="rounded-xl border border-slate-800 bg-slate-950/70 px-3 py-2">
                                                        {warning}
                                                    </li>
                                                ))}
                                            </ul>
                                        </div>
                                    </div>
                                </div>
                            )}
                        </div>

                        {feedback && (
                            <div className={`rounded-2xl border px-4 py-3 text-sm ${feedback.kind === 'error'
                                ? 'border-rose-500/30 bg-rose-500/10 text-rose-100'
                                : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-100'
                                }`}>
                                {feedback.text}
                            </div>
                        )}

                        <div className="flex flex-wrap gap-3">
                            <button
                                type="button"
                                onClick={() => importMutation.mutate()}
                                disabled={importMutation.isPending || (requestedFormat === 'boltz_api_run'
                                    ? !boltzPreview?.importable
                                    : !preview?.importable || !selectedFile)}
                                className="rounded-xl bg-cyan-500 px-4 py-2.5 text-sm font-semibold text-slate-950 transition-colors hover:bg-cyan-400 disabled:cursor-not-allowed disabled:bg-slate-700 disabled:text-slate-400"
                            >
                                {importMutation.isPending ? 'Importing dataset...' : 'Import into Results Viewer'}
                            </button>
                            <button
                                type="button"
                                onClick={onBrowseJobs}
                                className="rounded-xl border border-slate-700 bg-slate-900 px-4 py-2.5 text-sm font-medium text-slate-100 transition-colors hover:border-slate-500 hover:bg-slate-800"
                            >
                                View existing datasets
                            </button>
                        </div>

                        <div className="flex flex-wrap gap-x-4 gap-y-2 border-t border-slate-800/80 pt-4 text-[11px] text-slate-400">
                            <span className="inline-flex items-center gap-1.5"><span className="text-cyan-300">●</span> Local staged upload</span>
                            <span className="inline-flex items-center gap-1.5"><span className="text-cyan-300">●</span> Preview before import</span>
                            <span className="inline-flex items-center gap-1.5"><span className="text-cyan-300">●</span> Existing job pipeline</span>
                        </div>
                    </div>

                    <div className="space-y-3 rounded-2xl border border-slate-800 bg-slate-950/65 p-4 sm:p-5">
                        <div className="flex flex-wrap items-start justify-between gap-3">
                            <div>
                                <div className="text-xs font-semibold uppercase tracking-[0.24em] text-slate-500">Existing data</div>
                                <h3 className="mt-1.5 text-lg font-semibold text-white">Workflows &amp; imported datasets</h3>
                                <p className="mt-1 text-xs text-slate-400">
                                    {allJobs.length.toLocaleString()} {allJobs.length === 1 ? 'job' : 'jobs'} available
                                </p>
                            </div>
                            <div role="group" aria-label="Job list grouping" className="inline-flex rounded-xl border border-slate-800 bg-slate-900/90 p-0.5 text-xs">
                                <button
                                    type="button"
                                    aria-pressed={listMode === 'grouped'}
                                    onClick={() => setListMode('grouped')}
                                    className={`rounded-lg px-2.5 py-1 font-medium transition-colors ${listMode === 'grouped'
                                        ? 'bg-cyan-500/20 text-cyan-200'
                                        : 'text-slate-400 hover:text-slate-200'
                                        }`}
                                >
                                    Grouped by batch
                                </button>
                                <button
                                    type="button"
                                    aria-pressed={listMode === 'flat'}
                                    onClick={() => setListMode('flat')}
                                    className={`rounded-lg px-2.5 py-1 font-medium transition-colors ${listMode === 'flat'
                                        ? 'bg-cyan-500/20 text-cyan-200'
                                        : 'text-slate-400 hover:text-slate-200'
                                        }`}
                                >
                                    Flat list
                                </button>
                            </div>
                        </div>

                        {pullReadyJobs.length > 0 && (
                            <div
                                data-testid="batch-pull-banner"
                                className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-100"
                            >
                                <span className="font-medium">
                                    {pullReadyJobs.length} remote {pullReadyJobs.length === 1 ? 'job' : 'jobs'} ready to pull
                                </span>
                                <button
                                    type="button"
                                    disabled={batchPullMutation.isPending}
                                    onClick={() => batchPullMutation.mutate(pullReadyJobs.map((job) => job.id))}
                                    className="rounded-lg bg-emerald-500 px-3 py-1 text-xs font-semibold text-slate-950 transition-colors hover:bg-emerald-400 disabled:cursor-not-allowed disabled:opacity-60"
                                >
                                    {batchPullMutation.isPending
                                        ? `Pulling ${pullReadyJobs.length}...`
                                        : `Pull all ${pullReadyJobs.length} ready`}
                                </button>
                            </div>
                        )}

                        {pullFeedback && (
                            <div
                                role="status"
                                className={`rounded-xl border px-3 py-2 text-xs ${pullFeedback.kind === 'error'
                                    ? 'border-rose-500/30 bg-rose-500/10 text-rose-100'
                                    : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-100'
                                    }`}
                            >
                                {pullFeedback.text}
                            </div>
                        )}

                        {jobsLoading && allJobs.length === 0 ? (
                            <div className="rounded-2xl border border-slate-800 bg-slate-900/70 px-4 py-6 text-sm text-slate-400">
                                Loading jobs...
                            </div>
                        ) : allJobs.length === 0 ? (
                            <div className="rounded-2xl border border-dashed border-slate-700 bg-slate-900/70 px-4 py-6 text-sm text-slate-400">
                                No existing protein-design jobs yet. Import a ProteinBase bundle to seed the viewer.
                            </div>
                        ) : (
                            <div className="max-h-[560px] space-y-2.5 overflow-y-auto pr-1">
                                {listMode === 'flat'
                                    ? allJobs.map((job) => {
                                        const ready = isPullReadyJob(job);
                                        const batchId = getJobBatchId(job);
                                        return (
                                            <button
                                                key={job.id}
                                                type="button"
                                                onClick={() => onSelectJob(job.id)}
                                                className="w-full rounded-2xl border border-slate-800 bg-slate-900/80 px-4 py-3 text-left transition-colors hover:border-cyan-500/40 hover:bg-slate-900"
                                            >
                                                <div className="flex items-start justify-between gap-3">
                                                    <div className="min-w-0">
                                                        <div className="flex items-center gap-2">
                                                            <span className="truncate text-sm font-semibold text-white">{job.name}</span>
                                                            {batchId && (
                                                                <span className="shrink-0 rounded-md border border-slate-700 bg-slate-950/80 px-1.5 py-0.5 text-[10px] text-slate-300">
                                                                    {getJobBatchName(job, batchId)}
                                                                </span>
                                                            )}
                                                        </div>
                                                        <div className="mt-1 truncate text-xs text-slate-400">{formatJobSubtitle(job)}</div>
                                                    </div>
                                                    <div className="flex shrink-0 items-center gap-1.5">
                                                        {ready && (
                                                            <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-200">
                                                                {job.remote_state === 'result_pull_failed' ? 'Retry pull' : 'Pull ready'}
                                                            </span>
                                                        )}
                                                        <span className={`rounded-full px-2 py-0.5 text-[11px] ${job.status === 'completed'
                                                            ? 'bg-emerald-500/15 text-emerald-200'
                                                            : job.status === 'running'
                                                                ? 'bg-cyan-500/15 text-cyan-200'
                                                                : job.status === 'failed'
                                                                    ? 'bg-rose-500/15 text-rose-200'
                                                                    : 'bg-slate-700 text-slate-300'
                                                            }`}>
                                                            {job.status}
                                                        </span>
                                                    </div>
                                                </div>
                                            </button>
                                        );
                                    })
                                    : groupedEntries.map((entry) => {
                                        if (entry.kind === 'single') {
                                            const { job } = entry;
                                            const ready = isPullReadyJob(job);
                                            return (
                                                <button
                                                    key={job.id}
                                                    type="button"
                                                    onClick={() => onSelectJob(job.id)}
                                                    className="w-full rounded-2xl border border-slate-800 bg-slate-900/80 px-4 py-3 text-left transition-colors hover:border-cyan-500/40 hover:bg-slate-900"
                                                >
                                                    <div className="flex items-start justify-between gap-3">
                                                        <div className="min-w-0">
                                                            <div className="truncate text-sm font-semibold text-white">{job.name}</div>
                                                            <div className="mt-1 truncate text-xs text-slate-400">{formatJobSubtitle(job)}</div>
                                                        </div>
                                                        <div className="flex shrink-0 items-center gap-1.5">
                                                            {ready && (
                                                                <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-200">
                                                                    {job.remote_state === 'result_pull_failed' ? 'Retry pull' : 'Pull ready'}
                                                                </span>
                                                            )}
                                                            <span className={`rounded-full px-2 py-0.5 text-[11px] ${job.status === 'completed'
                                                                ? 'bg-emerald-500/15 text-emerald-200'
                                                                : job.status === 'running'
                                                                    ? 'bg-cyan-500/15 text-cyan-200'
                                                                    : job.status === 'failed'
                                                                        ? 'bg-rose-500/15 text-rose-200'
                                                                        : 'bg-slate-700 text-slate-300'
                                                                }`}>
                                                                {job.status}
                                                            </span>
                                                        </div>
                                                    </div>
                                                </button>
                                            );
                                        }

                                        const isCollapsed = Boolean(collapsedBatches[entry.batchId]);
                                        return (
                                            <div
                                                key={`batch:${entry.batchId}`}
                                                data-batch-group={entry.batchId}
                                                className="rounded-2xl border border-slate-800 bg-slate-900/60 p-2.5"
                                            >
                                                <div className="flex flex-wrap items-center justify-between gap-2 px-1.5 py-1">
                                                    <button
                                                        type="button"
                                                        aria-expanded={!isCollapsed}
                                                        onClick={() => setCollapsedBatches((prev) => ({ ...prev, [entry.batchId]: !prev[entry.batchId] }))}
                                                        className="flex min-w-0 items-center gap-2 text-left text-xs font-semibold text-cyan-200 hover:text-white"
                                                    >
                                                        <span>{isCollapsed ? '▸' : '▾'}</span>
                                                        <span className="truncate">{entry.batchName}</span>
                                                        <span className="rounded-full bg-slate-800 px-2 py-0.5 text-[10px] font-medium text-slate-300">
                                                            {entry.jobs.length} {entry.jobs.length === 1 ? 'run' : 'runs'}
                                                        </span>
                                                    </button>
                                                    {entry.readyIds.length > 0 && (
                                                        <button
                                                            type="button"
                                                            disabled={batchPullMutation.isPending}
                                                            onClick={() => batchPullMutation.mutate(entry.readyIds)}
                                                            className="rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-200 hover:bg-emerald-500/25 disabled:opacity-50"
                                                        >
                                                            Pull {entry.readyIds.length} ready
                                                        </button>
                                                    )}
                                                </div>
                                                {!isCollapsed && (
                                                    <div className="mt-2 space-y-1.5">
                                                        {entry.jobs.map((job) => {
                                                            const ready = isPullReadyJob(job);
                                                            return (
                                                                <button
                                                                    key={job.id}
                                                                    type="button"
                                                                    onClick={() => onSelectJob(job.id)}
                                                                    className="w-full rounded-xl border border-slate-800/80 bg-slate-950/70 px-3 py-2.5 text-left transition-colors hover:border-cyan-500/40 hover:bg-slate-900"
                                                                >
                                                                    <div className="flex items-start justify-between gap-3">
                                                                        <div className="min-w-0">
                                                                            <div className="truncate text-sm font-medium text-white">{job.name}</div>
                                                                            <div className="mt-0.5 truncate text-xs text-slate-400">{formatJobSubtitle(job)}</div>
                                                                        </div>
                                                                        <div className="flex shrink-0 items-center gap-1.5">
                                                                            {ready && (
                                                                                <span className="rounded-full bg-amber-500/15 px-2 py-0.5 text-[10px] font-medium text-amber-200">
                                                                                    {job.remote_state === 'result_pull_failed' ? 'Retry pull' : 'Pull ready'}
                                                                                </span>
                                                                            )}
                                                                            <span className={`rounded-full px-2 py-0.5 text-[11px] ${job.status === 'completed'
                                                                                ? 'bg-emerald-500/15 text-emerald-200'
                                                                                : job.status === 'running'
                                                                                    ? 'bg-cyan-500/15 text-cyan-200'
                                                                                    : job.status === 'failed'
                                                                                        ? 'bg-rose-500/15 text-rose-200'
                                                                                        : 'bg-slate-700 text-slate-300'
                                                                                }`}>
                                                                                {job.status}
                                                                            </span>
                                                                        </div>
                                                                    </div>
                                                                </button>
                                                            );
                                                        })}
                                                    </div>
                                                )}
                                            </div>
                                        );
                                    })}
                            </div>
                        )}
                    </div>
                </div>
            </section>
            <div className="mt-6">
                <FrustratometerUploadPanel onOpenJob={onSelectJob} />
            </div>
        </div>
    );
}
