import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { requestOntBarcodeBasecallHandoff, type OntRunAutoHandoffState } from '../../lib/api';
import type { WorkflowKey } from '../../lib/nanoporeWorkflow';

const ONT_ANALYZE_WORKFLOW_OPTIONS: ReadonlyArray<{ value: WorkflowKey; label: string }> = [
    { value: 'dna', label: 'DNA / Barcode Basecall' },
    { value: 'clone', label: 'Plasmid Validation' },
    { value: 'bacterialGenomes', label: 'Bacterial Genomes' },
    { value: 'amplicon', label: 'Amplicon' },
    { value: 'aavQc', label: 'AAV QC' },
    { value: 'metagenomics', label: 'Metagenomics' },
    { value: 'wf16s', label: '16S' },
    { value: 'transcriptomes', label: 'Transcriptomes' },
    { value: 'singleCell', label: 'Single Cell' },
    { value: 'humanVariation', label: 'Human Variation' },
    { value: 'somaticVariation', label: 'Somatic Variation' },
];

interface OntRunAnalyzeHandoffProps {
    runId: string;
    autoHandoff?: OntRunAutoHandoffState | null;
    onAnalyzeExistingData: (values?: Record<string, unknown>) => void;
    onErrorMessage: (message: string) => void;
}

function handoffErrorMessage(error: unknown): string {
    if (error && typeof error === 'object') {
        const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail;
        if (typeof detail === 'string') return detail;
        if (detail && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string') {
            return (detail as { message: string }).message;
        }
    }
    return error instanceof Error ? error.message : 'The run could not be opened for analysis';
}

export default function OntRunAnalyzeHandoff({
    runId,
    autoHandoff,
    onAnalyzeExistingData,
    onErrorMessage,
}: OntRunAnalyzeHandoffProps) {
    const [selectedWorkflow, setSelectedWorkflow] = useState<WorkflowKey>('dna');

    const analyzeMutation = useMutation({
        mutationFn: async (workflow: WorkflowKey) => ({
            workflow,
            handoff: (await requestOntBarcodeBasecallHandoff(runId)).data,
        }),
        onSuccess: ({ workflow, handoff }) => onAnalyzeExistingData({
            selectedWorkflow: workflow,
            inputSource: 'pod5',
            pod5Dir: handoff.pod5_dir,
            runModkit: false,
            runFastqQc: false,
            runAssembly: false,
            barcodeKit: handoff.barcode_kit ?? '',
            sampleSheet: handoff.sample_sheet ?? '',
        }),
        onError: (error) => onErrorMessage(handoffErrorMessage(error)),
    });

    return (
        <div className="inline-flex flex-wrap items-center gap-2">
            <select
                aria-label="Analyze run workflow"
                value={selectedWorkflow}
                disabled={analyzeMutation.isPending}
                onChange={(event) => setSelectedWorkflow(event.target.value as WorkflowKey)}
                className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-2 text-xs font-medium text-[var(--text-primary)] disabled:opacity-50"
            >
                {ONT_ANALYZE_WORKFLOW_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                        {option.label}
                    </option>
                ))}
            </select>
            <button
                type="button"
                disabled={analyzeMutation.isPending}
                onClick={() => analyzeMutation.mutate(selectedWorkflow)}
                className="inline-flex rounded-lg bg-[var(--accent-primary)] px-3 py-2 font-semibold text-[var(--text-on-accent)] disabled:opacity-50"
            >
                {analyzeMutation.isPending ? 'Opening…' : 'Analyze run'}
            </button>
            {autoHandoff?.enabled ? (
                <span
                    data-testid="ont-auto-handoff-badge"
                    className={`rounded-full border px-2 py-0.5 text-[10px] font-medium ${
                        autoHandoff.status === 'failed'
                            ? 'border-[color-mix(in_srgb,var(--error)_45%,transparent)] text-[var(--error)]'
                            : 'border-[color-mix(in_srgb,var(--accent-primary)_45%,transparent)] text-[var(--accent-primary)]'
                    }`}
                >
                    {autoHandoff.status === 'ready'
                        ? `Auto-handoff ready (${autoHandoff.mode})`
                        : autoHandoff.status === 'failed'
                            ? `Auto-handoff failed: ${autoHandoff.error ?? 'error'}`
                            : `Auto-handoff armed (${autoHandoff.mode})`}
                </span>
            ) : null}
        </div>
    );
}
