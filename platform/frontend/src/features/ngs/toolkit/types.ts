import type { PendingSessionNavigation } from '../../../lib/ngsAlignmentViewer';
import type { NgsToolkitView } from '../../../lib/ngsResultRouting';

export type ToolkitView = NgsToolkitView;
export type LogTab = 'parsed' | 'command' | 'stderr' | 'nextflow';
export type StageOutputsMap = Record<string, string[]>;

export interface OwnedIgvNavigation {
    requestId: number;
    navigation: PendingSessionNavigation;
}

export const NANOPORE_DOC_LINKS = [
    { label: 'Dorado docs', href: 'https://software-docs.nanoporetech.com/dorado/latest/' },
    { label: 'Dorado GitHub', href: 'https://github.com/nanoporetech/dorado' },
    { label: 'modkit GitHub', href: 'https://github.com/nanoporetech/modkit' },
    { label: 'wf-clone GitHub', href: 'https://github.com/epi2me-labs/wf-clone-validation' },
    { label: 'medaka GitHub', href: 'https://github.com/nanoporetech/medaka' },
    { label: 'minimap2 GitHub', href: 'https://github.com/lh3/minimap2' },
    { label: 'samtools GitHub', href: 'https://github.com/samtools/samtools' },
    { label: 'pLannotate GitHub', href: 'https://github.com/mmcguffi/pLannotate' },
    { label: 'slow5tools GitHub', href: 'https://github.com/hasindu2008/slow5tools' },
    { label: 'blue-crab GitHub', href: 'https://github.com/Psy-Fer/blue-crab' },
    { label: 'Squigualiser GitHub', href: 'https://github.com/hiruna72/squigualiser' },
    { label: 'Squigulator GitHub', href: 'https://github.com/hasindu2008/squigulator' },
    { label: 'IGV.js docs', href: 'https://igv.org/doc/igvjs/' },
    { label: 'Nextflow docs', href: 'https://www.nextflow.io/docs/latest/index.html' },
] as const;

export const NANOPORE_LICENSE_LINKS = [
    { label: 'Dorado ONT-PL-2.0', href: 'https://github.com/nanoporetech/dorado/blob/master/LICENCE.txt' },
    { label: 'modkit ONT-PL-1.0', href: 'https://github.com/nanoporetech/modkit/blob/master/LICENCE.txt' },
    { label: 'wf-clone ONT-PL-1.0', href: 'https://github.com/epi2me-labs/wf-clone-validation/blob/master/LICENSE' },
    { label: 'medaka ONT-PL-2.0', href: 'https://github.com/nanoporetech/medaka/blob/master/LICENSE' },
    { label: 'minimap2 MIT', href: 'https://github.com/lh3/minimap2/blob/master/LICENSE.txt' },
    { label: 'samtools MIT', href: 'https://github.com/samtools/samtools/blob/develop/LICENSE' },
    { label: 'pLannotate GPL-3.0', href: 'https://github.com/mmcguffi/pLannotate/blob/master/LICENSE' },
    { label: 'slow5tools MIT', href: 'https://github.com/hasindu2008/slow5tools/blob/master/LICENSE' },
    { label: 'blue-crab MIT', href: 'https://github.com/Psy-Fer/blue-crab/blob/master/LICENSE' },
    { label: 'Squigualiser MIT', href: 'https://github.com/hiruna72/squigualiser/blob/master/LICENSE' },
    { label: 'Squigulator MIT', href: 'https://github.com/hasindu2008/squigulator/blob/master/LICENSE' },
    { label: 'IGV.js MIT', href: 'https://github.com/igvteam/igv.js/blob/master/LICENSE' },
    { label: 'Nextflow Apache-2.0', href: 'https://github.com/nextflow-io/nextflow/blob/master/COPYING' },
] as const;

