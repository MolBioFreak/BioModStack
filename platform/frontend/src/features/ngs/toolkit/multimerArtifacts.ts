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
            dimerFastqPath: null,
            dimerFastqUrl: null,
            dimerFastaPath: null,
            dimerFastaUrl: null,
            dimerLengthsPath: null,
            dimerLengthsUrl: null,
            dimerSummaryPath: null,
            dimerSummaryUrl: null,
            dimerConsensusPath: null,
            dimerConsensusUrl: null,
            dominantDimerConsensusPath: null,
            dominantDimerConsensusUrl: null,
            dominantDimerConsensusMetadataPath: null,
            dominantDimerConsensusMetadataUrl: null,
            dimerJunctionPath: null,
            dimerJunctionUrl: null,
            dimerJunctionEventsPath: null,
            dimerJunctionEventsUrl: null,
            dimerJunctionClustersPath: null,
            dimerJunctionClustersUrl: null,
            dimerJunctionHotspotsPath: null,
            dimerJunctionHotspotsUrl: null,
            dimerJunctionRotatedPath: null,
            dimerJunctionRotatedUrl: null,
            dimerJunctionRotationSummaryPath: null,
            dimerJunctionRotationSummaryUrl: null,
            dimerBreakpointScreenPath: null,
            dimerBreakpointScreenUrl: null,
            dimerBreakpointSequencesPath: null,
            dimerBreakpointSequencesUrl: null,
            dimerSecondaryAnomaliesPath: null,
            dimerSecondaryAnomaliesUrl: null,
            dimerSecondarySummaryPath: null,
            dimerSecondarySummaryUrl: null,
            dimerReadsPath: null,
            dimerReadsUrl: null,
            dimerReadLedgerPath: null,
            dimerReadLedgerUrl: null,
            dimerBreakpointReadsPath: null,
            dimerBreakpointReadsUrl: null,
            dimerRotatedRemapSummaryPath: null,
            dimerRotatedRemapSummaryUrl: null,
            dimerRotatedRemapBreakpointsPath: null,
            dimerRotatedRemapBreakpointsUrl: null,
            dimerBamPath: null,
            dimerBamUrl: null,
            dimerBaiPath: null,
            dimerBaiUrl: null,
            dimerReferencePath: null,
            dimerReferenceUrl: null,
            dimerReferenceIndexPath: null,
            dimerReferenceIndexUrl: null,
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
    const scopedMultimerPaths = filterPathsByRunPrefix(multimerPaths, runPrefix);
    const scopedDimerPaths = filterPathsByRunPrefix(dimerPaths, runPrefix);
    const scopedStagePaths = dedupePaths([...scopedMultimerPaths, ...scopedDimerPaths]);
    const stagePaths = dedupePaths([...multimerPaths, ...dimerPaths]);
    const candidateBase = runPrefix
        ? (scopedStagePaths.length > 0 ? scopedStagePaths : scopedPaths)
        : (stagePaths.length > 0 ? stagePaths : paths);
    const candidates = dedupePaths([...candidateBase, ...artifacts.filter(a => a.state === 'present' && a.filename).map(a => `/${a.source}/${a.filename}`)]);

    const summaryPath = findFirstMatchingPath(candidates, [/\/fastq_qc\/fastq_qc_summary\.tsv$/i, /(^|\/)fastq_qc_summary\.tsv$/i, /\/multimer_qc\/multimer_summary\.tsv$/i, /(^|\/)multimer_summary\.tsv$/i]);
    const lengthsPath = findFirstMatchingPath(candidates, [/\/fastq_qc\/read_lengths\.tsv$/i, /(^|\/)read_lengths\.tsv$/i]);
    const candidatesPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/multimer_candidates\.tsv$/i, /(^|\/)multimer_candidates\.tsv$/i]);
    const logPath = findFirstMatchingPath(candidates, [/\/fastq_qc\/fastq_qc\.log$/i, /(^|\/)fastq_qc\.log$/i, /\/multimer_qc\/multimer_qc\.log$/i, /(^|\/)multimer_qc\.log$/i]);
    const dimerFastqPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_candidates\.fastq$/i, /(^|\/)dimer_candidates\.fastq$/i]);
    const dimerFastaPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_candidates\.fasta$/i, /(^|\/)dimer_candidates\.fasta$/i]);
    const dimerLengthsPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_read_lengths\.tsv$/i, /(^|\/)dimer_read_lengths\.tsv$/i]);
    const dimerSummaryPath = findFirstMatchingPath(candidates, [/\/fastq_qc\/fastq_alignment_stats\.tsv$/i, /(^|\/)fastq_alignment_stats\.tsv$/i, /\/multimer_qc\/dimer_analysis_summary\.tsv$/i, /(^|\/)dimer_analysis_summary\.tsv$/i]);
    const dimerConsensusPath = findFirstMatchingPath(candidates, [/\/fastq_qc\/fastq_consensus\.fasta$/i, /(^|\/)fastq_consensus\.fasta$/i, /\/multimer_qc\/dimer_consensus\.fasta$/i, /(^|\/)dimer_consensus\.fasta$/i]);
    const dominantDimerConsensusPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dominant_dimer_consensus\.fasta$/i, /(^|\/)dominant_dimer_consensus\.fasta$/i]);
    const dominantDimerConsensusMetadataPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dominant_dimer_consensus_metadata\.tsv$/i, /(^|\/)dominant_dimer_consensus_metadata\.tsv$/i]);
    const dimerCanonicalEvidencePath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_evidence_by_position\.tsv$/i, /(^|\/)dimer_evidence_by_position\.tsv$/i]);
    const dimerCanonicalReadEventsPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_read_events\.tsv$/i, /(^|\/)dimer_read_events\.tsv$/i]);
    const dimerJunctionPathLegacy = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_junction_profile\.tsv$/i, /(^|\/)dimer_junction_profile\.tsv$/i]);
    const dimerJunctionEventsPathLegacy = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_junction_events\.tsv$/i, /(^|\/)dimer_junction_events\.tsv$/i]);
    const dimerJunctionClustersPathLegacy = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_junction_clusters\.tsv$/i, /(^|\/)dimer_junction_clusters\.tsv$/i]);
    const dimerJunctionHotspotsPathLegacy = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_junction_hotspots\.tsv$/i, /(^|\/)dimer_junction_hotspots\.tsv$/i]);
    const dimerJunctionPath = dimerJunctionPathLegacy || dimerCanonicalEvidencePath;
    const dimerJunctionEventsPath = dimerJunctionEventsPathLegacy || dimerCanonicalReadEventsPath;
    const dimerJunctionClustersPath = dimerJunctionClustersPathLegacy || dimerCanonicalEvidencePath;
    const dimerJunctionHotspotsPath = dimerJunctionHotspotsPathLegacy || dimerCanonicalEvidencePath;
    const dimerJunctionRotatedPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_junction_rotated_profile\.tsv$/i, /(^|\/)dimer_junction_rotated_profile\.tsv$/i]);
    const dimerJunctionRotationSummaryPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_junction_rotation_summary\.tsv$/i, /(^|\/)dimer_junction_rotation_summary\.tsv$/i]);
    const dimerBreakpointScreenPathLegacy = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_breakpoint_screen\.tsv$/i, /(^|\/)dimer_breakpoint_screen\.tsv$/i]);
    const dimerBreakpointScreenPath = dimerBreakpointScreenPathLegacy || dimerCanonicalEvidencePath;
    const dimerBreakpointSequencesPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_breakpoint_sequences\.tsv$/i, /(^|\/)dimer_breakpoint_sequences\.tsv$/i]);
    const dimerSecondaryAnomaliesPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_secondary_anomalies\.tsv$/i, /(^|\/)dimer_secondary_anomalies\.tsv$/i]);
    const dimerSecondarySummaryPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_secondary_summary\.tsv$/i, /(^|\/)dimer_secondary_summary\.tsv$/i]);
    const dimerReadsPathLegacy = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_read_junctions\.tsv$/i, /(^|\/)dimer_read_junctions\.tsv$/i]);
    const dimerReadsPath = dimerReadsPathLegacy || dimerCanonicalReadEventsPath;
    const dimerReadLedgerPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_read_ledger\.tsv$/i, /(^|\/)dimer_read_ledger\.tsv$/i]);
    const dimerBreakpointReadsPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_breakpoint_reads\.tsv$/i, /(^|\/)dimer_breakpoint_reads\.tsv$/i]);
    const dimerRotatedRemapSummaryPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_rotated_remap_summary\.tsv$/i, /(^|\/)dimer_rotated_remap_summary\.tsv$/i]);
    const dimerRotatedRemapBreakpointsPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_rotated_remap_breakpoints\.tsv$/i, /(^|\/)dimer_rotated_remap_breakpoints\.tsv$/i]);
    const dimerBamPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_candidates\.aligned\.bam$/i, /(^|\/)dimer_candidates\.aligned\.bam$/i]);
    const dimerBaiPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_candidates\.aligned\.bam\.(bai|csi)$/i, /(^|\/)dimer_candidates\.aligned\.bam\.(bai|csi)$/i]);
    const dimerReferencePath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_reference\.fasta$/i, /(^|\/)dimer_reference\.fasta$/i]);
    const dimerReferenceIndexPath = findFirstMatchingPath(candidates, [/\/multimer_qc\/dimer_reference\.fasta\.fai$/i, /(^|\/)dimer_reference\.fasta\.fai$/i]);

    const cacheKey = job.id;
    const summaryUrl = summaryPath ? toStreamHref(summaryPath, cacheKey) : null;
    const lengthsUrl = lengthsPath ? toStreamHref(lengthsPath, cacheKey) : null;
    const candidatesUrl = candidatesPath ? toStreamHref(candidatesPath, cacheKey) : null;
    const logUrl = logPath ? toStreamHref(logPath, cacheKey) : null;
    const dimerFastqUrl = dimerFastqPath ? toStreamHref(dimerFastqPath, cacheKey) : null;
    const dimerFastaUrl = dimerFastaPath ? toStreamHref(dimerFastaPath, cacheKey) : null;
    const dimerLengthsUrl = dimerLengthsPath ? toStreamHref(dimerLengthsPath, cacheKey) : null;
    const dimerSummaryUrl = dimerSummaryPath ? toStreamHref(dimerSummaryPath, cacheKey) : null;
    const dimerConsensusUrl = dimerConsensusPath ? toStreamHref(dimerConsensusPath, cacheKey) : null;
    const dominantDimerConsensusUrl = dominantDimerConsensusPath ? toStreamHref(dominantDimerConsensusPath, cacheKey) : null;
    const dominantDimerConsensusMetadataUrl = dominantDimerConsensusMetadataPath ? toStreamHref(dominantDimerConsensusMetadataPath, cacheKey) : null;
    const dimerJunctionUrl = dimerJunctionPath ? toStreamHref(dimerJunctionPath, cacheKey) : null;
    const dimerJunctionEventsUrl = dimerJunctionEventsPath ? toStreamHref(dimerJunctionEventsPath, cacheKey) : null;
    const dimerJunctionClustersUrl = dimerJunctionClustersPath ? toStreamHref(dimerJunctionClustersPath, cacheKey) : null;
    const dimerJunctionHotspotsUrl = dimerJunctionHotspotsPath ? toStreamHref(dimerJunctionHotspotsPath, cacheKey) : null;
    const dimerJunctionRotatedUrl = dimerJunctionRotatedPath ? toStreamHref(dimerJunctionRotatedPath, cacheKey) : null;
    const dimerJunctionRotationSummaryUrl = dimerJunctionRotationSummaryPath ? toStreamHref(dimerJunctionRotationSummaryPath, cacheKey) : null;
    const dimerBreakpointScreenUrl = dimerBreakpointScreenPath ? toStreamHref(dimerBreakpointScreenPath, cacheKey) : null;
    const dimerBreakpointSequencesUrl = dimerBreakpointSequencesPath ? toStreamHref(dimerBreakpointSequencesPath, cacheKey) : null;
    const dimerSecondaryAnomaliesUrl = dimerSecondaryAnomaliesPath ? toStreamHref(dimerSecondaryAnomaliesPath, cacheKey) : null;
    const dimerSecondarySummaryUrl = dimerSecondarySummaryPath ? toStreamHref(dimerSecondarySummaryPath, cacheKey) : null;
    const dimerReadsUrl = dimerReadsPath ? toStreamHref(dimerReadsPath, cacheKey) : null;
    const dimerReadLedgerUrl = dimerReadLedgerPath ? toStreamHref(dimerReadLedgerPath, cacheKey) : null;
    const dimerBreakpointReadsUrl = dimerBreakpointReadsPath ? toStreamHref(dimerBreakpointReadsPath, cacheKey) : null;
    const dimerRotatedRemapSummaryUrl = dimerRotatedRemapSummaryPath ? toStreamHref(dimerRotatedRemapSummaryPath, cacheKey) : null;
    const dimerRotatedRemapBreakpointsUrl = dimerRotatedRemapBreakpointsPath ? toStreamHref(dimerRotatedRemapBreakpointsPath, cacheKey) : null;
    const dimerBamUrl = dimerBamPath ? toStreamHref(dimerBamPath, cacheKey) : null;
    const dimerBaiUrl = dimerBaiPath ? toStreamHref(dimerBaiPath, cacheKey) : null;
    const dimerReferenceUrl = dimerReferencePath ? toStreamHref(dimerReferencePath, cacheKey) : null;
    const dimerReferenceIndexUrl = dimerReferenceIndexPath ? toStreamHref(dimerReferenceIndexPath, cacheKey) : null;

    let missingReason: string | null = null;
    if (!hasFastq) {
        missingReason = 'Run does not include FASTQ input.';
    } else if (!runFastqQc) {
        missingReason = 'FASTQ plasmid QC is disabled for this run.';
    } else if (
        !summaryUrl
        && !lengthsUrl
        && !candidatesUrl
        && !dimerSummaryUrl
        && !dimerJunctionUrl
        && !dimerJunctionEventsUrl
        && !dimerJunctionClustersUrl
        && !dimerJunctionHotspotsUrl
        && !dimerJunctionRotatedUrl
        && !dimerJunctionRotationSummaryUrl
        && !dimerBreakpointScreenUrl
        && !dimerBreakpointSequencesUrl
        && !dimerSecondaryAnomaliesUrl
        && !dimerSecondarySummaryUrl
        && !dimerConsensusUrl
        && !dimerReadsUrl
        && !dimerReadLedgerUrl
        && !dimerBreakpointReadsUrl
        && !dimerRotatedRemapSummaryUrl
        && !dimerRotatedRemapBreakpointsUrl
    ) {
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
        dimerFastqPath,
        dimerFastqUrl,
        dimerFastaPath,
        dimerFastaUrl,
        dimerLengthsPath,
        dimerLengthsUrl,
        dimerSummaryPath,
        dimerSummaryUrl,
        dimerConsensusPath,
        dimerConsensusUrl,
        dominantDimerConsensusPath,
        dominantDimerConsensusUrl,
        dominantDimerConsensusMetadataPath,
        dominantDimerConsensusMetadataUrl,
        dimerJunctionPath,
        dimerJunctionUrl,
        dimerJunctionEventsPath,
        dimerJunctionEventsUrl,
        dimerJunctionClustersPath,
        dimerJunctionClustersUrl,
        dimerJunctionHotspotsPath,
        dimerJunctionHotspotsUrl,
        dimerJunctionRotatedPath,
        dimerJunctionRotatedUrl,
        dimerJunctionRotationSummaryPath,
        dimerJunctionRotationSummaryUrl,
        dimerBreakpointScreenPath,
        dimerBreakpointScreenUrl,
        dimerBreakpointSequencesPath,
        dimerBreakpointSequencesUrl,
        dimerSecondaryAnomaliesPath,
        dimerSecondaryAnomaliesUrl,
        dimerSecondarySummaryPath,
        dimerSecondarySummaryUrl,
        dimerReadsPath,
        dimerReadsUrl,
        dimerReadLedgerPath,
        dimerReadLedgerUrl,
        dimerBreakpointReadsPath,
        dimerBreakpointReadsUrl,
        dimerRotatedRemapSummaryPath,
        dimerRotatedRemapSummaryUrl,
        dimerRotatedRemapBreakpointsPath,
        dimerRotatedRemapBreakpointsUrl,
        dimerBamPath,
        dimerBamUrl,
        dimerBaiPath,
        dimerBaiUrl,
        dimerReferencePath,
        dimerReferenceUrl,
        dimerReferenceIndexPath,
        dimerReferenceIndexUrl,
        missingReason,
    };
}

