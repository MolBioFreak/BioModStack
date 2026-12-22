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

export const NGS_MODEL_IDS_LIST: readonly string[] = Array.from(NGS_MODEL_IDS);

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
    if (
        (params.get('job_id') || '').trim()
        || (params.get('source_job_id') || '').trim()
        || (params.get('reference_set_id') || '').trim()
        || (params.get('assignment_id') || '').trim()
    ) {
        return 'runs';
    }
    if ((params.get('run_id') || '').trim()) return 'instrument';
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

export const ALIGNMENTS_PREFILL_STORAGE_KEY = 'bms.alignments.prefill.v1';
export const MOLBIO_ALIGNMENT_PREFILL_STORAGE_KEY = 'bms.molbio.alignment.prefill.v1';
export const MOLBIO_ALIGNMENT_CONSUMED_STORAGE_KEY = 'bms.molbio.alignment.consumed.v1';

const MAX_TRACKED_CONSUMED_TRANSFERS = 50;

function readConsumedTransferIds(): string[] {
    try {
        const raw = window.sessionStorage.getItem(MOLBIO_ALIGNMENT_CONSUMED_STORAGE_KEY);
        if (!raw) return [];
        const parsed = JSON.parse(raw);
        return Array.isArray(parsed) ? parsed.filter((id): id is string => typeof id === 'string' && id.length > 0) : [];
    } catch {
        return [];
    }
}

function recordConsumedTransferId(transferId: string): void {
    try {
        const existing = readConsumedTransferIds().filter((id) => id !== transferId);
        existing.push(transferId);
        const bounded = existing.slice(-MAX_TRACKED_CONSUMED_TRANSFERS);
        window.sessionStorage.setItem(MOLBIO_ALIGNMENT_CONSUMED_STORAGE_KEY, JSON.stringify(bounded));
    } catch {
        // Ignore storage quota / private mode failures.
    }
}

export interface AlignmentsFastaHandoff {
    fasta: string;
    molecule: 'dna' | 'rna';
    sourceLabel?: string;
    jobId?: string;
    plasmidPreset?: boolean;
}

export interface MolBioAlignmentHandoff {
    queryName: string;
    querySequence: string;
    sourceJobId?: string;
    sourceLabel?: string;
    transferId?: string;
    targetSequenceId?: string | null;
    targetRevisionId?: string | null;
}

export interface SaveNgsConsensusResponse {
    schema: 'bms.molbio.ngs-consensus-save.v1';
    sequence_id: string;
    revision_id: string;
    name: string;
    length: number;
    is_circular: boolean;
    topology: 'circular' | 'linear';
    gc_content: number;
    feature_count: number;
    features_source: string;
    consensus_source: string;
    source_job_id: string;
    project_id: string | null;
    project_linked: boolean;
    project_link_mode: string | null;
    designer_href: string;
}

export function formatFastaRecord(name: string, sequence: string, lineWidth = 80): string {
    const cleanHeader = (name || 'consensus').replace(/[\r\n]+/g, ' ').trim() || 'consensus';
    const cleanSeq = (sequence || '').replace(/\s+/g, '').toUpperCase();
    const lines: string[] = [`>${cleanHeader}`];
    for (let i = 0; i < cleanSeq.length; i += lineWidth) {
        lines.push(cleanSeq.slice(i, i + lineWidth));
    }
    return `${lines.join('\n')}\n`;
}

export function buildAlignmentsHandoffHref(options: {
    molecule?: 'dna' | 'rna';
    projectId?: string | null;
}): string {
    const params = new URLSearchParams({
        model: 'family_msa_nucleic',
        molecule: options.molecule ?? 'dna',
        prefill: 'ngs',
    });
    if (options.projectId) params.set('project_id', options.projectId);
    return `/alignments?${params.toString()}`;
}

export function stageAlignmentsFastaHandoff(handoff: AlignmentsFastaHandoff & { projectId?: string | null }): string {
    try {
        window.sessionStorage.setItem(ALIGNMENTS_PREFILL_STORAGE_KEY, JSON.stringify({
            fasta: handoff.fasta,
            molecule: handoff.molecule,
            sourceLabel: handoff.sourceLabel,
            jobId: handoff.jobId,
            plasmidPreset: Boolean(handoff.plasmidPreset),
        }));
    } catch {
        // Ignore storage quota / private mode failures.
    }
    return buildAlignmentsHandoffHref({ molecule: handoff.molecule, projectId: handoff.projectId });
}