export interface IgvArtifacts {
    bamPath: string | null;
    bamUrl: string | null;
    baiPath: string | null;
    baiUrl: string | null;
    fastaPath: string | null;
    fastaUrl: string | null;
    faiPath: string | null;
    faiUrl: string | null;
    coverageDepthPath: string | null;
    coverageDepthUrl: string | null;
    positionGradientPath: string | null;
    positionGradientUrl: string | null;
    gcContentPath: string | null;
    gcContentUrl: string | null;
    gcZscorePath: string | null;
    gcZscoreUrl: string | null;
    splitDensityPath: string | null;
    splitDensityUrl: string | null;
    softclipDensityPath: string | null;
    softclipDensityUrl: string | null;
    junctionHotspotsPath: string | null;
    junctionHotspotsUrl: string | null;
    reportPath: string | null;
    reportUrl: string | null;
    trackConfigPath: string | null;
    trackConfigUrl: string | null;
    missingReason: string | null;
}

export interface MethylationArtifacts {
    summaryPath: string | null;
    summaryUrl: string | null;
    bedPath: string | null;
    bedUrl: string | null;
    missingReason: string | null;
}

export interface IgvAlignmentSource {
    label: string;
    bamPath: string;
    bamUrl: string | null;
    baiPath: string | null;
    baiUrl: string | null;
}

export interface IgvReferenceSource {
    label: string;
    fastaPath: string;
    fastaUrl: string | null;
    faiPath: string | null;
    faiUrl: string | null;
}

export interface MultimerArtifacts {
    summaryPath: string | null;
    summaryUrl: string | null;
    lengthsPath: string | null;
    lengthsUrl: string | null;
    candidatesPath: string | null;
    candidatesUrl: string | null;
    logPath: string | null;
    logUrl: string | null;
    dimerFastqPath: string | null;
    dimerFastqUrl: string | null;
    dimerFastaPath: string | null;
    dimerFastaUrl: string | null;
    dimerLengthsPath: string | null;
    dimerLengthsUrl: string | null;
    dimerSummaryPath: string | null;
    dimerSummaryUrl: string | null;
    dimerConsensusPath: string | null;
    dimerConsensusUrl: string | null;
    dominantDimerConsensusPath: string | null;
    dominantDimerConsensusUrl: string | null;
    dominantDimerConsensusMetadataPath: string | null;
    dominantDimerConsensusMetadataUrl: string | null;
    dimerJunctionPath: string | null;
    dimerJunctionUrl: string | null;
    dimerJunctionEventsPath: string | null;
    dimerJunctionEventsUrl: string | null;
    dimerJunctionClustersPath: string | null;
    dimerJunctionClustersUrl: string | null;
    dimerJunctionHotspotsPath: string | null;
    dimerJunctionHotspotsUrl: string | null;
    dimerJunctionRotatedPath: string | null;
    dimerJunctionRotatedUrl: string | null;
    dimerJunctionRotationSummaryPath: string | null;
    dimerJunctionRotationSummaryUrl: string | null;
    dimerBreakpointScreenPath: string | null;
    dimerBreakpointScreenUrl: string | null;
    dimerBreakpointSequencesPath: string | null;
    dimerBreakpointSequencesUrl: string | null;
    dimerSecondaryAnomaliesPath: string | null;
    dimerSecondaryAnomaliesUrl: string | null;
    dimerSecondarySummaryPath: string | null;
    dimerSecondarySummaryUrl: string | null;
    dimerReadsPath: string | null;
    dimerReadsUrl: string | null;
    dimerReadLedgerPath: string | null;
    dimerReadLedgerUrl: string | null;
    dimerBreakpointReadsPath: string | null;
    dimerBreakpointReadsUrl: string | null;
    dimerRotatedRemapSummaryPath: string | null;
    dimerRotatedRemapSummaryUrl: string | null;
    dimerRotatedRemapBreakpointsPath: string | null;
    dimerRotatedRemapBreakpointsUrl: string | null;
    dimerBamPath: string | null;
    dimerBamUrl: string | null;
    dimerBaiPath: string | null;
    dimerBaiUrl: string | null;
    dimerReferencePath: string | null;
    dimerReferenceUrl: string | null;
    dimerReferenceIndexPath: string | null;
    dimerReferenceIndexUrl: string | null;
    missingReason: string | null;
}


