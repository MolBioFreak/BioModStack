import type { Job } from '../../../lib/api';
import { ngsArtifactUrl, type NgsPackageArtifact } from '../../../lib/ngsArtifacts';
import { resolveAlignmentViewerArtifacts } from '../../../lib/ngsAlignmentViewer';
import {
    ALIGNMENT_STAGE_ALIASES,
    ALLOWED_ROOT_PREFIXES,
    DIMER_STAGE_ALIASES,
    MODKIT_STAGE_ALIASES,
    REFERENCE_STAGE_ALIASES,
    STAGE_LABELS,
    type IgvArtifacts,
    type MethylationArtifacts,
    type StageOutputsMap,
} from './types';

export function isAllowedRelativePath(path: string): boolean {
    return ALLOWED_ROOT_PREFIXES.some((prefix) => path.startsWith(prefix));
}

export function normalizeAllowedRelativePath(path: string | null | undefined): string | null {
    if (!path) return null;
    const normalized = path.replace(/\\/g, '/').replace(/^(?:\.\/)+/, '').replace(/\/+$/, '');
    if (!normalized) return null;

    if (isAllowedRelativePath(`${normalized}/`)) {
        return normalized;
    }

    const lowered = normalized.toLowerCase();
    for (const rootPrefix of ALLOWED_ROOT_PREFIXES) {
        const root = rootPrefix.replace(/\/+$/, '');
        const rootLower = root.toLowerCase();
        const token = `/${rootLower}/`;
        const idx = lowered.lastIndexOf(token);
        if (idx >= 0) {
            const rel = normalized.slice(idx + 1);
            if (isAllowedRelativePath(`${rel}/`)) {
                return rel;
            }
        }
        if (lowered.endsWith(`/${rootLower}`) && isAllowedRelativePath(`${root}/`)) {
            return root;
        }
    }

    return null;
}

export function resolveRunPrefix(outputDir: string | null | undefined, paths: string[]): string | null {
    const normalized = normalizeAllowedRelativePath(outputDir);
    if (normalized) return normalized;
    if (!outputDir) return null;

    const leaf = outputDir
        .replace(/\\/g, '/')
        .replace(/\/+$/, '')
        .split('/')
        .filter(Boolean)
        .pop();
    if (!leaf) return null;

    for (const path of dedupePaths(paths)) {
        const segments = path.replace(/\\/g, '/').split('/').filter(Boolean);
        const idx = segments.lastIndexOf(leaf);
        if (idx <= 0) continue;
        const prefix = segments.slice(0, idx + 1).join('/');
        if (isAllowedRelativePath(`${prefix}/`)) {
            return prefix;
        }
    }
    return null;
}

export function dedupePaths(paths: string[]): string[] {
    return [...new Set(paths.filter((value): value is string => typeof value === 'string' && value.length > 0))];
}

export function filterPathsByRunPrefix(paths: string[], runPrefix: string | null): string[] {
    const deduped = dedupePaths(paths);
    if (!runPrefix) return deduped;
    const prefix = runPrefix.replace(/\/+$/, '');
    return deduped.filter((path) => path === prefix || path.startsWith(`${prefix}/`));
}

export function findFirstMatchingPath(paths: string[], patterns: RegExp[]): string | null {
    // Patterns are ordered from the preferred native output to legacy fallbacks.
    for (const pattern of patterns) {
        const match = paths.find(path => pattern.test(path.toLowerCase()));
        if (match) return match;
    }
    return null;
}

export function normalizeStageKey(stage: string): string {
    return stage.toLowerCase().replace(/[^a-z0-9]/g, '');
}

export function hasMeaningfulValue(value: unknown): boolean {
    if (value == null) return false;
    if (typeof value === 'string') {
        const normalized = value.trim().toLowerCase();
        return normalized !== '' && !['null', 'none', 'undefined', 'n/a', 'na'].includes(normalized);
    }
    return Boolean(value);
}

export function resolveFastqQcEnabled(params: Record<string, unknown>, hasFastq: boolean): boolean {
    if (!hasFastq) return false;
    if (typeof params.run_fastq_qc === 'boolean') return params.run_fastq_qc;
    // Legacy persisted jobs only. New launches use run_fastq_qc.
    if (typeof params.run_multimer_qc === 'boolean') return params.run_multimer_qc;
    return false;
}

export function collectPathsForStageAliases(stageOutputs: StageOutputsMap, aliases: string[]): string[] {
    const aliasSet = new Set(aliases.map(normalizeStageKey));
    return Object.entries(stageOutputs || {})
        .flatMap(([stage, outputs]) => {
            if (!aliasSet.has(normalizeStageKey(stage))) return [];
            if (!Array.isArray(outputs)) return [];
            return outputs.filter((value): value is string => typeof value === 'string' && value.length > 0);
        });
}

