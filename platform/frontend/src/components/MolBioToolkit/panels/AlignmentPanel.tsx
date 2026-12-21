import { useInputOwnership } from './useInputOwnership';
import { useEffect, useMemo, useState } from 'react';
import {
    alignMolBioSequences,
    api,
    fetchJobs,
    type SequenceAlignmentResult,
} from '../../../lib/api';
import {
    consumeMolBioAlignmentHandoff,
    isNgsJob,
} from '../../../lib/ngsResultRouting';
import type {
    AlignmentComparisonTarget,
    AlignmentStudioDraft,
    Feature,
    HighlightedRegion,
    SavedAlignmentDetail,
    SelectionInfo,
    SequenceData,
} from '../types';
import {
    getAlignmentDisplayName,
    circularAlignmentDisplayEnd,
    formatAlignmentSpan as formatHalfOpenSpan,
    resolveSubmittedQueryName,
} from '../utils/alignmentLabels';
import { parseSequenceInput } from '../utils/nucleotides';
import { createSelectionSnapshot } from '../utils/selectionActions';

export interface AlignmentPanelProps {
    sequenceData: SequenceData;
    selection: SelectionInfo | null;
    onHighlight: (regions: HighlightedRegion[]) => void;
    onAddFeatures: (features: Feature[]) => void;
    comparisonTargets?: AlignmentComparisonTarget[];
    selectedSequenceId?: string | null;
    selectedExactRevisionId?: string | null;
    isDirty?: boolean;
    readOnly?: boolean;
    sequencingEnabled?: boolean;
    ngsHandoffHref?: string;
    savedAlignmentRecord?: SavedAlignmentDetail | null;
    onClearSavedAlignmentRecord?: () => void;
    initialDraft?: AlignmentStudioDraft | null;
    onDraftChange?: (draft: AlignmentStudioDraft) => void;
}

type AlignmentMode = 'placement' | 'local' | 'global';
type StrandMode = 'auto' | 'forward' | 'reverse';

type DisplayRegion = {
    start: number;
    end: number;
    color: string;
    label: string;
};

function buildHighlightRegions(
    start: number,
    end: number,
    wrapsOrigin: boolean,
    sequenceLength: number,
    color: string,
    label: string,
): DisplayRegion[] {
    if (start === end && !wrapsOrigin) {
        // A between-base insertion has no reference residue to highlight.
        return [];
    }
    if (!wrapsOrigin || end >= start) {
        return [{
            start,
            end: Math.max(end, start + 1),
            color,
            label,
        }];
    }

    return [
        {
            start,
            end: sequenceLength,
            color,
            label,
        },
        {
            start: 0,
            end: Math.max(end, 1),
            color,
            label,
        },
    ];
}

function alignmentBlocks(
    result: SequenceAlignmentResult,
    blockSize = 70,
    referenceLength?: number,
) {
    const blocks: Array<{
        referenceStart: number;
        referenceEnd: number;
        queryStart: number;
        queryEnd: number;
        reference: string;
        midline: string;
        query: string;
    }> = [];

    let referencePosition = result.reference_start;
    let queryPosition = result.query_start;
    const wraps = Boolean(result.reference_wraps_origin);
    const circularLength = wraps && referenceLength ? referenceLength : undefined;

    for (let offset = 0; offset < result.reference_aligned.length; offset += blockSize) {
        const reference = result.reference_aligned.slice(offset, offset + blockSize);
        const midline = result.midline.slice(offset, offset + blockSize);
        const query = result.query_aligned.slice(offset, offset + blockSize);

        const referenceAdvance = reference.replace(/-/g, '').length;
        const queryAdvance = query.replace(/-/g, '').length;

        let referenceEnd = referencePosition + referenceAdvance;
        if (circularLength) {
            referencePosition %= circularLength;
            referenceEnd = circularAlignmentDisplayEnd(referencePosition, referenceAdvance, circularLength);
        }
        const queryEnd = queryPosition + queryAdvance;

        blocks.push({
            referenceStart: referencePosition,
            referenceEnd,
            queryStart: queryPosition,
            queryEnd,
            reference,
            midline,
            query,
        });

        referencePosition = circularLength
            ? (referencePosition + referenceAdvance) % circularLength
            : referencePosition + referenceAdvance;
        queryPosition = queryEnd;
    }

    return blocks;
}