export interface SummaryTable {
    header: string[];
    rows: string[][];
}

export interface MultimerCandidateRow {
    readIndex: number | null;
    readLength: number | null;
    classification: string;
}

export interface DimerJunctionProfileRow {
    positionModRef: number;
    readCount: number;
    spanningReads: number;
}

export interface DimerReadJunctionRow {
    readId: string;
    start: number | null;
    end: number | null;
    positionModRef: number | null;
    crossesJunction: boolean | null;
    method: string | null;
    orientation: string | null;
    missingLeftBp: number | null;
    missingRightBp: number | null;
    source: 'legacy' | 'events';
}

export interface DimerJunctionClusterRow {
    clusterId: string | null;
    positionModRef: number;
    supportReads: number;
    crossingReads: number;
    supportPercent: number | null;
    method: string | null;
    orientation: string | null;
    eventCount: number | null;
    inBoundaryWindow: boolean | null;
    source: 'clusters' | 'hotspots' | 'events' | 'profile';
}

export interface DimerBreakpointScreenRow {
    positionModRef: number;
    totalSupportReads: number;
    seamSupportReads: number;
    splitSupportReads: number;
    supportPctAll: number | null;
    splitPctOfPosition: number | null;
    splitPctOfAllSplit: number | null;
    inBoundaryWindow: boolean | null;
    boundaryStartReads: number | null;
    boundaryStartFraction: number | null;
    seamFraction: number | null;
    splitToSeamRatio: number | null;
    artifactFlag: boolean | null;
    confidence: string | null;
    junctionWindowLabel: string | null;
    junctionWindowSeq: string | null;
}

export interface MultimerReportData {
    summary: SummaryTable | null;
    metrics: Record<string, number>;
    readLengths: number[];
    candidates: MultimerCandidateRow[];
    dimerSummary: SummaryTable | null;
    dimerJunctionRows: DimerJunctionProfileRow[];
    dimerJunctionClusters: DimerJunctionClusterRow[];
    dimerBreakpointScreenRows: DimerBreakpointScreenRow[];
    dimerReadJunctions: DimerReadJunctionRow[];
    dimerConsensusPreview: string | null;
    dominantDimerConsensusPreview: string | null;
    dominantDimerConsensusMetadata: SummaryTable | null;
    referenceName: string | null;
    referenceLength: number | null;
    referenceSequence: string | null;
}

export interface MethylationLocus {
    chrom: string;
    start: number;
    end: number;
    code: string;
    strand: string;
    percentModified: number | null;
    coverage: number | null;
}

export interface MethylationPoint {
    chrom: string;
    position: number;
    code: string;
    percentModified: number | null;
    coverage: number | null;
}

export interface MethylationSeries {
    code: string;
    label: string;
    points: MethylationPoint[];
}

export interface MotifSiteCall {
    chrom: string;
    position: number;
    motif: 'Dam' | 'Dcm';
    context: string;
    strand: '+' | '-';
    pairKey: string;
    percentModified: number | null;
    coverage: number | null;
}

export interface MethylationReportData {
    summary: SummaryTable | null;
    topLoci: MethylationLocus[];
    series: MethylationSeries[];
    damSites: MotifSiteCall[];
    dcmSites: MotifSiteCall[];
    referenceName: string | null;
    referenceLength: number | null;
    referenceSequence: string | null;
}

export interface SelectedMotifPoint extends MotifSiteCall {
    sequenceContext: string | null;
    contextStart: number | null;
    contextEnd: number | null;
}

export interface SequenceRow {
    start: number;
    end: number;
    bases: string;
}