export function collectStageOutputPaths(stageOutputs: StageOutputsMap): string[] {
    const values = Object.values(stageOutputs || {});
    return values.flat().filter((value): value is string => typeof value === 'string' && value.length > 0);
}

export function resolveBamIndexArtifactPath(bamPath: string | null, paths: string[]): string | null {
    if (bamPath) {
        const exactCandidates = [`${bamPath}.bai`, `${bamPath}.csi`];
        const exact = exactCandidates.find((candidate) => paths.includes(candidate));
        if (exact) return exact;

        const bamBase = bamPath.split('/').pop();
        if (bamBase) {
            const paired = paths.find((path) => path.endsWith(`${bamBase}.bai`) || path.endsWith(`${bamBase}.csi`));
            if (paired) return paired;
        }
    }
    return findFirstMatchingPath(paths, [/\.bam\.(bai|csi)$/i, /\.(bai|csi)$/i]);
}

export function resolveFastaIndexArtifactPath(fastaPath: string | null, paths: string[]): string | null {
    if (!fastaPath) return null;
    const exact = `${fastaPath}.fai`;
    if (paths.includes(exact)) return exact;

    const fastaBase = fastaPath.split('/').pop();
    if (fastaBase) {
        const paired = paths.find((path) => path.endsWith(`${fastaBase}.fai`));
        if (paired) return paired;
    }

    return findFirstMatchingPath(paths, [/\.fai$/i]);
}

export function formatIgvSourceLabel(path: string): string {
    const parts = path.replace(/\\/g, '/').split('/').filter(Boolean);
    if (parts.length <= 2) return parts.join('/');
    return `${parts[parts.length - 2]}/${parts[parts.length - 1]}`;
}

