import type { Job } from '../../../lib/api';
import { ngsArtifactUrl, type NgsPackageArtifact } from '../../../lib/ngsArtifacts';
import {
    collectPathsForStageAliases,
    collectStageOutputPaths,
    dedupePaths,
    filterPathsByRunPrefix,
    findFirstMatchingPath,
    hasMeaningfulValue,
    resolveFastqQcEnabled,
    resolveRunPrefix,
} from './artifactPaths';
import {
    DIMER_STAGE_ALIASES,
    MULTIMER_STAGE_ALIASES,
    type MultimerArtifacts,
    type StageOutputsMap,
} from './types';

export function resolveMultimerArtifacts(job: Job | null, stageOutputs: StageOutputsMap, artifacts: NgsPackageArtifact[]): MultimerArtifacts {
    const toStreamHref = (path: string, jobId?: string) => ngsArtifactUrl(path, jobId, artifacts);

    if (!job) {
        return {
            summaryPath: null,
            summaryUrl: null,
            lengthsPath: null,
            lengthsUrl: null,
            candidatesPath: null,
            candidatesUrl: null,
            logPath: null,
            logUrl: null,
            dimerSummaryPath: null,
            dimerSummaryUrl: null,
            dimerConsensusPath: null,
            dimerConsensusUrl: null,
            dominantDimerConsensusPath: null,
            dominantDimerConsensusUrl: null,
            missingReason: 'Select a run to inspect multimer QC outputs.',
        };
    }

    const params = (job.params || {}) as Record<string, unknown>;
    const hasFastq = hasMeaningfulValue(params.fastq_path);
    const runFastqQc = resolveFastqQcEnabled(params, hasFastq);
    const paths = collectStageOutputPaths(stageOutputs);
    const multimerPaths = collectPathsForStageAliases(stageOutputs, MULTIMER_STAGE_ALIASES);
    const dimerPaths = collectPathsForStageAliases(stageOutputs, DIMER_STAGE_ALIASES);
    const runPrefix = resolveRunPrefix(job.output_dir, paths);
    const scopedPaths = filterPathsByRunPrefix(paths, runPrefix);
    const scopedStagePaths = dedupePaths([
        ...filterPathsByRunPrefix(multimerPaths, runPrefix),
        ...filterPathsByRunPrefix(dimerPaths, runPrefix),
    ]);
    const stagePaths = dedupePaths([...multimerPaths, ...dimerPaths]);
    const candidateBase = runPrefix
        ? (scopedStagePaths.length > 0 ? scopedStagePaths : scopedPaths)
        : (stagePaths.length > 0 ? stagePaths : paths);
    const candidates = dedupePaths([
        ...candidateBase,
        ...artifacts.filter((a) => a.state === 'present' && a.filename).map((a) => `/${a.source}/${a.filename}`),
    ]);

    const summaryPath = findFirstMatchingPath(candidates, [/\/fastq_qc\/fastq_qc_summary\.tsv$/i, /(^|\/)fastq_qc_summary\.tsv$/i, /\/multimer_qc\/multimer_summary\.tsv$/i, /(^|\/)multimer_summary\.tsv$/i]);
    const lengthsPath = findFirstMatchingPath(candidates, [/\/fastq_qc\/read_lengths\.tsv$/i, /(^|\/)read_lengths\.tsv$/i]);
    const candidatesPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/multimer_candidates\.tsv$/i, /(^|\/)multimer_candidates\.tsv$/i]);
    const logPath = findFirstMatchingPath(candidates, [/\/fastq_qc\/fastq_qc\.log$/i, /(^|\/)fastq_qc\.log$/i, /\/multimer_qc\/multimer_qc\.log$/i, /(^|\/)multimer_qc\.log$/i]);
    const dimerSummaryPath = findFirstMatchingPath(candidates, [/\/fastq_qc\/fastq_alignment_stats\.tsv$/i, /(^|\/)fastq_alignment_stats\.tsv$/i, /\/multimer_qc\/dimer_analysis_summary\.tsv$/i, /(^|\/)dimer_analysis_summary\.tsv$/i]);
    const dimerConsensusPath = findFirstMatchingPath(candidates, [/\/fastq_qc\/fastq_consensus\.fasta$/i, /(^|\/)fastq_consensus\.fasta$/i, /\/multimer_qc\/dimer_consensus\.fasta$/i, /(^|\/)dimer_consensus\.fasta$/i]);
    const dominantDimerConsensusPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dominant_dimer_consensus\.fasta$/i, /(^|\/)dominant_dimer_consensus\.fasta$/i]);

    const cacheKey = job.id;
    const summaryUrl = summaryPath ? toStreamHref(summaryPath, cacheKey) : null;
    const lengthsUrl = lengthsPath ? toStreamHref(lengthsPath, cacheKey) : null;
    const candidatesUrl = candidatesPath ? toStreamHref(candidatesPath, cacheKey) : null;
    const logUrl = logPath ? toStreamHref(logPath, cacheKey) : null;
    const dimerSummaryUrl = dimerSummaryPath ? toStreamHref(dimerSummaryPath, cacheKey) : null;
    const dimerConsensusUrl = dimerConsensusPath ? toStreamHref(dimerConsensusPath, cacheKey) : null;
    const dominantDimerConsensusUrl = dominantDimerConsensusPath ? toStreamHref(dominantDimerConsensusPath, cacheKey) : null;

    let missingReason: string | null = null;
    if (!hasFastq) {
        missingReason = 'Run does not include FASTQ input.';
    } else if (!runFastqQc) {
        missingReason = 'FASTQ plasmid QC is disabled for this run.';
    } else if (!summaryUrl && !lengthsUrl && !candidatesUrl && !dimerSummaryUrl && !dimerConsensusUrl) {
        missingReason = 'No multimer QC outputs found yet.';
    }

    return {
        summaryPath,
        summaryUrl,
        lengthsPath,
        lengthsUrl,
        candidatesPath,
        candidatesUrl,
        logPath,
        logUrl,
        dimerSummaryPath,
        dimerSummaryUrl,
        dimerConsensusPath,
        dimerConsensusUrl,
        dominantDimerConsensusPath,
        dominantDimerConsensusUrl,
        missingReason,
    };
}
