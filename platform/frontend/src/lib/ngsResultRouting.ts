export interface NgsJobRouteIdentity {
    id: string;
    model_id?: string | null;
    mode?: string | null;
    params?: Record<string, unknown> | null;
}

export type NgsToolkitView = 'launch' | 'instrument' | 'raw-signal' | 'runs';

const NGS_MODEL_IDS = new Set([
    'nanopore',
    'ont_basecall_dna',
    'ont_basecall_rna',
    'ont_plasmid_qc',
    'ont_construct_screening',
    'ont_methylation_analysis',
    'ont_fastq_qc',
    'ont_pooled_reference_assignment',
    'wf_clone_validation',
    'wf_bacterial_genomes',
    'wf_amplicon',
    'wf_aav_qc',
    'wf_metagenomics',
    'wf_16s',
    'wf_transcriptomes',
    'wf_single_cell',
    'wf_human_variation',
    'wf_somatic_variation',
]);

const NGS_WORKFLOW_IDS = new Set([
    'ont_basecall_dna',
    'ont_basecall_rna',
    'ont_plasmid_qc',
    'ont_construct_screening',
    'ont_methylation_analysis',
    'ont_fastq_qc',
    'ont_pooled_reference_assignment',
    'wf_clone_validation',
    'basecall_dna',
    'basecall_rna',
    'plasmid_qc',
    'construct_screening',
    'methylation_analysis',
    'fastq_qc',
    'pooled_reference_assignment',
    'pooled-reference-assignment',
    'wf_clone',
    'clone_validation',
    'wf_bacterial_genomes',
    'wf-bacterial-genomes',
    'bacterial_genomes',
    'wf_amplicon',
    'wf-amplicon',
    'amplicon',
    'wf_aav_qc',
    'wf-aav-qc',
    'aav_qc',
    'wf_metagenomics',
    'wf-metagenomics',
    'metagenomics',
    'wf_16s',
    'wf-16s',
    '16s',
    'wf_transcriptomes',
    'wf-transcriptomes',
    'transcriptomes',
    'wf_single_cell',
    'wf-single-cell',
    'single_cell',
    'wf_human_variation',
    'wf-human-variation',
    'human_variation',
    'wf_somatic_variation',
    'wf-somatic-variation',
    'somatic_variation',
]);

const LEGACY_NGS_MODES = new Set([
    ...NGS_WORKFLOW_IDS,
    'nanopore_methylation',
]);

function routeIdentity(value: unknown): string {
    return typeof value === 'string' ? value.trim().toLowerCase() : '';
}

export function isNgsJob(job: Pick<NgsJobRouteIdentity, 'model_id' | 'mode' | 'params'>): boolean {
    const modelId = routeIdentity(job.model_id);
    if (NGS_MODEL_IDS.has(modelId)) return true;
    if (modelId) return false;

    const params = job.params && typeof job.params === 'object' ? job.params : {};
    const workflowId = routeIdentity(params.ont_workflow_id || params.workflow_id);
    if (NGS_WORKFLOW_IDS.has(workflowId)) return true;

    return LEGACY_NGS_MODES.has(routeIdentity(job.mode));
}

export function ngsResultHref(jobId: string, currentSearch = ''): string {
    if (!currentSearch) {
        return `/ngs?section=analyses&job_id=${encodeURIComponent(jobId)}`;
    }
    const params = new URLSearchParams(currentSearch);
    // A new result keeps Experiment context, not another run's viewer/selection.
    for (const key of ['view', 'viewer_session_id', 'run_id', 'reference_set_id', 'assignment_id']) params.delete(key);
    params.set('section', 'analyses');
    params.set('job_id', jobId);
    return `/ngs?${params.toString()}`;
}

export function ngsToolkitViewFromSearch(search: string): NgsToolkitView {
    const params = new URLSearchParams(search);
    const section = (params.get('section') || '').trim().toLowerCase();
    if (section === 'analyses' || section === 'evidence') return 'runs';
    if ((params.get('view') || '').trim().toLowerCase() === 'workbench') return 'runs';
    if (section === 'instrument') return 'instrument';
    if (section === 'raw-signal') return 'raw-signal';
    if ((params.get('job_id') || '').trim()) return 'runs';
    return 'launch';
}

export function ngsToolkitSearchForView(search: string, view: NgsToolkitView): string {
    const params = new URLSearchParams(search);
    if (view === 'runs') {
        params.set('section', 'analyses');
    } else {
        params.delete('job_id');
        params.delete('view');
        params.delete('viewer_session_id');
        if (view === 'instrument' || view === 'raw-signal') params.set('section', view);
        else params.delete('section');
    }
    const value = params.toString();
    return value ? `?${value}` : '';
}

export function ngsJobShouldPoll(status: string | null | undefined): boolean {
    return ['pending', 'queued', 'running', 'starting', 'cancelling', 'canceling'].includes(
        (status || '').trim().toLowerCase(),
    );
}