export function resolveIgvArtifacts(job: Job | null, stageOutputs: StageOutputsMap, artifacts: NgsPackageArtifact[]): IgvArtifacts {
    const toStreamHref = (path: string, jobId?: string) => ngsArtifactUrl(path, jobId, artifacts);
    const toDownloadHref = toStreamHref;

    if (!job) {
        return {
            bamPath: null,
            bamUrl: null,
            baiPath: null,
            baiUrl: null,
            fastaPath: null,
            fastaUrl: null,
            faiPath: null,
            faiUrl: null,
            coverageDepthPath: null,
            coverageDepthUrl: null,
            positionGradientPath: null,
            positionGradientUrl: null,
            gcContentPath: null,
            gcContentUrl: null,
            gcZscorePath: null,
            gcZscoreUrl: null,
            splitDensityPath: null,
            splitDensityUrl: null,
            softclipDensityPath: null,
            softclipDensityUrl: null,
            junctionHotspotsPath: null,
            junctionHotspotsUrl: null,
            reportPath: null,
            reportUrl: null,
            trackConfigPath: null,
            trackConfigUrl: null,
            missingReason: 'Select a run to inspect IGV artifacts.',
        };
    }

    const paths = collectStageOutputPaths(stageOutputs);
    const alignmentPaths = collectPathsForStageAliases(stageOutputs, ALIGNMENT_STAGE_ALIASES);
    const referencePaths = collectPathsForStageAliases(stageOutputs, REFERENCE_STAGE_ALIASES);
    const dimerPaths = collectPathsForStageAliases(stageOutputs, DIMER_STAGE_ALIASES);
    const params = (job.params || {}) as Record<string, unknown>;
    const runPrefix = resolveRunPrefix(job.output_dir, paths);
    const scopedPaths = filterPathsByRunPrefix(paths, runPrefix);
    const scopedAlignmentPaths = filterPathsByRunPrefix(alignmentPaths, runPrefix);
    const scopedReferencePaths = filterPathsByRunPrefix(referencePaths, runPrefix);
    const scopedDimerPaths = filterPathsByRunPrefix(dimerPaths, runPrefix);
    const dimerBase = runPrefix
        ? (scopedDimerPaths.length > 0 ? scopedDimerPaths : scopedPaths)
        : (dimerPaths.length > 0 ? dimerPaths : paths);
    const alignmentBase = runPrefix
        ? (scopedAlignmentPaths.length > 0 ? scopedAlignmentPaths : dimerBase)
        : (alignmentPaths.length > 0 ? alignmentPaths : dimerBase);
    const referenceBase = runPrefix
        ? (scopedReferencePaths.length > 0 ? scopedReferencePaths : dimerBase)
        : (referencePaths.length > 0 ? referencePaths : dimerBase);
    const alignmentCandidates = dedupePaths(alignmentBase);
    const referenceCandidates = dedupePaths(referenceBase);
    const analysisCandidates = dedupePaths(runPrefix ? scopedPaths : paths);

    const viewerInputs = dedupePaths([
        ...alignmentCandidates,
        ...referenceCandidates,
        ...analysisCandidates,
    ]).map((path) => ({ path }));
    const primaryViewer = resolveAlignmentViewerArtifacts(viewerInputs, 'primary');
    const bamPath = primaryViewer.bam?.path || null;
    const baiPath = primaryViewer.bai?.path || null;
    const fastaPath = primaryViewer.fasta?.path || null;
    const faiPath = primaryViewer.fai?.path || null;

    const fallbackReference = typeof params.reference_fasta === 'string' ? params.reference_fasta : null;
    const fallbackReferenceIndex = fallbackReference ? `${fallbackReference}.fai` : null;

    const cacheKey = job.id;
    const bamUrl = bamPath ? toStreamHref(bamPath, cacheKey) : null;
    const baiUrl = baiPath ? toStreamHref(baiPath, cacheKey) : null;
    const fastaUrl = fastaPath ? toStreamHref(fastaPath, cacheKey) : (fallbackReference ? toStreamHref(fallbackReference, cacheKey) : null);
    const faiUrl = faiPath ? toStreamHref(faiPath, cacheKey) : (fallbackReferenceIndex ? toStreamHref(fallbackReferenceIndex, cacheKey) : null);
    const coverageDepthPath = findFirstMatchingPath(analysisCandidates, [/\/fastq_qc\/igv_coverage_depth\.bedgraph$/i, /(^|\/)igv_coverage_depth\.bedgraph$/i]);
    const positionGradientPath = findFirstMatchingPath(analysisCandidates, [/\/fastq_qc\/igv_position_gradient\.bedgraph$/i, /(^|\/)igv_position_gradient\.bedgraph$/i]);
    const gcContentPath = findFirstMatchingPath(analysisCandidates, [/\/fastq_qc\/igv_gc_content\.bedgraph$/i, /(^|\/)igv_gc_content\.bedgraph$/i]);
    const gcZscorePath = findFirstMatchingPath(analysisCandidates, [/\/fastq_qc\/igv_gc_zscore\.bedgraph$/i, /(^|\/)igv_gc_zscore\.bedgraph$/i]);
    const splitDensityPath = findFirstMatchingPath(analysisCandidates, [/\/fastq_qc\/igv_split_read_density\.bedgraph$/i, /(^|\/)igv_split_read_density\.bedgraph$/i]);
    const softclipDensityPath = findFirstMatchingPath(analysisCandidates, [/\/fastq_qc\/igv_softclip_density\.bedgraph$/i, /(^|\/)igv_softclip_density\.bedgraph$/i]);
    const junctionHotspotsPath = findFirstMatchingPath(analysisCandidates, [/\/fastq_qc\/igv_junction_hotspots\.bed$/i, /(^|\/)igv_junction_hotspots\.bed$/i]);
    const reportPath = findFirstMatchingPath(analysisCandidates, [/\/fastq_qc\/igv_report\.html$/i, /(^|\/)igv_report\.html$/i]);
    const trackConfigPath = findFirstMatchingPath(analysisCandidates, [/\/fastq_qc\/igv_track_config\.json$/i, /(^|\/)igv_track_config\.json$/i]);
    const coverageDepthUrl = coverageDepthPath ? toStreamHref(coverageDepthPath, cacheKey) : null;
    const positionGradientUrl = positionGradientPath ? toStreamHref(positionGradientPath, cacheKey) : null;
    const gcContentUrl = gcContentPath ? toStreamHref(gcContentPath, cacheKey) : null;
    const gcZscoreUrl = gcZscorePath ? toStreamHref(gcZscorePath, cacheKey) : null;
    const splitDensityUrl = splitDensityPath ? toStreamHref(splitDensityPath, cacheKey) : null;
    const softclipDensityUrl = softclipDensityPath ? toStreamHref(softclipDensityPath, cacheKey) : null;
    const junctionHotspotsUrl = junctionHotspotsPath ? toStreamHref(junctionHotspotsPath, cacheKey) : null;
    const reportUrl = reportPath ? toDownloadHref(reportPath, cacheKey) : null;
    const trackConfigUrl = trackConfigPath ? toDownloadHref(trackConfigPath, cacheKey) : null;

    let missingReason: string | null = null;
    if (!bamUrl) {
        missingReason = 'Aligned BAM artifact not found yet.';
    } else if (!baiUrl) {
        missingReason = 'BAM index (.bai/.csi) not found yet.';
    } else if (!fastaUrl) {
        missingReason = 'Reference FASTA not found. Run with reference_fasta to enable IGV.';
    } else if (!faiUrl) {
        missingReason = 'Reference FASTA index (.fai) not found.';
    }

    return {
        bamPath,
        bamUrl,
        baiPath,
        baiUrl,
        fastaPath: fastaPath || fallbackReference,
        fastaUrl,
        faiPath: faiPath || fallbackReferenceIndex,
        faiUrl,
        coverageDepthPath,
        coverageDepthUrl,
        positionGradientPath,
        positionGradientUrl,
        gcContentPath,
        gcContentUrl,
        gcZscorePath,
        gcZscoreUrl,
        splitDensityPath,
        splitDensityUrl,
        softclipDensityPath,
        softclipDensityUrl,
        junctionHotspotsPath,
        junctionHotspotsUrl,
        reportPath,
        reportUrl,
        trackConfigPath,
        trackConfigUrl,
        missingReason,
    };
}