export interface SequenceBaseHighlight {
    motif: 'Dam' | 'Dcm';
    strand: '+' | '-';
    percentModified: number;
    color: string;
}

export interface HighlightedSequenceSegment {
    text: string;
    position: number | null;
    highlight: SequenceBaseHighlight | null;
    isSelected: boolean;
}

export const STAGE_LABELS: Record<string, string> = {
    dorado_basecall: 'Dorado Basecall',
    doradobasecall: 'Dorado Basecall',
    dorado_align: 'Dorado Align',
    doradoalign: 'Dorado Align',
    bam_prepare: 'BAM Prepare',
    preparebamforanalysis: 'BAM Prepare',
    modkit: 'modkit',
    modkitpileup: 'modkit Pileup',
    modkitsummary: 'modkit Summary',
    fastq_qc: 'FASTQ Plasmid QC',
    fastqplasmidqc: 'FASTQ Plasmid QC',
    multimer_qc: 'Multimer QC',
    dimer_analysis: 'Dimer Analysis',
    dimeranalysis: 'Dimer Analysis',
    fastqdimeranalysis: 'Dimer Analysis',
    fastq_align: 'FASTQ Align',
    fastqalign: 'FASTQ Align',
    fastqmultimerqc: 'Multimer QC',
    runclonevalidation: 'wf-clone-validation',
    'wf-clone-validation': 'wf-clone-validation',
    wf_clone_validation: 'wf-clone-validation',
    runbacterialgenomes: 'EPI2ME Bacterial Genomes',
    'wf-bacterial-genomes': 'EPI2ME Bacterial Genomes',
    wf_bacterial_genomes: 'EPI2ME Bacterial Genomes',
    runamplicon: 'EPI2ME Amplicon',
    'wf-amplicon': 'EPI2ME Amplicon',
    wf_amplicon: 'EPI2ME Amplicon',
    runaavqc: 'EPI2ME AAV QC',
    'wf-aav-qc': 'EPI2ME AAV QC',
    wf_aav_qc: 'EPI2ME AAV QC',
    runmetagenomics: 'EPI2ME Metagenomics',
    'wf-metagenomics': 'EPI2ME Metagenomics',
    wf_metagenomics: 'EPI2ME Metagenomics',
    run16s: 'EPI2ME 16S',
    'wf-16s': 'EPI2ME 16S',
    wf_16s: 'EPI2ME 16S',
    runtranscriptomes: 'EPI2ME Transcriptomes',
    'wf-transcriptomes': 'EPI2ME Transcriptomes',
    wf_transcriptomes: 'EPI2ME Transcriptomes',
    runsinglecell: 'EPI2ME Single Cell',
    'wf-single-cell': 'EPI2ME Single Cell',
    wf_single_cell: 'EPI2ME Single Cell',
    runhumanvariation: 'EPI2ME Human Variation',
    'wf-human-variation': 'EPI2ME Human Variation',
    wf_human_variation: 'EPI2ME Human Variation',
    runsomaticvariation: 'EPI2ME Somatic Variation',
    'wf-somatic-variation': 'EPI2ME Somatic Variation',
    wf_somatic_variation: 'EPI2ME Somatic Variation',
};