export function AlignmentPanel({
    sequenceData,
    selection,
    onHighlight,
    onAddFeatures,
    comparisonTargets = [],
}: AlignmentPanelProps) {
    const [referenceScope, setReferenceScope] = useState<'full' | 'selection'>('full');
    const [mode, setMode] = useState<AlignmentMode>('placement');
    const [strand, setStrand] = useState<StrandMode>('auto');
    const [circularReference, setCircularReference] = useState(sequenceData.circular);
    const [ngsHandoff] = useState(() => consumeMolBioAlignmentHandoff());
    const [comparisonTargetId, setComparisonTargetId] = useState('');
    const [queryName, setQueryName] = useState(() => ngsHandoff?.queryName ?? '');
    const [queryRaw, setQueryRaw] = useState(() => ngsHandoff?.querySequence ?? '');
    const [ngsLoadNotice, setNgsLoadNotice] = useState<string | null>(() => (
        ngsHandoff
            ? `Loaded ${ngsHandoff.queryName}${ngsHandoff.sourceJobId ? ` from NGS run ${ngsHandoff.sourceJobId}` : ''}.`
            : null
    ));
    const [ngsJobs, setNgsJobs] = useState<Array<{ id: string; name: string }>>([]);
    const [ngsJobsLoaded, setNgsJobsLoaded] = useState(false);
    const [ngsJobsLoading, setNgsJobsLoading] = useState(false);
    const [selectedNgsJobId, setSelectedNgsJobId] = useState('');
    const [ngsJobLoading, setNgsJobLoading] = useState(false);

    const loadCompletedNgsJobs = async () => {
        if (ngsJobsLoaded || ngsJobsLoading) return;
        setNgsJobsLoading(true);
        try {
            const res = await fetchJobs({ status: 'completed', limit: 50 });
            const items = (res.data?.jobs ?? [])
                .filter((job) => isNgsJob(job))
                .map((job) => ({ id: job.id, name: job.name || job.id }));
            setNgsJobs(items);
            setNgsJobsLoaded(true);
        } catch {
            setNgsJobsLoaded(true);
        } finally {
            setNgsJobsLoading(false);
        }
    };

    const loadConsensusFromNgsJob = async (jobId: string) => {
        setSelectedNgsJobId(jobId);
        if (!jobId) return;
        setNgsJobLoading(true);
        setError(null);
        try {
            const summaryResp = await api.get<{
                summary?: { sample?: string; consensus?: { name?: string; sequence?: string } };
            }>(`/api/jobs/${encodeURIComponent(jobId)}/ngs-plasmid-summary`);
            const consensusSeq = summaryResp.data?.summary?.consensus?.sequence;
            if (typeof consensusSeq === 'string' && consensusSeq.trim()) {
                const label = summaryResp.data?.summary?.sample || summaryResp.data?.summary?.consensus?.name || `NGS consensus (${jobId})`;
                setQueryName(label);
                setQueryRaw(consensusSeq);
                setNgsLoadNotice(`Loaded consensus from NGS run ${label}.`);
                return;
            }
            throw new Error('No consensus sequence published in plasmid summary.');
        } catch {
            try {
                const artifactsResp = await api.get<{
                    artifacts?: Array<{ kind?: string; relative_path?: string; state?: string; url?: string | null }>;
                }>(`/api/jobs/${encodeURIComponent(jobId)}/ngs-artifacts`);
                const consensusArt = (artifactsResp.data?.artifacts ?? []).find(
                    (a) => a.state === 'present' && a.url && (
                        a.kind === 'consensus'
                        || (a.relative_path ?? '').endsWith('.final.fasta')
                        || (a.relative_path ?? '').endsWith('fastq_consensus.fasta')
                    ),
                );
                if (!consensusArt?.url) {
                    setError('Selected NGS run has no published consensus FASTA artifact.');
                    return;
                }
                const fastaResp = await api.get<string>(consensusArt.url, { responseType: 'text' });
                const jobLabel = ngsJobs.find((j) => j.id === jobId)?.name || jobId;
                setQueryName(jobLabel);
                setQueryRaw(typeof fastaResp.data === 'string' ? fastaResp.data : String(fastaResp.data ?? ''));
                setNgsLoadNotice(`Loaded consensus FASTA from NGS run ${jobLabel}.`);
            } catch {
                setError('Could not load consensus sequence from the selected NGS run.');
            }
        } finally {
            setNgsJobLoading(false);
        }
    };
    const [matchScore, setMatchScore] = useState(2);
    const [mismatchScore, setMismatchScore] = useState(-1);
    const [gapOpenScore, setGapOpenScore] = useState(-6);
    const [gapExtendScore, setGapExtendScore] = useState(-1);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [resultState, setResultState] = useState<{ token: object; value: SequenceAlignmentResult } | null>(null);

    const selectionSnapshot = useMemo(() => createSelectionSnapshot(
        selection,
        sequenceData.sequence,
        sequenceData.circular,
    ), [selection, sequenceData.circular, sequenceData.sequence]);
    const wrappingSelection = Boolean(selectionSnapshot?.placement.wrapsOrigin);
    const selectionRange = selectionSnapshot && !wrappingSelection
        ? {
            start: selectionSnapshot.placement.start,
            end: selectionSnapshot.placement.end,
            sequence: selectionSnapshot.sequence,
            coordinateLabel: selectionSnapshot.coordinateLabel,
        }
        : null;

    useEffect(() => {
        if (referenceScope === 'selection' && wrappingSelection) {
            setReferenceScope('full');
            return;
        }
        if (referenceScope === 'selection') {
            setCircularReference(false);
        } else {
            setCircularReference(sequenceData.circular);
        }
    }, [referenceScope, sequenceData.circular, wrappingSelection]);

    useEffect(() => {
        if (!comparisonTargetId) {
            return;
        }
        const target = comparisonTargets.find((item) => item.id === comparisonTargetId);
        if (!target) {
            return;
        }
        setQueryName(target.label);
        setQueryRaw(target.sequence);
    }, [comparisonTargetId, comparisonTargets]);

    const referenceSequence = useMemo(() => {
        if (referenceScope === 'selection' && selectionRange) {
            return selectionRange.sequence;
        }
        return sequenceData.sequence;
    }, [referenceScope, selectionRange, sequenceData.sequence]);

    const referenceName = referenceScope === 'selection' && selectionRange
        ? `${sequenceData.name} ${selectionRange.coordinateLabel}`
        : sequenceData.name;
    const referenceOffset = referenceScope === 'selection' && selectionRange ? selectionRange.start : 0;
    const parsedQuery = useMemo(() => parseSequenceInput(queryRaw), [queryRaw]);
    const submittedQueryName = resolveSubmittedQueryName(queryName, parsedQuery.name);
    const owner = useInputOwnership([sequenceData.sequence, sequenceData.name, sequenceData.circular, referenceSequence, referenceOffset, referenceScope, circularReference, queryRaw, parsedQuery.sequence, submittedQueryName, mode, strand, matchScore, mismatchScore, gapOpenScore, gapExtendScore]);
    const result = resultState?.token === owner.token ? resultState.value : null;
    const alignmentDisplayName = getAlignmentDisplayName(result?.query_name ?? submittedQueryName);
    useEffect(() => { setLoading(false); setError(null); }, [owner.token]);
    const invalidQuery = parsedQuery.invalidCharacters.length > 0;
    const multipleQueryRecords = queryRaw.split(/\r?\n/).filter(line => line.trimStart().startsWith('>')).length > 1;
    const effectiveCircularReference = mode !== 'global' && referenceScope === 'full' && circularReference && sequenceData.circular;
    const blocks = useMemo(
        () => (result ? alignmentBlocks(result, 70, referenceScope === 'full' ? sequenceData.sequence.length : undefined) : []),
        [referenceScope, result, sequenceData.sequence.length],
    );

    const baseHighlights = useMemo<HighlightedRegion[]>(() => {
        if (!result) return [];
        const start = referenceOffset + result.reference_start;
        const end = referenceOffset + result.reference_end;
        return buildHighlightRegions(
            start,
            end,
            Boolean(result.reference_wraps_origin) && referenceScope === 'full',
            sequenceData.sequence.length,
            '#22d3ee',
            `Sequence alignment: ${alignmentDisplayName}`,
        );
    }, [alignmentDisplayName, referenceOffset, referenceScope, result, sequenceData.sequence.length]);

    useEffect(() => {
        if (baseHighlights.length > 0) {
            onHighlight(baseHighlights);
            return () => onHighlight([]);
        }
        onHighlight([]);
        return undefined;
    }, [baseHighlights, onHighlight]);

    const canRun = Boolean(referenceSequence) && Boolean(parsedQuery.sequence) && !invalidQuery && !multipleQueryRecords;

    const runAlignment = async () => {
        if (!referenceSequence || !parsedQuery.sequence) {
            setError('Provide both a reference and a query sequence before running alignment.');
            return;
        }
        if (invalidQuery) {
            setError(`Query contains invalid characters: ${parsedQuery.invalidCharacters.join(', ')}`);
            return;
        }

        setLoading(true);
        setError(null);
        try {
            const response = await alignMolBioSequences({
                reference_name: referenceName,
                reference_sequence: referenceSequence,
                query_name: submittedQueryName,
                query_sequence: parsedQuery.sequence,
                settings: {
                    mode,
                    strand,
                    reference_is_circular: effectiveCircularReference,
                    match_score: matchScore,
                    mismatch_score: mismatchScore,
                    gap_open_score: gapOpenScore,
                    gap_extend_score: gapExtendScore,
                },
            });
            if (owner.isCurrent()) setResultState({ token: owner.token, value: response.data });
        } catch (alignmentError) {
            if (owner.isCurrent()) setError(alignmentError instanceof Error ? alignmentError.message : 'Alignment failed');
        } finally {
            if (owner.isCurrent()) setLoading(false);
        }
    };

    const annotateVariants = () => {
        if (!result || result.variants.length === 0) return;

        const features = result.variants.flatMap((variant, index) => {
            const absoluteStart = referenceOffset + variant.start;
            const absoluteEnd = referenceOffset + variant.end;
            const color = variant.type === 'substitution'
                ? '#f59e0b'
                : variant.type === 'deletion'
                    ? '#ef4444'
                    : '#06b6d4';

            const baseFeature = {
                name: `${alignmentDisplayName}: ${variant.label}`,
                type: 'misc_difference' as const,
                strand: 1 as const,
                color,
                description: variant.type === 'insertion'
                    ? `Insertion anchor ${formatHalfOpenSpan(absoluteStart, absoluteEnd, false, sequenceData.sequence.length, effectiveCircularReference)}; the highlighted base is adjacent to the insertion, not an inserted reference base.`
                    : `Alignment-derived ${variant.type} against ${alignmentDisplayName}`,
                notes: {
                    source: 'alignment',
                    query_name: alignmentDisplayName,
                    variant_type: variant.type,
                    reference: variant.reference,
                    query: variant.query,
                    query_start: variant.query_start,
                    query_end: variant.query_end,
                    query_coordinate_system: result.strand === 'reverse' ? 'reverse_complement' : 'input',
                    reference_start: absoluteStart,
                    reference_end: absoluteEnd,
                    between_bases: variant.type === 'insertion',
                    alignment_mode: result.mode,
                    alignment_strand: result.strand,
                    reference_wraps_origin: Boolean(variant.reference_wraps_origin),
                },
                qualifiers: {
                    source: 'alignment',
                    query_name: alignmentDisplayName,
                    variant_type: variant.type,
                },
                provenance: {
                    workflow: 'alignment',
                    mode: result.mode,
                    strand: result.strand,
                },
            };

            if (variant.reference_wraps_origin && referenceScope === 'full') {
                return [
                    {
                        id: `align_variant_${Date.now().toString(36)}_${index}`,
                        ...baseFeature,
                        start: absoluteStart,
                        end: Math.max(absoluteEnd, 1),
                        segments: [
                            { start: absoluteStart, end: sequenceData.sequence.length },
                            { start: 0, end: Math.max(absoluteEnd, 1) },
                        ],
                    },
                ];
            }

            const boundedStart = Math.max(0, Math.min(absoluteStart, Math.max(sequenceData.sequence.length - 1, 0)));
            const boundedEnd = variant.type === 'insertion'
                ? Math.min(sequenceData.sequence.length, boundedStart + 1)
                : Math.max(boundedStart + 1, Math.min(absoluteEnd, sequenceData.sequence.length));
            return [{
                id: `align_variant_${Date.now().toString(36)}_${index}`,
                ...baseFeature,
                start: boundedStart,
                end: boundedEnd,
            }];
        });

        onAddFeatures(features);
    };

    return (
        <div className="space-y-4 p-3 text-sm">
            <div>
                <h4 className="font-semibold text-slate-200">Alignment</h4>
                <p className="mt-1 text-xs leading-5 text-slate-500">
                    Compare a query sequence with the current construct.
                </p>
            </div>

            <details className="rounded-xl border border-slate-800 bg-slate-950/60 p-3 text-xs leading-5 text-slate-400">
                <summary className="cursor-pointer font-semibold text-slate-300">Alignment help</summary>
                <div className="mt-3 space-y-2">
                    <p>
                        <strong>Mode:</strong> Placement maps a fragment onto the reference. Local finds the best matching region. Global compares both sequences end to end.
                    </p>
                    <p>
                        <strong>Strand:</strong> Auto checks both strands and picks the higher score. Forward uses the query as entered; reverse uses its reverse complement.
                    </p>
                    <p>
                        <strong>Circular sequences:</strong> Placement and local can cross the origin. For a selection that crosses the origin, use the whole construct or move the origin first.
                    </p>
                    <p className="flex flex-wrap gap-x-3 gap-y-1">
                        <a
                            href="https://biopython.org/docs/latest/api/Bio.Align.html#Bio.Align.PairwiseAligner"
                            target="_blank"
                            rel="noreferrer"
                            className="text-cyan-300 underline decoration-cyan-700 underline-offset-2 hover:text-cyan-200"
                        >
                            Biopython reference
                        </a>
                        <a
                            href="https://biopython.org/docs/latest/Tutorial/chapter_pairwise.html"
                            target="_blank"
                            rel="noreferrer"
                            className="text-cyan-300 underline decoration-cyan-700 underline-offset-2 hover:text-cyan-200"
                        >
                            Alignment tutorial
                        </a>
                    </p>
                </div>
            </details>

            <div className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                <div className="grid gap-2 sm:grid-cols-2">
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Reference span</span>
                        <select
                            value={referenceScope}
                            onChange={(event) => setReferenceScope(event.target.value as 'full' | 'selection')}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5"
                        >
                            <option value="full">Whole construct</option>
                            <option value="selection" disabled={!selectionRange}>Current selection</option>
                        </select>
                    </label>
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Mode</span>
                        <select
                            value={mode}
                            onChange={(event) => setMode(event.target.value as AlignmentMode)}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5"
                        >
                            <option value="placement">Place query on reference</option>
                            <option value="local">Best local span</option>
                            <option value="global">Full-length global</option>
                        </select>
                    </label>
                </div>
                {ngsLoadNotice && (
                    <div role="status" className="flex items-center justify-between gap-2 rounded border border-cyan-700/40 bg-cyan-500/10 px-2 py-1.5 text-xs text-cyan-200">
                        <span>{ngsLoadNotice}</span>
                        <button type="button" onClick={() => setNgsLoadNotice(null)} className="text-[11px] underline">Dismiss</button>
                    </div>
                )}
                {wrappingSelection && (
                    <p className="rounded border border-amber-700/40 bg-amber-500/10 px-2 py-1.5 text-xs text-amber-200">
                        This selection crosses the origin. Use the whole construct or move the origin first.
                    </p>
                )}

                <div className="grid gap-2 sm:grid-cols-2">
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Open workspace comparator</span>
                        <select
                            value={comparisonTargetId}
                            onChange={(event) => setComparisonTargetId(event.target.value)}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5"
                        >
                            <option value="">Paste or type manually</option>
                            {comparisonTargets.map((target) => (
                                <option key={target.id} value={target.id}>
                                    {target.label} • {target.sequence.length.toLocaleString()} nt
                                </option>
                            ))}
                        </select>
                    </label>
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Load NGS run consensus</span>
                        <select
                            aria-label="Load NGS run consensus"
                            value={selectedNgsJobId}
                            onFocus={() => void loadCompletedNgsJobs()}
                            onClick={() => void loadCompletedNgsJobs()}
                            disabled={ngsJobLoading}
                            onChange={(event) => void loadConsensusFromNgsJob(event.target.value)}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 disabled:opacity-50"
                        >
                            <option value="">
                                {ngsJobsLoading ? 'Loading completed NGS runs…' : ngsJobLoading ? 'Loading consensus…' : 'Select completed NGS run…'}
                            </option>
                            {ngsJobs.map((job) => (
                                <option key={job.id} value={job.id}>
                                    {job.name}
                                </option>
                            ))}
                        </select>
                    </label>
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Strand</span>
                        <select
                            value={strand}
                            onChange={(event) => setStrand(event.target.value as StrandMode)}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5"
                        >
                            <option value="auto">Auto-pick best strand</option>
                            <option value="forward">Forward only</option>
                            <option value="reverse">Reverse complement only</option>
                        </select>
                    </label>
                    <label className="flex items-end gap-2 rounded border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs text-slate-400">
                        <input
                            type="checkbox"
                            className="rounded border-slate-600 bg-slate-800"
                            checked={effectiveCircularReference}
                            disabled={mode === 'global' || referenceScope !== 'full' || !sequenceData.circular}
                            onChange={(event) => setCircularReference(event.target.checked)}
                        />
                        {mode === 'global' ? 'Global mode uses a linear reference' : 'Treat reference as circular'}
                    </label>
                </div>

                <div className="grid gap-2 sm:grid-cols-2">
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Match score</span>
                        <input
                            type="range"
                            min={1}
                            max={5}
                            step={0.5}
                            value={matchScore}
                            onChange={(event) => setMatchScore(Number(event.target.value))}
                            className="w-full accent-blue-500"
                        />
                        <div className="text-xs text-slate-500">{matchScore.toFixed(1)}</div>
                    </label>
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Mismatch score</span>
                        <input
                            type="range"
                            min={-6}
                            max={0}
                            step={0.5}
                            value={mismatchScore}
                            onChange={(event) => setMismatchScore(Number(event.target.value))}
                            className="w-full accent-blue-500"
                        />
                        <div className="text-xs text-slate-500">{mismatchScore.toFixed(1)}</div>
                    </label>
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Gap open</span>
                        <input
                            type="range"
                            min={-12}
                            max={0}
                            step={0.5}
                            value={gapOpenScore}
                            onChange={(event) => setGapOpenScore(Number(event.target.value))}
                            className="w-full accent-blue-500"
                        />
                        <div className="text-xs text-slate-500">{gapOpenScore.toFixed(1)}</div>
                    </label>
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Gap extend</span>
                        <input
                            type="range"
                            min={-4}
                            max={0}
                            step={0.25}
                            value={gapExtendScore}
                            onChange={(event) => setGapExtendScore(Number(event.target.value))}
                            className="w-full accent-blue-500"
                        />
                        <div className="text-xs text-slate-500">{gapExtendScore.toFixed(2)}</div>
                    </label>
                </div>

                <div className="rounded border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs text-slate-400">
                    {referenceName} • {referenceSequence.length.toLocaleString()} nt
                    {effectiveCircularReference ? ' • circular reference placement enabled' : ''}
                </div>

                <label className="space-y-1">
                    <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Query label</span>
                    <input
                        value={queryName}
                        onChange={(event) => setQueryName(event.target.value)}
                        placeholder={parsedQuery.name !== 'Untitled Sequence' ? parsedQuery.name : 'Query sequence'}
                        className="w-full rounded border border-slate-600 bg-slate-800 px-3 py-2"
                    />
                </label>

                <label className="space-y-1">
                    <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Query sequence</span>
                    <textarea
                        value={queryRaw}
                        onChange={(event) => setQueryRaw(event.target.value)}
                        rows={8}
                        className="w-full rounded border border-slate-600 bg-slate-800 px-3 py-2 font-mono text-xs"
                    />
                </label>

                {multipleQueryRecords && <p role="alert">This panel compares one query with the reference. Use Alignments for multiple FASTA records; they will not be joined into one sequence here.</p>}
                <div className={`rounded border px-3 py-2 text-xs ${invalidQuery ? 'border-red-800 bg-red-900/20 text-red-300' : 'border-slate-800 bg-slate-950/70 text-slate-400'}`}>
                    Parsed query: {parsedQuery.sequence.length.toLocaleString()} nt
                    {invalidQuery
                        ? ` • invalid characters present: ${parsedQuery.invalidCharacters.join(', ')}`
                        : ''}
                </div>

                <button
                    onClick={() => void runAlignment()}
                    disabled={loading || !canRun}
                    className="w-full rounded-lg bg-blue-600 px-3 py-2 font-medium text-white transition-colors hover:bg-blue-500 disabled:opacity-50"
                >
                    {loading ? 'Aligning…' : 'Run Alignment'}
                </button>
            </div>

            {error && (
                <div className="rounded border border-red-800 bg-red-900/30 px-3 py-2 text-sm text-red-300">
                    {error}
                </div>
            )}

            {result && (
                <>
                    <div className="rounded-xl border border-slate-700 bg-slate-900/50 px-3 py-3">
                        <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Sequence alignment</div>
                        <div className="mt-1 text-sm font-medium text-amber-200">{alignmentDisplayName}</div>
                        <div className="mt-2 text-xs text-slate-400">
                            {result.mode} • {result.strand} strand • Ref {formatHalfOpenSpan(referenceOffset + result.reference_start, referenceOffset + result.reference_end, Boolean(result.reference_wraps_origin))}
                            {' '}• Query {formatHalfOpenSpan(result.query_start, result.query_end)}
                        </div>
                        {result.strand === 'reverse' && <p className="mt-2 text-xs text-slate-400">
                            Query positions refer to its reverse complement, including the difference events below.
                            {result.query_input_start != null && result.query_input_end != null && <> Original query interval: {formatHalfOpenSpan(result.query_input_start, result.query_input_end)}.</>}
                        </p>}
                    </div>

                    <div className="grid grid-cols-2 gap-2">
                        <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                            <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Aligned Identity</div>
                            <div className="mt-2 text-xl font-semibold text-slate-100">{(result.identity_pct ?? result.ungapped_identity).toFixed(2)}%</div>
                            <div className="mt-1 text-xs text-slate-400">{result.matches} matches • {result.mismatches} mismatches</div>
                        </div>
                        <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                            <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Query Span</div>
                            <div className="mt-2 text-xl font-semibold text-slate-100">{result.query_coverage.toFixed(1)}%</div>
                            <div className="mt-1 text-xs text-slate-400">
                                {result.query_aligned_bases ?? (result.query_end - result.query_start)} bases in the aligned span, including insertions
                            </div>
                        </div>
                    </div>

                    <div className="grid grid-cols-2 gap-2">
                        <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                            <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Reference Span</div>
                            <div className="mt-2 text-xl font-semibold text-slate-100">{result.reference_coverage.toFixed(1)}%</div>
                            <div className="mt-1 text-xs text-slate-400">
                                {result.reference_aligned_bases ?? 0} covered bases
                                {result.reference_wraps_origin ? ' • wraps origin' : ''}
                            </div>
                        </div>
                        <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                            <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Alignment Score</div>
                            <div className="mt-2 text-xl font-semibold text-slate-100">{result.score.toFixed(1)}</div>
                            <div className="mt-1 text-xs text-slate-400">
                                {result.aligned_columns ?? result.alignment_length} aligned columns
                                {(result.query_soft_clip_left || result.query_soft_clip_right)
                                    ? ` • query soft clips ${result.query_soft_clip_left ?? 0}/${result.query_soft_clip_right ?? 0}`
                                    : ''}
                            </div>
                        </div>
                    </div>

                    <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                        <div className="flex items-center justify-between">
                            <div>
                                <div className="font-medium text-slate-200">Variant Calls</div>
                                <div className="mt-1 text-xs text-slate-500">
                                    {result.variants.length} difference event{result.variants.length === 1 ? '' : 's'}
                                </div>
                            </div>
                            <button
                                onClick={annotateVariants}
                                disabled={result.variants.length === 0}
                                className="rounded-lg bg-amber-600 px-3 py-2 text-xs font-medium text-white transition-colors hover:bg-amber-500 disabled:opacity-50"
                            >
                                Annotate Variants
                            </button>
                        </div>

                        <div className="mt-3 space-y-2 max-h-48 overflow-y-auto">
                            {result.variants.length === 0 ? (
                                <div className="text-xs text-slate-500">No mismatches or indels within the aligned span.</div>
                            ) : result.variants.map((variant) => (
                                <button
                                    key={`${variant.type}:${variant.start}:${variant.end}:${variant.query}`}
                                    onMouseEnter={() => {
                                        const regions = buildHighlightRegions(
                                            referenceOffset + variant.start,
                                            referenceOffset + variant.end,
                                            Boolean(variant.reference_wraps_origin) && referenceScope === 'full',
                                            sequenceData.sequence.length,
                                            variant.type === 'substitution' ? '#f59e0b' : variant.type === 'deletion' ? '#ef4444' : '#06b6d4',
                                            variant.label,
                                        );
                                        onHighlight([...baseHighlights, ...regions]);
                                    }}
                                    onMouseLeave={() => onHighlight(baseHighlights)}
                                    className="w-full rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-left transition-colors hover:border-slate-600"
                                >
                                    <div className="flex items-center justify-between gap-3">
                                        <span className="font-medium text-slate-200">{variant.label}</span>
                                        <span className="text-xs uppercase text-slate-500">{variant.type}</span>
                                    </div>
                                    <div className="mt-1 text-xs text-slate-400">
                                        Ref {formatHalfOpenSpan(referenceOffset + variant.start, referenceOffset + variant.end, Boolean(variant.reference_wraps_origin), sequenceData.sequence.length, effectiveCircularReference)}
                                        {' '}• Query {formatHalfOpenSpan(variant.query_start, variant.query_end, false, parsedQuery.sequence.length)}
                                    </div>
                                </button>
                            ))}
                        </div>
                    </div>

                    <div className="rounded-xl border border-slate-700 bg-slate-950/70 p-3">
                        <div className="mb-2 font-medium text-slate-200">Rendered Alignment</div>
                        <div className="space-y-3 max-h-[26rem] overflow-auto font-mono text-xs">
                            {blocks.map((block) => (
                                <div key={`${block.referenceStart}:${block.queryStart}`} className="space-y-1 rounded border border-slate-800 bg-slate-900/60 p-2">
                                    <div className="text-slate-300">
                                        <span className="mr-3 inline-block w-20 text-slate-500">Ref {block.reference.replace(/-/g, '').length ? block.referenceStart + referenceOffset + 1 : '—'}</span>
                                        {block.reference}
                                        <span className="ml-3 text-slate-500">{block.reference.replace(/-/g, '').length ? block.referenceEnd + referenceOffset : '—'}</span>
                                    </div>
                                    <div>
                                        <span className="mr-3 inline-block w-20 text-slate-600"> </span>
                                        <span className="text-emerald-300">{block.midline}</span>
                                    </div>
                                    <div className="text-cyan-200">
                                        <span className="mr-3 inline-block w-20 text-slate-500">Qry {block.query.replace(/-/g, '').length ? block.queryStart + 1 : '—'}</span>
                                        {block.query}
                                        <span className="ml-3 text-slate-500">{block.query.replace(/-/g, '').length ? block.queryEnd : '—'}</span>
                                    </div>
                                </div>
                            ))}
                        </div>
                    </div>
                </>
            )}
        </div>
    );
}
