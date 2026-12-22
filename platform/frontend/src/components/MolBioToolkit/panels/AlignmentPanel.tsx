import { useInputOwnership } from './useInputOwnership';
import { useEffect, useMemo, useRef, useState } from 'react';
import {
    alignMolBioSequences,
    fetchCompletedNgsRuns,
    fetchNgsRunConsensus,
    saveMolBioAlignment,
    type CompletedNgsRunItem,
    type SequenceAlignmentResult,
} from '../../../lib/api';
import {
    consumeMolBioAlignmentHandoff,
    ngsResultHref,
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

    let referencePosition = typeof result.reference_start === 'number' ? result.reference_start : 0;
    let queryPosition = typeof result.query_start === 'number' ? result.query_start : 0;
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
    selectedSequenceId = null,
    selectedExactRevisionId = null,
    isDirty = false,
    readOnly = false,
    sequencingEnabled = true,
    ngsHandoffHref,
    savedAlignmentRecord = null,
    onClearSavedAlignmentRecord,
    initialDraft = null,
    onDraftChange,
}: AlignmentPanelProps) {
    const referenceRevisionId = selectedExactRevisionId ?? sequenceData.currentRevisionId ?? null;
    const [referenceScope, setReferenceScope] = useState<'full' | 'selection'>(() => initialDraft?.referenceScope ?? 'full');
    const [mode, setMode] = useState<AlignmentMode>(() => initialDraft?.mode ?? 'placement');
    const [strand, setStrand] = useState<StrandMode>(() => initialDraft?.strand ?? 'auto');
    const [circularReference, setCircularReference] = useState(() => initialDraft?.circularReference ?? sequenceData.circular);
    const [ngsHandoff] = useState(() => (
        initialDraft?.queryRaw
            ? null
            : consumeMolBioAlignmentHandoff(selectedSequenceId, referenceRevisionId)
    ));
    const [comparisonTargetId, setComparisonTargetId] = useState(() => initialDraft?.comparisonTargetId ?? '');
    const [queryName, setQueryName] = useState(() => initialDraft?.queryName ?? ngsHandoff?.queryName ?? '');
    const [queryRaw, setQueryRaw] = useState(() => initialDraft?.queryRaw ?? ngsHandoff?.querySequence ?? '');
    const [ngsLoadNotice, setNgsLoadNotice] = useState<string | null>(() => (
        initialDraft?.ngsLoadNotice !== undefined
            ? initialDraft.ngsLoadNotice
            : ngsHandoff
                ? `Loaded ${ngsHandoff.queryName}${ngsHandoff.sourceJobId ? ` from NGS run ${ngsHandoff.sourceJobId}` : ''}.`
                : null
    ));
    const [ngsJobs, setNgsJobs] = useState<CompletedNgsRunItem[]>([]);
    const [ngsJobsLoaded, setNgsJobsLoaded] = useState(false);
    const [ngsJobsLoading, setNgsJobsLoading] = useState(false);
    const [ngsJobsError, setNgsJobsError] = useState<string | null>(null);
    const [selectedNgsJobId, setSelectedNgsJobId] = useState(() => initialDraft?.selectedNgsJobId ?? ngsHandoff?.sourceJobId ?? '');
    const [selectedNgsRunStatus, setSelectedNgsRunStatus] = useState<string | null>(null);
    const [ngsJobLoading, setNgsJobLoading] = useState(false);
    const [savingAlignment, setSavingAlignment] = useState(false);
    const [savedReceipt, setSavedReceipt] = useState<SavedAlignmentDetail | null>(null);
    const [saveError, setSaveError] = useState<string | null>(null);

    const manualEditCountRef = useRef(0);
    const consumedTransferIdsRef = useRef<Set<string>>(new Set(ngsHandoff?.transferId ? [ngsHandoff.transferId] : []));
    const ngsJobsAbortRef = useRef<AbortController | null>(null);
    const ngsConsensusAbortRef = useRef<AbortController | null>(null);
    const alignAbortRef = useRef<AbortController | null>(null);

    useEffect(() => () => {
        ngsJobsAbortRef.current?.abort();
        ngsConsensusAbortRef.current?.abort();
        alignAbortRef.current?.abort();
    }, []);

    // If selectedSequenceId or revision arrives after mount, consume any matching target-bound NGS handoff.
    useEffect(() => {
        if (!selectedSequenceId || queryRaw.trim() || manualEditCountRef.current > 0) return;
        const pending = consumeMolBioAlignmentHandoff(selectedSequenceId, referenceRevisionId);
        if (!pending) return;
        if (pending.transferId && consumedTransferIdsRef.current.has(pending.transferId)) return;
        if (pending.transferId) consumedTransferIdsRef.current.add(pending.transferId);
        setQueryName(pending.queryName);
        setQueryRaw(pending.querySequence);
        if (pending.sourceJobId) setSelectedNgsJobId(pending.sourceJobId);
        setNgsLoadNotice(
            `Loaded ${pending.queryName}${pending.sourceJobId ? ` from NGS run ${pending.sourceJobId}` : ''}.`,
        );
    }, [queryRaw, referenceRevisionId, selectedSequenceId]);

    const loadCompletedNgsJobs = async (force = false) => {
        if (sequencingEnabled === false) return;
        if ((!force && ngsJobsLoaded) || ngsJobsLoading) return;
        ngsJobsAbortRef.current?.abort();
        const controller = new AbortController();
        ngsJobsAbortRef.current = controller;
        setNgsJobsLoading(true);
        setNgsJobsError(null);
        try {
            const items = await fetchCompletedNgsRuns(controller.signal);
            if (controller.signal.aborted) return;
            setNgsJobs(items);
            setNgsJobsLoaded(true);
        } catch (err) {
            if (controller.signal.aborted) return;
            setNgsJobsError(err instanceof Error ? err.message : 'Failed to load completed NGS runs.');
        } finally {
            if (!controller.signal.aborted) setNgsJobsLoading(false);
        }
    };

    const loadConsensusFromNgsJob = async (jobId: string) => {
        setSelectedNgsJobId(jobId);
        setSelectedNgsRunStatus(null);
        if (!jobId) return;
        ngsConsensusAbortRef.current?.abort();
        const controller = new AbortController();
        ngsConsensusAbortRef.current = controller;
        const editVersionBeforeFetch = manualEditCountRef.current;
        setNgsJobLoading(true);
        setError(null);
        try {
            const consensus = await fetchNgsRunConsensus(jobId, controller.signal);
            if (controller.signal.aborted) return;
            const jobMeta = ngsJobs.find((j) => j.id === jobId);
            const label = consensus.source === 'artifact_fasta' && jobMeta?.name
                ? jobMeta.name
                : consensus.label;
            setSelectedNgsRunStatus(consensus.status);
            if (manualEditCountRef.current !== editVersionBeforeFetch) {
                setNgsLoadNotice(`Consensus for ${label} finished loading, but your manual query edits were kept.`);
                return;
            }
            setComparisonTargetId('');
            setQueryName(label);
            setQueryRaw(consensus.sequence);
            setNgsLoadNotice(
                `Loaded consensus ${consensus.source === 'artifact_fasta' ? 'FASTA ' : ''}from NGS run ${label}.`,
            );
        } catch (err) {
            if (controller.signal.aborted) return;
            setError(err instanceof Error ? err.message : 'Could not load consensus sequence from the selected NGS run.');
        } finally {
            if (!controller.signal.aborted) setNgsJobLoading(false);
        }
    };
    const [matchScore, setMatchScore] = useState(2);
    const [mismatchScore, setMismatchScore] = useState(-1);
    const [gapOpenScore, setGapOpenScore] = useState(-6);
    const [gapExtendScore, setGapExtendScore] = useState(-1);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [resultState, setResultState] = useState<{ token: object | 'initial-draft'; value: SequenceAlignmentResult } | null>(() => (
        initialDraft?.result ? { token: 'initial-draft', value: initialDraft.result as SequenceAlignmentResult } : null
    ));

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
    const owner = useInputOwnership([sequenceData.sequence, sequenceData.name, sequenceData.circular, referenceSequence, referenceOffset, referenceScope, circularReference, queryRaw, parsedQuery.sequence, mode, strand, matchScore, mismatchScore, gapOpenScore, gapExtendScore]);
    const initialTokenRef = useRef(owner.token);
    const result = resultState && (
        resultState.token === owner.token
        || (resultState.token === 'initial-draft' && owner.token === initialTokenRef.current)
    ) ? resultState.value : null;
    const alignmentDisplayName = getAlignmentDisplayName(result?.query_name ?? submittedQueryName);
    useEffect(() => {
        setLoading(false);
        setError(null);
        setSavedReceipt(null);
        setSaveError(null);
    }, [owner.token]);

    const onDraftChangeRef = useRef(onDraftChange);
    onDraftChangeRef.current = onDraftChange;
    useEffect(() => {
        if (!onDraftChangeRef.current) return;
        onDraftChangeRef.current({
            referenceScope,
            mode,
            strand,
            circularReference,
            comparisonTargetId,
            queryName,
            queryRaw,
            selectedNgsJobId,
            ngsLoadNotice,
            result,
        });
    }, [
        circularReference,
        comparisonTargetId,
        mode,
        ngsLoadNotice,
        queryName,
        queryRaw,
        referenceScope,
        result,
        selectedNgsJobId,
        strand,
    ]);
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

    const selectedComparisonTarget = useMemo(
        () => comparisonTargets.find((item) => item.id === comparisonTargetId) ?? null,
        [comparisonTargetId, comparisonTargets],
    );
    const queryMatchesTarget = Boolean(
        selectedComparisonTarget
        && !selectedComparisonTarget.isDirty
        && parsedQuery.sequence === parseSequenceInput(selectedComparisonTarget.sequence).sequence,
    );
    const querySequenceId = queryMatchesTarget ? (selectedComparisonTarget?.sequenceId ?? null) : null;
    const queryRevisionId = queryMatchesTarget ? (selectedComparisonTarget?.revisionId ?? null) : null;
    const canSaveAlignment = Boolean(
        result
        && !readOnly
        && !isDirty
        && selectedSequenceId
        && referenceRevisionId
        && querySequenceId
        && queryRevisionId,
    );
    const saveAlignmentDisabledReason = useMemo(() => {
        if (readOnly) return 'Read-only mode: saving new alignment records is disabled.';
        if (isDirty) return 'Save the current reference construct before saving this alignment.';
        if (!selectedSequenceId || !referenceRevisionId) {
            return 'Reference construct must be saved with an immutable revision before saving this alignment.';
        }
        if (!querySequenceId || !queryRevisionId) {
            return 'Select a saved open workspace tab (without unsaved edits) as the query to save an immutable alignment record.';
        }
        return null;
    }, [isDirty, queryRevisionId, querySequenceId, readOnly, referenceRevisionId, selectedSequenceId]);

    const handleSaveAlignment = async () => {
        if (!canSaveAlignment || !selectedSequenceId || !referenceRevisionId || !querySequenceId || !queryRevisionId) return;
        setSavingAlignment(true);
        setSaveError(null);
        try {
            const response = await saveMolBioAlignment({
                title: `${referenceName} vs ${alignmentDisplayName}`,
                reference_sequence_id: selectedSequenceId,
                reference_revision_id: referenceRevisionId,
                query_sequence_id: querySequenceId,
                query_revision_id: queryRevisionId,
                reference_start: referenceScope === 'selection' && selectionRange ? selectionRange.start : null,
                reference_end: referenceScope === 'selection' && selectionRange ? selectionRange.end : null,
                settings: {
                    mode,
                    strand,
                    circular_reference: effectiveCircularReference,
                    match_score: matchScore,
                    mismatch_score: mismatchScore,
                    gap_open_score: gapOpenScore,
                    gap_extend_score: gapExtendScore,
                },
                idempotency_key: `molbio-align-save-${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`,
            });
            setSavedReceipt(response.data);
        } catch (err) {
            setSaveError(err instanceof Error ? err.message : 'Failed to save alignment.');
        } finally {
            setSavingAlignment(false);
        }
    };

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

        alignAbortRef.current?.abort();
        const controller = new AbortController();
        alignAbortRef.current = controller;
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
            if (!controller.signal.aborted && owner.isCurrent()) {
                setResultState({ token: owner.token, value: response.data });
            }
        } catch (alignmentError) {
            if (!controller.signal.aborted && owner.isCurrent()) {
                setError(alignmentError instanceof Error ? alignmentError.message : 'Alignment failed');
            }
        } finally {
            if (!controller.signal.aborted && owner.isCurrent()) setLoading(false);
        }
    };

    const annotateVariants = () => {
        if (readOnly || !result || result.variants.length === 0) return;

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

    if (savedAlignmentRecord) {
        type StoredAlignmentResult = SequenceAlignmentResult & {
            slice_reference_start?: number | null;
            slice_reference_end?: number | null;
        };
        const storedResult = savedAlignmentRecord.has_full_result && savedAlignmentRecord.result
            ? (savedAlignmentRecord.result as unknown as StoredAlignmentResult)
            : null;
        const savedSliceStart = typeof storedResult?.slice_reference_start === 'number'
            ? storedResult.slice_reference_start
            : (savedAlignmentRecord.reference_start ?? 0);
        const savedSliceEnd = typeof storedResult?.slice_reference_end === 'number'
            ? storedResult.slice_reference_end
            : (savedAlignmentRecord.reference_end ?? null);
        const savedIsSliced = storedResult?.slice_reference_start != null
            || storedResult?.slice_reference_end != null
            || savedAlignmentRecord.reference_start != null
            || savedAlignmentRecord.reference_end != null;
        const savedSliceLength = storedResult?.reference_sequence?.length
            ?? (savedSliceEnd != null ? savedSliceEnd - savedSliceStart : null);
        // Legacy records saved before slice bounds were split out overwrote storedResult.reference_start/end
        // with the full-construct slice window; avoid adding savedSliceStart a second time on those records.
        const storedCoordsAlreadyAbsolute = Boolean(
            storedResult
            && savedSliceStart > 0
            && typeof storedResult.reference_start === 'number'
            && typeof storedResult.reference_end === 'number'
            && storedResult.reference_start >= savedSliceStart
            && (
                (savedSliceLength != null && storedResult.reference_end > savedSliceLength)
                || (
                    storedResult.slice_reference_start == null
                    && savedSliceEnd != null
                    && storedResult.reference_start === savedSliceStart
                    && storedResult.reference_end === savedSliceEnd
                )
            ),
        );
        const savedBlockRefOffset = storedCoordsAlreadyAbsolute ? 0 : savedSliceStart;
        const savedVariantRefOffset = savedSliceStart;
        const savedBlocks = storedResult
            ? alignmentBlocks(
                storedResult,
                70,
                !savedIsSliced ? storedResult.reference_sequence?.length : undefined,
            )
            : [];
        const savedSpanStart = storedResult && typeof storedResult.reference_start === 'number'
            ? savedBlockRefOffset + storedResult.reference_start
            : null;
        const savedSpanEnd = storedResult && typeof storedResult.reference_end === 'number'
            ? savedBlockRefOffset + storedResult.reference_end
            : null;
        return (
            <div className="space-y-4 p-3 text-sm" aria-label="Saved alignment record">
                <div className="rounded-xl border border-amber-500/60 bg-amber-950/30 p-3">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                        <div>
                            <div className="text-[11px] uppercase tracking-[0.12em] text-amber-300">
                                Saved alignment · Read-only
                            </div>
                            <h4 className="mt-1 font-semibold text-slate-100">{savedAlignmentRecord.title}</h4>
                            <div className="mt-1 text-xs text-slate-300">
                                Ref: {savedAlignmentRecord.reference_name || savedAlignmentRecord.reference_sequence_id}
                                {' '}vs Query: {savedAlignmentRecord.query_name || savedAlignmentRecord.query_sequence_id}
                            </div>
                            {storedResult && savedSpanStart !== null && savedSpanEnd !== null && (
                                <div className="mt-1 text-xs text-slate-400">
                                    Ref {formatHalfOpenSpan(
                                        savedSpanStart,
                                        savedSpanEnd,
                                        Boolean(storedResult.reference_wraps_origin) && !savedIsSliced,
                                        !savedIsSliced ? storedResult.reference_sequence?.length : undefined,
                                        Boolean(storedResult.reference_wraps_origin) && !savedIsSliced,
                                    )}
                                    {typeof storedResult.query_start === 'number' && typeof storedResult.query_end === 'number' && (
                                        <> • Query {formatHalfOpenSpan(storedResult.query_start, storedResult.query_end)}</>
                                    )}
                                </div>
                            )}
                            <div className="mt-1 text-xs text-slate-400">
                                Saved {new Date(savedAlignmentRecord.created_at).toLocaleString()} · Operation <code>{savedAlignmentRecord.operation_id}</code>
                            </div>
                        </div>
                        {onClearSavedAlignmentRecord && (
                            <button
                                type="button"
                                onClick={onClearSavedAlignmentRecord}
                                className="rounded border border-slate-600 bg-slate-800 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-700"
                            >
                                New Alignment
                            </button>
                        )}
                    </div>
                </div>

                <div className="grid grid-cols-3 gap-2">
                    <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                        <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Identity</div>
                        <div className="mt-1 text-lg font-semibold text-slate-100">{savedAlignmentRecord.identity_pct.toFixed(2)}%</div>
                    </div>
                    <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                        <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Score</div>
                        <div className="mt-1 text-lg font-semibold text-slate-100">{savedAlignmentRecord.score.toFixed(1)}</div>
                    </div>
                    <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                        <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Variants</div>
                        <div className="mt-1 text-lg font-semibold text-slate-100">{savedAlignmentRecord.variant_count}</div>
                    </div>
                </div>

                {storedResult ? (
                    <>
                        <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                            <div className="flex items-center justify-between">
                                <div>
                                    <div className="font-medium text-slate-200">Variant Calls</div>
                                    <div className="mt-1 text-xs text-slate-500">
                                        {(storedResult.variants ?? []).length} difference event{(storedResult.variants ?? []).length === 1 ? '' : 's'}
                                    </div>
                                </div>
                                <button
                                    type="button"
                                    disabled
                                    title="Saved alignments are read-only."
                                    className="rounded-lg bg-amber-600 px-3 py-2 text-xs font-medium text-white opacity-50"
                                >
                                    Annotate Variants
                                </button>
                            </div>
                            <div className="mt-3 max-h-48 space-y-2 overflow-y-auto">
                                {(storedResult.variants ?? []).length === 0 ? (
                                    <div className="text-xs text-slate-500">No mismatches or indels within the aligned span.</div>
                                ) : (storedResult.variants ?? []).map((variant) => (
                                    <div
                                        key={`${variant.type}:${variant.start}:${variant.end}:${variant.query}`}
                                        className="rounded-lg border border-slate-800 bg-slate-950/70 px-3 py-2 text-xs"
                                    >
                                        <div className="flex items-center justify-between gap-3">
                                            <span className="font-medium text-slate-200">{variant.label}</span>
                                            <span className="uppercase text-slate-500">{variant.type}</span>
                                        </div>
                                        <div className="mt-1 text-slate-400">
                                            Ref {formatHalfOpenSpan(
                                                savedVariantRefOffset + variant.start,
                                                savedVariantRefOffset + variant.end,
                                                Boolean(variant.reference_wraps_origin) && !savedIsSliced,
                                                !savedIsSliced ? storedResult.reference_sequence?.length : undefined,
                                                Boolean(storedResult.reference_wraps_origin) && !savedIsSliced,
                                            )}
                                            {' '}• Query {formatHalfOpenSpan(variant.query_start, variant.query_end)}
                                        </div>
                                    </div>
                                ))}
                            </div>
                        </div>

                        <div className="rounded-xl border border-slate-700 bg-slate-950/70 p-3">
                            <div className="mb-2 font-medium text-slate-200">Rendered Alignment</div>
                            <div className="max-h-[26rem] space-y-3 overflow-auto font-mono text-xs">
                                {savedBlocks.map((block) => (
                                    <div key={`${block.referenceStart}:${block.queryStart}`} className="space-y-1 rounded border border-slate-800 bg-slate-900/60 p-2">
                                        <div className="text-slate-300">
                                            <span className="mr-3 inline-block w-20 text-slate-500">Ref {block.reference.replace(/-/g, '').length ? block.referenceStart + savedBlockRefOffset + 1 : '—'}</span>
                                            {block.reference}
                                            <span className="ml-3 text-slate-500">{block.reference.replace(/-/g, '').length ? block.referenceEnd + savedBlockRefOffset : '—'}</span>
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
                ) : (
                    <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3 text-xs text-slate-300">
                        This legacy saved alignment record stored summary metrics only (score, identity, and variant count) and does not include base-by-base alignment blocks.
                    </div>
                )}
            </div>
        );
    }

    return (
        <div className="space-y-4 p-3 text-sm">
            <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                    <h4 className="font-semibold text-slate-200">Alignment</h4>
                    <p className="mt-1 text-xs leading-5 text-slate-500">
                        Compare a query sequence with the current construct.
                    </p>
                </div>
                {sequencingEnabled !== false && ngsHandoffHref && (
                    <div className="flex flex-wrap items-center gap-2">
                        {isDirty && !readOnly && (
                            <span className="text-xs text-amber-300">
                                (unsaved edits — save first to compare latest)
                            </span>
                        )}
                        <a
                            href={ngsHandoffHref}
                            className="rounded border border-cyan-700/60 bg-cyan-950/40 px-2.5 py-1 text-xs font-medium text-cyan-200 hover:bg-cyan-900/50"
                        >
                            Compare in NGS
                        </a>
                    </div>
                )}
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
                    {sequencingEnabled !== false && (
                        <div className="space-y-1">
                            <label className="block space-y-1">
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
                            {ngsJobsError && (
                                <div role="alert" className="flex items-center justify-between gap-2 text-xs text-red-300">
                                    <span>{ngsJobsError}</span>
                                    <button
                                        type="button"
                                        onClick={() => void loadCompletedNgsJobs(true)}
                                        className="shrink-0 underline hover:text-red-200"
                                    >
                                        Retry
                                    </button>
                                </div>
                            )}
                            {selectedNgsJobId && (
                                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
                                    <span>Run status: {selectedNgsRunStatus ?? 'completed'}</span>
                                    <a
                                        href={ngsResultHref(selectedNgsJobId)}
                                        className="text-cyan-300 underline hover:text-cyan-200"
                                    >
                                        Open full run in NGS
                                    </a>
                                </div>
                            )}
                        </div>
                    )}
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
                        onChange={(event) => {
                            manualEditCountRef.current += 1;
                            setQueryRaw(event.target.value);
                        }}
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
                        <div className="flex flex-wrap items-start justify-between gap-2">
                            <div>
                                <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Sequence alignment</div>
                                <div className="mt-1 text-sm font-medium text-amber-200">{alignmentDisplayName}</div>
                            </div>
                            {!readOnly && (
                                <button
                                    type="button"
                                    onClick={() => void handleSaveAlignment()}
                                    disabled={!canSaveAlignment || savingAlignment}
                                    title={saveAlignmentDisabledReason ?? 'Save this alignment against immutable reference and query revisions'}
                                    className="rounded-lg border border-emerald-600 bg-emerald-950/60 px-3 py-1.5 text-xs font-medium text-emerald-200 transition-colors hover:bg-emerald-900/60 disabled:cursor-not-allowed disabled:opacity-50"
                                >
                                    {savingAlignment ? 'Saving…' : 'Save Alignment'}
                                </button>
                            )}
                        </div>
                        <div className="mt-2 text-xs text-slate-400">
                            {result.mode} • {result.strand} strand • Ref {formatHalfOpenSpan(referenceOffset + result.reference_start, referenceOffset + result.reference_end, Boolean(result.reference_wraps_origin))}
                            {' '}• Query {formatHalfOpenSpan(result.query_start, result.query_end)}
                        </div>
                        {result.strand === 'reverse' && <p className="mt-2 text-xs text-slate-400">
                            Query positions refer to its reverse complement, including the difference events below.
                            {result.query_input_start != null && result.query_input_end != null && <> Original query interval: {formatHalfOpenSpan(result.query_input_start, result.query_input_end)}.</>}
                        </p>}
                        {!canSaveAlignment && !readOnly && saveAlignmentDisabledReason && (
                            <p className="mt-2 text-xs text-slate-400">{saveAlignmentDisabledReason}</p>
                        )}
                        {saveError && (
                            <p role="alert" className="mt-2 text-xs text-red-300">{saveError}</p>
                        )}
                        {savedReceipt && (
                            <div role="status" className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded border border-emerald-700/60 bg-emerald-950/40 px-2.5 py-1.5 text-xs text-emerald-200">
                                <span>Saved alignment <code>{savedReceipt.operation_id}</code>.</span>
                                <a href={savedReceipt.reopen_href} className="underline hover:text-emerald-100">
                                    Reopen saved alignment
                                </a>
                            </div>
                        )}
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
                                disabled={readOnly || result.variants.length === 0}
                                title={readOnly ? 'Read-only mode: annotating variants is disabled.' : undefined}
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