export function consumeAlignmentsFastaHandoff(): AlignmentsFastaHandoff | null {
    try {
        const raw = window.sessionStorage.getItem(ALIGNMENTS_PREFILL_STORAGE_KEY);
        if (!raw) return null;
        window.sessionStorage.removeItem(ALIGNMENTS_PREFILL_STORAGE_KEY);
        const parsed = JSON.parse(raw) as Partial<AlignmentsFastaHandoff>;
        if (typeof parsed.fasta !== 'string' || !parsed.fasta.trim()) return null;
        return {
            fasta: parsed.fasta,
            molecule: parsed.molecule === 'rna' ? 'rna' : 'dna',
            sourceLabel: typeof parsed.sourceLabel === 'string' ? parsed.sourceLabel : undefined,
            jobId: typeof parsed.jobId === 'string' ? parsed.jobId : undefined,
            plasmidPreset: Boolean(parsed.plasmidPreset),
        };
    } catch {
        return null;
    }
}

export function buildMolBioAlignmentHandoffHref(options?: {
    projectId?: string | null;
    referenceSequenceId?: string | null;
    referenceRevisionId?: string | null;
}): string {
    const params = new URLSearchParams({ panel: 'alignment' });
    if (options?.projectId) params.set('project_id', options.projectId);
    if (options?.referenceSequenceId) params.set('molbio_sequence_id', options.referenceSequenceId);
    if (options?.referenceRevisionId) params.set('molbio_revision_id', options.referenceRevisionId);
    return `/designer?${params.toString()}`;
}

export function stageMolBioAlignmentHandoff(
    handoff: MolBioAlignmentHandoff & {
        projectId?: string | null;
        referenceSequenceId?: string | null;
        referenceRevisionId?: string | null;
    },
): string {
    const transferId = handoff.transferId || `ngs-align-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
    const targetSequenceId = handoff.targetSequenceId ?? handoff.referenceSequenceId ?? null;
    const targetRevisionId = handoff.targetRevisionId ?? handoff.referenceRevisionId ?? null;
    try {
        window.sessionStorage.setItem(MOLBIO_ALIGNMENT_PREFILL_STORAGE_KEY, JSON.stringify({
            queryName: handoff.queryName,
            querySequence: handoff.querySequence,
            sourceJobId: handoff.sourceJobId,
            sourceLabel: handoff.sourceLabel,
            transferId,
            targetSequenceId,
            targetRevisionId,
        }));
    } catch {
        // Ignore storage errors.
    }
    return buildMolBioAlignmentHandoffHref(handoff);
}

export function peekMolBioAlignmentHandoff(): MolBioAlignmentHandoff | null {
    try {
        const raw = window.sessionStorage.getItem(MOLBIO_ALIGNMENT_PREFILL_STORAGE_KEY);
        if (!raw) return null;
        const parsed = JSON.parse(raw) as Partial<MolBioAlignmentHandoff>;
        if (typeof parsed.querySequence !== 'string' || !parsed.querySequence.trim()) return null;
        return {
            queryName: typeof parsed.queryName === 'string' ? parsed.queryName : 'NGS consensus',
            querySequence: parsed.querySequence,
            sourceJobId: typeof parsed.sourceJobId === 'string' ? parsed.sourceJobId : undefined,
            sourceLabel: typeof parsed.sourceLabel === 'string' ? parsed.sourceLabel : undefined,
            transferId: typeof parsed.transferId === 'string' ? parsed.transferId : undefined,
            targetSequenceId: typeof parsed.targetSequenceId === 'string' ? parsed.targetSequenceId : null,
            targetRevisionId: typeof parsed.targetRevisionId === 'string' ? parsed.targetRevisionId : null,
        };
    } catch {
        return null;
    }
}

export function consumeMolBioAlignmentHandoff(
    expectedSequenceId?: string | null,
    expectedRevisionId?: string | null,
): MolBioAlignmentHandoff | null {
    try {
        const parsed = peekMolBioAlignmentHandoff();
        if (!parsed) return null;
        if (
            expectedSequenceId !== undefined
            && parsed.targetSequenceId
            && parsed.targetSequenceId !== expectedSequenceId
        ) {
            return null;
        }
        if (
            expectedRevisionId
            && parsed.targetRevisionId
            && parsed.targetRevisionId !== expectedRevisionId
        ) {
            return null;
        }
        if (parsed.transferId && readConsumedTransferIds().includes(parsed.transferId)) {
            window.sessionStorage.removeItem(MOLBIO_ALIGNMENT_PREFILL_STORAGE_KEY);
            return null;
        }
        window.sessionStorage.removeItem(MOLBIO_ALIGNMENT_PREFILL_STORAGE_KEY);
        if (parsed.transferId) {
            recordConsumedTransferId(parsed.transferId);
        }
        return parsed;
    } catch {
        return null;
    }
}