export function resolveMethylationArtifacts(job: Job | null, stageOutputs: StageOutputsMap, artifacts: NgsPackageArtifact[]): MethylationArtifacts {
    const toStreamHref = (path: string, jobId?: string) => ngsArtifactUrl(path, jobId, artifacts);

    if (!job) {
        return {
            summaryPath: null,
            summaryUrl: null,
            bedPath: null,
            bedUrl: null,
            missingReason: 'Select a run to inspect methylation outputs.',
        };
    }

    const params = (job.params || {}) as Record<string, unknown>;
    const runModkit = params.run_modkit !== false;
    const paths = collectStageOutputPaths(stageOutputs);
    const modkitPaths = collectPathsForStageAliases(stageOutputs, MODKIT_STAGE_ALIASES);
    const runPrefix = resolveRunPrefix(job.output_dir, paths);
    const scopedPaths = filterPathsByRunPrefix(paths, runPrefix);
    const scopedModkitPaths = filterPathsByRunPrefix(modkitPaths, runPrefix);
    const candidateBase = runPrefix
        ? (scopedModkitPaths.length > 0 ? scopedModkitPaths : scopedPaths)
        : (modkitPaths.length > 0 ? modkitPaths : paths);
    const candidates = dedupePaths([...candidateBase, ...artifacts.filter(a => a.state === 'present' && a.filename).map(a => `/${a.source}/${a.filename}`)]);

    const summaryPath = findFirstMatchingPath(candidates, [/\/methylation\/modkit_summary\.tsv$/i, /(^|\/)modkit_summary\.tsv$/i]);
    const bedPath = findFirstMatchingPath(candidates, [/\/methylation\/methylation\.bed$/i, /\/methylation\/.*\.bed$/i]);
    const cacheKey = job.id;
    const summaryUrl = summaryPath ? toStreamHref(summaryPath, cacheKey) : null;
    const bedUrl = bedPath ? toStreamHref(bedPath, cacheKey) : null;

    let missingReason: string | null = null;
    if (!runModkit) {
        missingReason = 'modkit was disabled for this run (run_modkit=false).';
    } else if (!summaryUrl && !bedUrl) {
        missingReason = 'No modkit methylation outputs found yet.';
    }

    return {
        summaryPath,
        summaryUrl,
        bedPath,
        bedUrl,
        missingReason,
    };
}


export function stageDisplayName(stage: string | null | undefined): string {
    if (!stage) return '—';
    const key = stage.toLowerCase();
    return STAGE_LABELS[key] || stage;
}

export function ontWorkflowDisplayName(workflowId: unknown, fallbackMode: string): string {
    const labels: Record<string, string> = {
        ont_basecall_dna: 'ONT DNA Basecalling',
        ont_basecall_rna: 'ONT RNA Basecalling',
        ont_plasmid_qc: 'ONT Plasmid QC',
        ont_construct_screening: 'ONT Construct Screening',
        ont_methylation_analysis: 'ONT Methylation Analysis',
        ont_fastq_qc: 'ONT FASTQ QC',
        wf_clone_validation: 'wf-clone-validation',
        wf_bacterial_genomes: 'EPI2ME Bacterial Genomes',
        wf_amplicon: 'EPI2ME Amplicon',
        wf_aav_qc: 'EPI2ME AAV QC',
        wf_metagenomics: 'EPI2ME Metagenomics',
        wf_16s: 'EPI2ME 16S',
        wf_transcriptomes: 'EPI2ME Transcriptomes',
        wf_single_cell: 'EPI2ME Single Cell',
        wf_human_variation: 'EPI2ME Human Variation',
        wf_somatic_variation: 'EPI2ME Somatic Variation',
    };
    return typeof workflowId === 'string' && labels[workflowId] ? labels[workflowId] : fallbackMode.replace(/_/g, ' ');
}

export function formatParamValue(value: unknown): string {
    if (value === undefined || value === null || value === '') return '—';
    if (typeof value === 'boolean') return value ? 'true' : 'false';
    if (Array.isArray(value)) return value.join(', ');
    if (typeof value === 'object') return JSON.stringify(value);
    return String(value);
}
