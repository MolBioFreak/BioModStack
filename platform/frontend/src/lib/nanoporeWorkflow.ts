export type Epi2meWave1WorkflowKey = 'bacterialGenomes' | 'amplicon' | 'aavQc';

export type Epi2meWave23WorkflowKey =
    | 'metagenomics'
    | 'wf16s'
    | 'transcriptomes'
    | 'singleCell'
    | 'humanVariation'
    | 'somaticVariation';

export type WorkflowKey =
    | 'clone' | 'plasmidQc' | 'constructScreening' | 'fastqQc'
    | 'dna' | 'rna' | 'modified' | 'pooledAssignment'
    | Epi2meWave1WorkflowKey
    | Epi2meWave23WorkflowKey;

/** Exact canonical ONT workflow id (ont_ngs_contract.CANONICAL_ONT_WORKFLOWS) for each form key. */
export const ONT_WORKFLOW_ID_BY_KEY: Readonly<Record<WorkflowKey, string>> = {
    dna: 'ont_basecall_dna',
    rna: 'ont_basecall_rna',
    plasmidQc: 'ont_plasmid_qc',
    constructScreening: 'ont_construct_screening',
    modified: 'ont_methylation_analysis',
    clone: 'wf_clone_validation',
    fastqQc: 'ont_fastq_qc',
    pooledAssignment: 'ont_pooled_reference_assignment',
    bacterialGenomes: 'wf_bacterial_genomes',
    amplicon: 'wf_amplicon',
    aavQc: 'wf_aav_qc',
    metagenomics: 'wf_metagenomics',
    wf16s: 'wf_16s',
    transcriptomes: 'wf_transcriptomes',
    singleCell: 'wf_single_cell',
    humanVariation: 'wf_human_variation',
    somaticVariation: 'wf_somatic_variation',
};

const EPI2ME_WAVE1_WORKFLOW_KEYS: ReadonlySet<string> = new Set<Epi2meWave1WorkflowKey>([
    'bacterialGenomes',
    'amplicon',
    'aavQc',
]);

const EPI2ME_WAVE23_WORKFLOW_KEYS: ReadonlySet<string> = new Set<Epi2meWave23WorkflowKey>([
    'metagenomics',
    'wf16s',
    'transcriptomes',
    'singleCell',
    'humanVariation',
    'somaticVariation',
]);

const WORKFLOW_KEY_BY_ONT_ID: Readonly<Record<string, WorkflowKey>> = Object.fromEntries(
    Object.entries(ONT_WORKFLOW_ID_BY_KEY).map(([key, id]) => [id, key as WorkflowKey]),
);

export function isNanoporeWorkflowKey(value: unknown): value is WorkflowKey {
    return typeof value === 'string' && Object.prototype.hasOwnProperty.call(ONT_WORKFLOW_ID_BY_KEY, value);
}

export function isEpi2meWave1WorkflowKey(value: unknown): value is Epi2meWave1WorkflowKey {
    return typeof value === 'string' && EPI2ME_WAVE1_WORKFLOW_KEYS.has(value);
}

export function isEpi2meWave23WorkflowKey(value: unknown): value is Epi2meWave23WorkflowKey {
    return typeof value === 'string' && EPI2ME_WAVE23_WORKFLOW_KEYS.has(value);
}

export function isEpi2meWorkflowKey(value: unknown): value is Epi2meWave1WorkflowKey | Epi2meWave23WorkflowKey {
    return isEpi2meWave1WorkflowKey(value) || isEpi2meWave23WorkflowKey(value);
}

/** Resolve a workflow only by its exact canonical id; unknown ids return null and are never guessed. */
export function workflowKeyForOntWorkflowId(workflowId: unknown): WorkflowKey | null {
    if (typeof workflowId !== 'string') return null;
    return Object.prototype.hasOwnProperty.call(WORKFLOW_KEY_BY_ONT_ID, workflowId)
        ? WORKFLOW_KEY_BY_ONT_ID[workflowId]
        : null;
}