export const STATUS_OPTIONS = ['all', 'queued', 'running', 'completed', 'failed', 'cancelled'];
export const ALLOWED_ROOT_PREFIXES = ['bms_results/', 'inputs/', 'benchmarkdata/', 'lib/', 'rcsb/', 'downloads/', 'data/'];
export const IGV_REQUIRED_VERSION = '3.7.3';
export const IGV_INIT_TIMEOUT_MS = 20000;
export const IGV_INITIAL_LOCUS_WINDOW_BP = 800;
export const IGV_INITIAL_FULL_LOCUS_MAX_BP = 100000;
export const IGV_READS_TRACK_MIN_HEIGHT_PX = 260;
export const IGV_READS_TRACK_MIN_WITHOUT_AUX_PX = 520;
export const IGV_READS_TRACK_BOTTOM_GUTTER_PX = 8;
export const IGV_AUX_TRACK_RESERVED_GUTTER_PX = 24;
export const IGV_AUX_TRACK_MAX_RESERVED_FRACTION = 0.42;
export const METHYLATION_BED_MAX_BYTES = 8 * 1024 * 1024;
export const METHYLATION_SUMMARY_MAX_BYTES = 2 * 1024 * 1024;
export const REFERENCE_FASTA_MAX_BYTES = 2 * 1024 * 1024;
export const MULTIMER_SUMMARY_MAX_BYTES = 512 * 1024;
export const MULTIMER_LENGTHS_MAX_BYTES = 8 * 1024 * 1024;
export const MULTIMER_CANDIDATES_MAX_BYTES = 2 * 1024 * 1024;
export const DIMER_CONSENSUS_MAX_BYTES = 512 * 1024;
export const DIMER_CONSENSUS_PREVIEW_CHARS = 12000;
export const MAX_PLOT_POINTS_PER_CODE = 5000;
export const REFERENCE_SEQUENCE_LINE_WIDTH = 120;
export const DEFAULT_MOTIF_MIN_COVERAGE = 20;
export const ALIGNMENT_STAGE_ALIASES = ['dorado_align', 'doradoalign', 'bam_prepare', 'bamprepare', 'preparebamforanalysis', 'fastq_align', 'fastqalign'];
export const REFERENCE_STAGE_ALIASES = [...ALIGNMENT_STAGE_ALIASES, 'reference_prepare', 'referenceprepareforigv'];
export const MODKIT_STAGE_ALIASES = ['modkit', 'modkitpileup', 'modkitsummary'];
export const MULTIMER_STAGE_ALIASES = ['fastq_qc', 'fastqqc', 'fastqplasmidqc', 'multimer_qc', 'multimerqc', 'fastqmultimerqc'];
export const DIMER_STAGE_ALIASES = ['dimer_analysis', 'dimeranalysis', 'fastqdimeranalysis'];
export const METHYLATION_STRAND_FILTERS = ['both', '+', '-'] as const;
export const MOTIF_CONCORDANCE_DELTA_PERCENT = 5;
export const RELEVANT_METHYLATION_CODES = new Set(['a', 'm']);
export const IGV_ALIGNMENT_DISPLAY_OPTIONS = [
    { value: 'EXPANDED', label: 'Expanded' },
    { value: 'SQUISHED', label: 'Squished' },
    { value: 'FULL', label: 'Full' },
];
export const IGV_ALIGNMENT_COLOR_OPTIONS = [
    { value: 'none', label: 'Color: None' },
    { value: 'strand', label: 'Color: Strand' },
    { value: 'firstOfPairStrand', label: 'Color: First Pair Strand' },
    { value: 'pairOrientation', label: 'Color: Pair Orientation' },
    { value: 'tlen', label: 'Color: Template Length' },
    { value: 'unexpectedPair', label: 'Color: Unexpected Pair' },
    { value: 'basemod', label: 'Color: Base Mods' },
    { value: 'basemod2', label: 'Color: Base Mods (Alt)' },
];
export const IGV_ALIGNMENT_GROUP_OPTIONS = [
    { value: 'none', label: 'Group: None' },
    { value: 'strand', label: 'Group: Strand' },
    { value: 'firstOfPairStrand', label: 'Group: First Pair Strand' },
    { value: 'pairOrientation', label: 'Group: Pair Orientation' },
    { value: 'mateChr', label: 'Group: Mate Chromosome' },
    { value: 'chimeric', label: 'Group: Chimeric' },
    { value: 'supplementary', label: 'Group: Supplementary' },
    { value: 'readOrder', label: 'Group: Read Order' },
];
