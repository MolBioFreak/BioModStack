import { digestFragmentEnds, digestFragmentsForAssembly } from '../../../lib/digestAssemblyTransfer';
import {
    endOperations,
    type AssemblyFragmentEnd,
    type AssemblyFragmentInput,
    type EndOperationName,
    type EndOperationResponse,
    type FivePrimePhosphate,
} from '../../../lib/api';
import { useEffect, useMemo, useRef, useState } from 'react';
import { saveRestrictionDigest, restrictionRecognitionSite, digestCleavages, type RestrictionCleavageEvent } from '../../../lib/restrictionAnalysis';
import { restrictionSpecialCase } from '../../../lib/restrictionSpecialCases';
import { VirtualGelCanvas, type VirtualGelComparisonLane, type VirtualGelFragment } from '../studio/VirtualGelCanvas';
import { complementSequence } from '../utils/nucleotides';
import type { HighlightedRegion, SelectionInfo, SequenceData } from '../types';
import type {
    RestrictionAnalysisBatch,
    RestrictionCatalogReceipt,
    RestrictionDigestEnd,
    RestrictionDigestFragment,
    RestrictionDigestSaveAcknowledgement,
    RestrictionDigestSimulation,
    RestrictionProductReleaseReceipt,
    RestrictionRecord,
    RestrictionCatalogSummary,
} from '../../../lib/restrictionAnalysis';

type CutFilter = 'all' | 'zero' | 'unique' | 'double' | 'three_plus' | 'selection';
type GroupFilter = 'all' | 'golden_gate' | 'digest' | 'nicking' | 'recognition_only' | 'special';
export type QuickMapGroup = 'unique' | 'double' | 'three_plus' | 'nicking' | 'type_iis';

interface DigestPanelProps {
    onUseInAssembly?: (fragments: AssemblyFragmentInput[]) => void;
    mobile?: boolean;
    compactLandscape?: boolean;
    sequenceData: SequenceData;
    sequenceId: string | null;
    selection?: SelectionInfo | null;
    onHighlight: (regions: HighlightedRegion[]) => void;
    selectedEnzymes?: string[];
    onEnzymesChange?: (enzymes: string[]) => void;
    onMapVisibilityRequest?: () => void;
    groupSameSiteLabels?: boolean;
    onGroupSameSiteLabelsChange?: (grouped: boolean) => void;
    catalog: RestrictionCatalogReceipt | null;
    productEvidence?: RestrictionProductReleaseReceipt | null;
    catalogRecords: Array<RestrictionRecord | RestrictionCatalogSummary>;
    analysis: RestrictionAnalysisBatch | null;
    authorityLoading: boolean;
    authorityError: string | null;
    digestSimulation: RestrictionDigestSimulation | null;
    digestLoading: boolean;
    digestError: string | null;
    onDigestSelectionChange: (enzymeIds: string[]) => void;
    onSimulateDigest: (enzymeIds: string[], excludedCleavageGroupIds?: string[]) => void;
    onAnalyzeAll?: () => Promise<RestrictionAnalysisBatch | undefined> | void;
    onReadEnzymeDetails?: (enzymeIds: string[]) => Promise<RestrictionRecord[]>;
    initialExcluded?: string[];
    onExcludedChange?: (ids: string[]) => void;
}

interface EnzymeCutData {
    record: RestrictionRecord | RestrictionCatalogSummary;
    summary: RestrictionAnalysisBatch['analysis']['enzyme_summaries'][number] | null;
    cuts: number[];
    selectionCuts: number;
}

export function getQuickMapEnzymeNames(enzymes: Pick<EnzymeCutData, 'record' | 'summary'>[], group: QuickMapGroup): string[] {
    return enzymes.filter(({ record, summary }) => {
        if (!summary || restrictionSpecialCase(record.enzyme_id)) return false;
        const sites = summary.recognition_site_count_definite + summary.recognition_site_count_possible;
        if (sites === 0) return false;
        if (group === 'unique') return summary.double_strand_break_count === 1;
        if (group === 'double') return summary.double_strand_break_count === 2;
        if (group === 'three_plus') return summary.double_strand_break_count >= 3;
        if (group === 'nicking') return summary.nick_count > 0;
        return record.golden_gate_compatible;
    }).map(({ record }) => record.enzyme_id);
}
export function mergeMappedEnzymes(current: string[], additions: string[]): string[] { return Array.from(new Set([...current, ...additions])); }
export interface QuickMapSelectionState { selectedEnzymes: string[]; activeGroups: Set<QuickMapGroup> }
export function toggleQuickMapGroupSelection(state: QuickMapSelectionState, manuallyMappedEnzymes: Set<string>, enzymes: EnzymeCutData[], group: QuickMapGroup): QuickMapSelectionState {
    const activeGroups = new Set(state.activeGroups);
    const groupIds = getQuickMapEnzymeNames(enzymes, group);
    if (!activeGroups.has(group)) return { activeGroups: new Set([...activeGroups, group]), selectedEnzymes: mergeMappedEnzymes(state.selectedEnzymes, groupIds) };
    activeGroups.delete(group);
    const retained = new Set([...activeGroups].flatMap((entry) => getQuickMapEnzymeNames(enzymes, entry)));
    const removed = new Set(groupIds);
    return { activeGroups, selectedEnzymes: state.selectedEnzymes.filter((id) => !removed.has(id) || manuallyMappedEnzymes.has(id) || retained.has(id)) };
}

function endLabel(end: RestrictionDigestEnd): string {
    const state = end.five_prime_phosphate ?? (end.enzyme_created ? 'phosphorylated' : 'unknown');
    const phosphate = state === 'phosphorylated' ? ' (5′ phosphate)' : state === 'unphosphorylated' ? ' (5′ OH)' : '';
    return endLabelBase(end) + phosphate;
}
function endLabelBase(end: RestrictionDigestEnd): string {
    if (end.kind === 'five_prime_overhang') return `5′ ${end.overhang_sequence_5to3} overhang`;
    if (end.kind === 'three_prime_overhang') return `3′ ${end.overhang_sequence_5to3} overhang`;
    if (end.kind === 'blunt') return 'blunt end';
    if (end.kind === 'natural') return 'natural end';
    return 'uncut circular end';
}
function shortEndBadge(end: AssemblyFragmentEnd | null | undefined): string {
    if (!end) return 'Circular';
    if (end.type === 'sticky_5') return `5′ ${end.overhang || ''}`.trim();
    if (end.type === 'sticky_3') return `3′ ${end.overhang || ''}`.trim();
    return 'Blunt';
}
function inSelection(position: number, selection: SelectionInfo | null | undefined, length: number, circular: boolean): boolean {
    if (!selection || selection.start === selection.end) return false;
    const start = Math.max(0, Math.min(length, selection.start));
    const end = Math.max(0, Math.min(length, selection.end));
    return circular && start > end ? position >= start || position < end : position >= Math.min(start, end) && position < Math.max(start, end);
}

function computeFragmentsFromCuts(
    cuts: number[],
    sequenceLength: number,
    circular: boolean,
): VirtualGelFragment[] {
    if (sequenceLength <= 0) return [];
    const uniqueSorted = Array.from(
        new Set(
            cuts
                .filter((pos) => Number.isFinite(pos))
                .map((pos) => (circular ? ((pos % sequenceLength) + sequenceLength) % sequenceLength : pos))
                .filter((pos) => (circular ? pos >= 0 && pos < sequenceLength : pos > 0 && pos < sequenceLength)),
        ),
    ).sort((a, b) => a - b);

    if (uniqueSorted.length === 0) {
        return [{ fragmentIndex: 0, lengthBp: sequenceLength }];
    }
    if (circular) {
        if (uniqueSorted.length === 1) {
            return [{ fragmentIndex: 0, lengthBp: sequenceLength }];
        }
        const lengths: number[] = [];
        for (let i = 0; i < uniqueSorted.length; i += 1) {
            const start = uniqueSorted[i];
            const end = i + 1 < uniqueSorted.length ? uniqueSorted[i + 1] : uniqueSorted[0] + sequenceLength;
            const span = end - start;
            if (span > 0) lengths.push(span);
        }
        return lengths.map((lengthBp, idx) => ({ fragmentIndex: idx, lengthBp }));
    }
    const boundaries = [0, ...uniqueSorted, sequenceLength];
    const lengths: number[] = [];
    for (let i = 0; i < boundaries.length - 1; i += 1) {
        const span = boundaries[i + 1] - boundaries[i];
        if (span > 0) lengths.push(span);
    }
    return lengths.map((lengthBp, idx) => ({ fragmentIndex: idx, lengthBp }));
}

function buildComparisonLanes(
    digestSimulation: RestrictionDigestSimulation,
    digestEnzymes: string[],
    analysis: RestrictionAnalysisBatch | null,
    sequenceData: SequenceData,
): VirtualGelComparisonLane[] {
    const seqLen = digestSimulation.source?.content_length || sequenceData.sequence.length;
    const isCircular = digestSimulation.source ? digestSimulation.source.topology === 'circular' : sequenceData.circular;
    const selectedIds = digestSimulation.selected_enzyme_ids.length > 0
        ? digestSimulation.selected_enzyme_ids
        : digestEnzymes;
    const combinedFragments: VirtualGelFragment[] = digestSimulation.fragments.map((f) => ({
        fragmentIndex: f.fragment_index,
        lengthBp: f.reference_span_bp,
    }));

    const lanes: VirtualGelComparisonLane[] = [];
    if (seqLen > 0) {
        lanes.push({
            label: 'Uncut',
            fragments: [{ fragmentIndex: -1, lengthBp: seqLen }],
        });
    }

    if (selectedIds.length >= 2) {
        const cleavages = digestCleavages(digestSimulation);
        for (const enzymeId of selectedIds.slice(0, 4)) {
            const cutsFromAnalysis = (analysis?.analysis.occurrences ?? [])
                .filter((occ) => occ.enzyme_id === enzymeId)
                .flatMap((occ) => occ.double_strand_events)
                .filter((ev) => ev.status === 'complete' && ev.top_boundary !== null)
                .map((ev) => ev.top_boundary as number);
            const cutsFromSimOcc = (digestSimulation.occurrences ?? [])
                .filter((occ) => occ.enzyme_id === enzymeId)
                .flatMap((occ) => occ.double_strand_events)
                .filter((ev) => ev.status === 'complete' && ev.top_boundary !== null)
                .map((ev) => ev.top_boundary as number);
            const cutsFromCleavages = cleavages
                .filter((c) => c.contributing_enzyme_ids.includes(enzymeId))
                .map((c) => c.top_boundary);
            const cuts = cutsFromAnalysis.length > 0
                ? cutsFromAnalysis
                : cutsFromSimOcc.length > 0
                    ? cutsFromSimOcc
                    : cutsFromCleavages;
            lanes.push({
                label: enzymeId,
                fragments: computeFragmentsFromCuts(cuts, seqLen, isCircular),
            });
        }
        lanes.push({
            label: 'Combined',
            fragments: combinedFragments,
            highlight: true,
        });
    } else {
        lanes.push({
            label: selectedIds[0] || sequenceData.name || 'Digest',
            fragments: combinedFragments,
            highlight: true,
        });
    }

    return lanes;
}

interface TwoStrandTerminiDisplay {
    topLeftPrefix: string;
    topLeftOverhang: string;
    topLeftPad: string;
    topLeftDuplex: string;
    topRightDuplex: string;
    topRightOverhang: string;
    topRightPad: string;
    topRightSuffix: string;
    botLeftPrefix: string;
    botLeftOverhang: string;
    botLeftPad: string;
    botLeftDuplex: string;
    botRightDuplex: string;
    botRightOverhang: string;
    botRightPad: string;
    botRightSuffix: string;
    elided: boolean;
}

function buildTwoStrandTerminiDisplay(
    sequence: string,
    leftEnd: AssemblyFragmentEnd | null | undefined,
    rightEnd: AssemblyFragmentEnd | null | undefined,
): TwoStrandTerminiDisplay {
    const seq = sequence.toUpperCase();
    const left = leftEnd ?? { type: 'blunt', overhang: '' };
    const right = rightEnd ?? { type: 'blunt', overhang: '' };
    const leftOv = (left.overhang || '').toUpperCase();
    const rightOv = (right.overhang || '').toUpperCase();

    const leftProtrudesTop = left.type === 'sticky_5'
        ? (left.protruding_strand ?? 'top') === 'top'
        : left.type === 'sticky_3'
            ? (left.protruding_strand ?? 'bottom') === 'top'
            : false;
    const rightProtrudesTop = right.type === 'sticky_3'
        ? (right.protruding_strand ?? 'top') === 'top'
        : right.type === 'sticky_5'
            ? (right.protruding_strand ?? 'bottom') === 'top'
            : false;

    const leftTopStart = left.type !== 'blunt' && leftProtrudesTop ? Math.min(leftOv.length, seq.length) : 0;
    const rightTopTrim = right.type !== 'blunt' && rightProtrudesTop ? Math.min(rightOv.length, Math.max(0, seq.length - leftTopStart)) : 0;
    const duplexCore = seq.slice(leftTopStart, seq.length - rightTopTrim);
    const duplexComp = complementSequence(duplexCore, 'dna');

    const elided = duplexCore.length > 14;
    const flankLen = elided ? 6 : duplexCore.length;
    const topLeftDuplex = elided ? duplexCore.slice(0, flankLen) : duplexCore;
    const topRightDuplex = elided ? duplexCore.slice(-flankLen) : '';
    const botLeftDuplex = elided ? duplexComp.slice(0, flankLen) : duplexComp;
    const botRightDuplex = elided ? duplexComp.slice(-flankLen) : '';

    const leftPhos = left.five_prime_phosphate;
    const rightPhos = right.five_prime_phosphate;

    // Pad left terminal labels to an identical 6-char width so top and bottom duplex bases align column-for-column.
    const topLeftPrefix = leftPhos === 'phosphorylated' ? " 5'-P-" : leftPhos === 'unphosphorylated' ? "5'-OH-" : "   5'-";
    const botLeftPrefix = "3'-OH-";
    const topRightSuffix = "-OH-3'";
    const botRightSuffix = rightPhos === 'phosphorylated' ? "-P-5'" : rightPhos === 'unphosphorylated' ? "-OH-5'" : "-5'";

    let topLeftOverhang = '';
    let topLeftPad = '';
    let botLeftOverhang = '';
    let botLeftPad = '';
    if (left.type !== 'blunt' && leftOv.length > 0) {
        if (leftProtrudesTop) {
            topLeftOverhang = leftOv;
            botLeftPad = ' '.repeat(leftOv.length);
        } else {
            // Bottom strand protrudes on left; overhang is 5'->3' on bottom, so 3'->5' left-to-right is reversed.
            botLeftOverhang = leftOv.split('').reverse().join('');
            topLeftPad = ' '.repeat(leftOv.length);
        }
    }

    let topRightOverhang = '';
    let topRightPad = '';
    let botRightOverhang = '';
    let botRightPad = '';
    if (right.type !== 'blunt' && rightOv.length > 0) {
        if (rightProtrudesTop) {
            topRightOverhang = rightOv;
            botRightPad = ' '.repeat(rightOv.length);
        } else {
            // Bottom strand protrudes on right; overhang is 5'->3' on bottom, so 3'->5' left-to-right is reversed.
            botRightOverhang = rightOv.split('').reverse().join('');
            topRightPad = ' '.repeat(rightOv.length);
        }
    }

    return {
        topLeftPrefix,
        topLeftOverhang,
        topLeftPad,
        topLeftDuplex,
        topRightDuplex,
        topRightOverhang,
        topRightPad,
        topRightSuffix,
        botLeftPrefix,
        botLeftOverhang,
        botLeftPad,
        botLeftDuplex,
        botRightDuplex,
        botRightOverhang,
        botRightPad,
        botRightSuffix,
        elided,
    };
}

function ligationSealSummary(leftPhos?: FivePrimePhosphate, rightPhos?: FivePrimePhosphate): { text: string; tone: string } {
    if (leftPhos === 'phosphorylated' && rightPhos === 'phosphorylated') {
        return { text: "Ligation Seal: Both strands 5′-P", tone: 'text-emerald-400' };
    }
    if (leftPhos === 'unphosphorylated' && rightPhos === 'unphosphorylated') {
        return { text: "Ligation Seal: Both 5′-OH (rSAP — blocks self-ligation)", tone: 'text-amber-300' };
    }
    if (
        (leftPhos === 'phosphorylated' && rightPhos === 'unphosphorylated')
        || (leftPhos === 'unphosphorylated' && rightPhos === 'phosphorylated')
    ) {
        return { text: "Ligation Seal: Mixed 5′-P / 5′-OH (single-strand seal)", tone: 'text-amber-300' };
    }
    return { text: "Ligation Seal: 5′-P state unspecified", tone: 'text-slate-400' };
}

type EndOpQuickButton = {
    id: 'keep_sticky' | EndOperationName;
    label: string;
};

const QUICK_END_OPS: EndOpQuickButton[] = [
    { id: 'keep_sticky', label: 'Keep Sticky' },
    { id: 'fill_in', label: 'Fill-in (Klenow)' },
    { id: 'remove_3_overhang', label: "3'→5' Exo" },
    { id: 'remove_5_overhang_nuclease', label: 'ss-Nuclease' },
    { id: 'dephosphorylate', label: 'Dephos (rSAP)' },
];

function DigestEndOperationsCard({
    simulation,
    fragment,
    sequenceId,
    sequenceName,
    savedDigest,
    onSelectFragment,
    onUseInAssembly,
}: {
    simulation: RestrictionDigestSimulation;
    fragment: RestrictionDigestFragment;
    sequenceId: string | null;
    sequenceName: string;
    savedDigest?: Pick<RestrictionDigestSaveAcknowledgement, 'outputs'> | null;
    onSelectFragment: (fragmentIndex: number) => void;
    onUseInAssembly?: (fragments: AssemblyFragmentInput[]) => void;
}) {
    const baseEnds = useMemo(() => digestFragmentEnds(fragment), [fragment]);
    const isCircular = fragment.topology === 'circular' || fragment.left_end.kind === 'no_cut_circular';
    const fragmentKey = `${simulation.simulation_sha256 ?? ''}:${fragment.fragment_index}:${fragment.top_strand_sequence.length}`;

    const [opState, setOpState] = useState<{
        key: string;
        activeOp: 'keep_sticky' | EndOperationName;
        dephosphorylated: boolean;
        pending: EndOperationName | null;
        result: EndOperationResponse | null;
        error: string | null;
    }>({
        key: fragmentKey,
        activeOp: 'keep_sticky',
        dephosphorylated: false,
        pending: null,
        result: null,
        error: null,
    });
    const abortRef = useRef<AbortController | null>(null);
    useEffect(() => () => abortRef.current?.abort(), []);

    const currentState = opState.key === fragmentKey
        ? opState
        : {
            key: fragmentKey,
            activeOp: 'keep_sticky' as const,
            dephosphorylated: false,
            pending: null,
            result: null,
            error: null,
        };

    const effectiveSeq = currentState.result?.sequence ?? fragment.top_strand_sequence;
    const effectiveLeft = currentState.result?.left_end ?? baseEnds.left_end ?? null;
    const effectiveRight = currentState.result?.right_end ?? baseEnds.right_end ?? null;

    const runEndOp = async (opId: 'keep_sticky' | EndOperationName) => {
        abortRef.current?.abort();
        if (opId === 'keep_sticky') {
            setOpState({
                key: fragmentKey,
                activeOp: 'keep_sticky',
                dephosphorylated: false,
                pending: null,
                result: null,
                error: null,
            });
            return;
        }
        if (isCircular) return;

        const controller = new AbortController();
        abortRef.current = controller;
        // Dephos composes on top of the current working ends; overhang blunting starts from raw digest ends so switching tools is clean.
        const useCurrentWorking = opId === 'dephosphorylate' && currentState.result !== null;
        const sourceSeq = useCurrentWorking ? currentState.result!.sequence : fragment.top_strand_sequence;
        const sourceLeft = useCurrentWorking ? currentState.result!.left_end : (baseEnds.left_end ?? null);
        const sourceRight = useCurrentWorking ? currentState.result!.right_end : (baseEnds.right_end ?? null);

        setOpState((prev) => ({
            ...(prev.key === fragmentKey ? prev : {
                key: fragmentKey,
                activeOp: 'keep_sticky' as const,
                dephosphorylated: false,
                result: null,
            }),
            pending: opId,
            error: null,
        }));

        try {
            const response = (await endOperations('preview', {
                source: {
                    kind: 'inline',
                    name: `${sequenceName} fragment ${fragment.fragment_index + 1}`,
                    sequence: sourceSeq,
                    left_end: sourceLeft,
                    right_end: sourceRight,
                    features: null,
                },
                operation: opId,
                end: 'both',
                new_name: `${sequenceName} fragment ${fragment.fragment_index + 1} ${opId.replace(/_/g, ' ')}`,
            }, controller.signal)).data;

            if (controller.signal.aborted) return;
            setOpState((prev) => ({
                key: fragmentKey,
                activeOp: opId === 'dephosphorylate'
                    ? (prev.key === fragmentKey && prev.activeOp !== 'keep_sticky' ? prev.activeOp : 'dephosphorylate')
                    : opId,
                dephosphorylated: opId === 'dephosphorylate'
                    ? true
                    : (response.left_end.five_prime_phosphate === 'unphosphorylated' && response.right_end.five_prime_phosphate === 'unphosphorylated'),
                pending: null,
                result: response,
                error: null,
            }));
        } catch (err) {
            if (controller.signal.aborted) return;
            const detail = (err as { response?: { data?: { detail?: unknown } } } | null)?.response?.data?.detail;
            const message = typeof detail === 'string' && detail
                ? detail
                : err instanceof Error
                    ? err.message
                    : 'End operation preview failed.';
            setOpState((prev) => ({
                ...(prev.key === fragmentKey ? prev : {
                    key: fragmentKey,
                    activeOp: 'keep_sticky' as const,
                    dephosphorylated: false,
                    result: null,
                }),
                pending: null,
                error: message,
            }));
        }
    };

    const handleSendToCloning = () => {
        if (!onUseInAssembly) return;
        const transferred = digestFragmentsForAssembly(
            simulation,
            [fragment.fragment_index],
            sequenceId,
            sequenceName,
            savedDigest,
        );
        if (transferred.length === 0) return;
        const base = transferred[0];
        if (currentState.result) {
            const baseOpLabel = QUICK_END_OPS.find((item) => item.id === currentState.activeOp)?.label ?? currentState.activeOp;
            const opLabel = currentState.dephosphorylated && currentState.activeOp !== 'dephosphorylate'
                ? `${baseOpLabel} + Dephos (rSAP)`
                : baseOpLabel;
            onUseInAssembly([{
                ...base,
                name: `${base.name} (${opLabel})`,
                sequence: currentState.result.sequence,
                circular: false,
                source_end: currentState.result.sequence.length,
                left_end: currentState.result.left_end,
                right_end: currentState.result.right_end,
                metadata: {
                    ...(base.metadata ?? {}),
                    end_operation: currentState.activeOp,
                    end_operation_changed: currentState.result.changed,
                    retained_ends: true,
                },
            }]);
            return;
        }
        onUseInAssembly(transferred);
    };

    const termini = useMemo(
        () => buildTwoStrandTerminiDisplay(effectiveSeq, effectiveLeft, effectiveRight),
        [effectiveLeft, effectiveRight, effectiveSeq],
    );
    const seal = ligationSealSummary(effectiveLeft?.five_prime_phosphate, effectiveRight?.five_prime_phosphate);
    const segRange = fragment.source_segments.length > 0
        ? `${(fragment.source_segments[0][0] + 1).toLocaleString()}..${fragment.source_segments[fragment.source_segments.length - 1][1].toLocaleString()}`
        : null;

    return (
        <section
            data-digest-end-ops="true"
            aria-label="BMS Physical End Operations"
            className="space-y-3 rounded-xl border border-slate-700/90 bg-slate-900/80 p-3 text-xs"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h5 className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-200">
                    BMS Physical End Operations
                </h5>
                <span className="rounded-full border border-indigo-500/40 bg-indigo-500/15 px-2 py-0.5 font-mono text-[10px] font-semibold text-indigo-200">
                    2-STRAND MODEL
                </span>
            </div>

            {simulation.fragments.length > 1 && simulation.fragments.length <= 8 && (
                <div className="flex flex-wrap items-center gap-1.5">
                    <span className="text-[11px] text-slate-400">Fragment:</span>
                    {simulation.fragments.map((frag) => {
                        const active = frag.fragment_index === fragment.fragment_index;
                        return (
                            <button
                                key={frag.fragment_index}
                                type="button"
                                onClick={() => onSelectFragment(frag.fragment_index)}
                                className={`rounded border px-2 py-0.5 font-mono text-[11px] transition-colors ${active
                                    ? 'border-amber-400/70 bg-amber-500/20 text-amber-200'
                                    : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:border-slate-500'
                                }`}
                            >
                                #{frag.fragment_index + 1} · {frag.reference_span_bp.toLocaleString()} bp
                            </button>
                        );
                    })}
                </div>
            )}
            {simulation.fragments.length > 8 && (
                <div className="flex flex-wrap items-center gap-2">
                    <label className="flex items-center gap-1.5 text-[11px] text-slate-400">
                        <span>Inspect fragment ({simulation.fragments.length} total):</span>
                        <select
                            aria-label="Inspect digest fragment"
                            value={fragment.fragment_index}
                            onChange={(e) => onSelectFragment(Number(e.target.value))}
                            className="rounded border border-slate-600 bg-slate-800 px-2 py-1 font-mono text-[11px] text-slate-100"
                        >
                            {simulation.fragments.map((frag) => (
                                <option key={frag.fragment_index} value={frag.fragment_index}>
                                    #{frag.fragment_index + 1} · {frag.reference_span_bp.toLocaleString()} bp
                                </option>
                            ))}
                        </select>
                    </label>
                    {[...simulation.fragments]
                        .sort((a, b) => b.reference_span_bp - a.reference_span_bp)
                        .slice(0, 4)
                        .map((frag) => {
                            const active = frag.fragment_index === fragment.fragment_index;
                            return (
                                <button
                                    key={frag.fragment_index}
                                    type="button"
                                    onClick={() => onSelectFragment(frag.fragment_index)}
                                    className={`rounded border px-2 py-0.5 font-mono text-[11px] transition-colors ${active
                                        ? 'border-amber-400/70 bg-amber-500/20 text-amber-200'
                                        : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:border-slate-500'
                                    }`}
                                >
                                    #{frag.fragment_index + 1} · {frag.reference_span_bp.toLocaleString()} bp
                                </button>
                            );
                        })}
                </div>
            )}

            <div className="rounded-lg border border-slate-800 bg-slate-950/90 p-2.5 font-mono text-[11px] leading-relaxed">
                <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 font-sans text-[11px] text-slate-400">
                    <span>
                        Fragment {fragment.fragment_index + 1} ({effectiveSeq.length.toLocaleString()} bp)
                        {segRange ? ` · ${segRange}` : ''} — explicit top/bottom termini:
                    </span>
                    <span className="font-mono text-[10px] text-cyan-300">
                        {shortEndBadge(effectiveLeft)} / {shortEndBadge(effectiveRight)}
                    </span>
                </div>
                {isCircular ? (
                    <div className="text-amber-200/90 font-sans text-xs">
                        Uncut circular duplex ({effectiveSeq.length.toLocaleString()} bp) — cut with an enzyme to expose physical 5′/3′ ends.
                    </div>
                ) : (
                    <div className="overflow-x-auto whitespace-pre text-[11px]">
                        <div>
                            <span className={effectiveLeft?.five_prime_phosphate === 'unphosphorylated' ? 'text-amber-300' : 'text-emerald-400'}>
                                {termini.topLeftPrefix}
                            </span>
                            <span>{termini.topLeftPad}</span>
                            {termini.topLeftOverhang && <span className="font-semibold text-cyan-300">{termini.topLeftOverhang}</span>}
                            <span className="text-slate-200">{termini.topLeftDuplex}</span>
                            {termini.elided && <span className="text-slate-500">...</span>}
                            <span className="text-slate-200">{termini.topRightDuplex}</span>
                            {termini.topRightOverhang && <span className="font-semibold text-cyan-300">{termini.topRightOverhang}</span>}
                            <span>{termini.topRightPad}</span>
                            <span className="text-slate-400">{termini.topRightSuffix}</span>
                        </div>
                        <div>
                            <span className="text-slate-400">{termini.botLeftPrefix}</span>
                            <span>{termini.botLeftPad}</span>
                            {termini.botLeftOverhang && <span className="font-semibold text-cyan-300">{termini.botLeftOverhang}</span>}
                            <span className="text-slate-300">{termini.botLeftDuplex}</span>
                            {termini.elided && <span className="text-slate-500">...</span>}
                            <span className="text-slate-300">{termini.botRightDuplex}</span>
                            {termini.botRightOverhang && <span className="font-semibold text-cyan-300">{termini.botRightOverhang}</span>}
                            <span>{termini.botRightPad}</span>
                            <span className={effectiveRight?.five_prime_phosphate === 'unphosphorylated' ? 'text-amber-300' : 'text-emerald-400'}>
                                {termini.botRightSuffix}
                            </span>
                        </div>
                    </div>
                )}
            </div>

            <div className="flex flex-wrap gap-1.5">
                {QUICK_END_OPS.map((btn) => {
                    const isSelected = btn.id === 'dephosphorylate'
                        ? currentState.dephosphorylated
                        : currentState.activeOp === btn.id;
                    const isBusy = currentState.pending === btn.id;
                    const disabled = Boolean(currentState.pending) || (isCircular && btn.id !== 'keep_sticky');
                    return (
                        <button
                            key={btn.id}
                            type="button"
                            disabled={disabled}
                            aria-pressed={isSelected}
                            onClick={() => void runEndOp(btn.id)}
                            className={`rounded-md border px-2.5 py-1 text-[11px] font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${isSelected
                                ? 'border-blue-400 bg-blue-600/25 text-blue-100'
                                : 'border-slate-700 bg-slate-800/90 text-slate-200 hover:border-slate-500 hover:bg-slate-800'
                            }`}
                        >
                            {isBusy ? `${btn.label}…` : btn.label}
                        </button>
                    );
                })}
            </div>

            {currentState.result && (
                <div className="space-y-1 rounded border border-slate-800 bg-slate-950/60 px-2.5 py-1.5 text-[11px] text-slate-300">
                    <div className="font-mono text-cyan-200">
                        {currentState.result.sequence.length.toLocaleString()} bp · +{currentState.result.changed.bases_added} / −{currentState.result.changed.bases_removed} bases
                    </div>
                    {currentState.result.notes.map((note) => (
                        <div key={note} className="text-amber-200">{note}</div>
                    ))}
                </div>
            )}
            {currentState.error && (
                <div role="alert" className="rounded border border-red-800/70 bg-red-950/40 px-2.5 py-1.5 text-[11px] text-red-200">
                    {currentState.error}
                </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
                <span className={`text-[11px] font-medium ${seal.tone}`}>{seal.text}</span>
                {onUseInAssembly && (
                    <button
                        type="button"
                        onClick={handleSendToCloning}
                        disabled={Boolean(currentState.pending)}
                        className="rounded-md bg-blue-600 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-blue-500 disabled:opacity-40"
                    >
                        Send to Cloning Studio →
                    </button>
                )}
            </div>
        </section>
    );
}

function indexRestrictionAnalysis(analysis: RestrictionAnalysisBatch | null) {
    const summaries = new Map(analysis?.analysis.enzyme_summaries.map(row => [row.enzyme_id, row]) ?? []);
    const occurrences = new Map<string, RestrictionAnalysisBatch['analysis']['occurrences']>();
    for (const occurrence of analysis?.analysis.occurrences ?? []) {
        const rows = occurrences.get(occurrence.enzyme_id) ?? [];
        rows.push(occurrence);
        occurrences.set(occurrence.enzyme_id, rows);
    }
    return { summaries, occurrences };
}

function buildEnzymeRows(records: DigestPanelProps['catalogRecords'], index: ReturnType<typeof indexRestrictionAnalysis>, selection: SelectionInfo | null | undefined, sequence: SequenceData): EnzymeCutData[] {
    return records.map(record => {
        const occurrences = index.occurrences.get(record.enzyme_id) ?? [];
        return { record, summary: index.summaries.get(record.enzyme_id) ?? null, cuts: occurrences.map(row => row.site_start), selectionCuts: occurrences.filter(row => inSelection(row.site_start, selection, sequence.sequence.length, sequence.circular)).length };
    });
}

function filterEnzymeRows(rows: EnzymeCutData[], searchQuery: string, groupFilter: GroupFilter, cutFilter: CutFilter) {
    const query = searchQuery.trim().toLowerCase();
    return rows.filter(({ record, summary, selectionCuts }) => {
        if (Boolean(restrictionSpecialCase(record.enzyme_id)) !== (groupFilter === 'special')) return false;
        if (query && ![record.enzyme_id, record.canonical_name, restrictionRecognitionSite(record), ...record.aliases].some(value => value.toLowerCase().includes(query))) return false;
        if (groupFilter === 'special') return true; // Motif counts are not ordinary cut-count filters.
        if (groupFilter === 'golden_gate' && !record.golden_gate_compatible) return false;
        if (groupFilter === 'digest' && record.analysis_capability !== 'digest_simulation') return false;
        if (groupFilter === 'nicking' && (summary?.nick_count ?? 0) === 0) return false;
        if (groupFilter === 'recognition_only' && record.analysis_capability !== 'recognition_only') return false;
        if (!summary) return groupFilter === 'recognition_only' || cutFilter === 'all';
        const count = summary.double_strand_break_count;
        if (cutFilter === 'zero') return count === 0;
        if (cutFilter === 'unique') return count === 1;
        if (cutFilter === 'double') return count === 2;
        if (cutFilter === 'three_plus') return count >= 3;
        if (cutFilter === 'selection') return selectionCuts > 0;
        return true;
    });
}

const CUT_FILTERS: Array<[CutFilter, string]> = [['all','All'],['unique','1x'],['double','2x'],['three_plus','3x+'],['zero','0x'],['selection','In Selection']];
const GROUP_FILTERS: Array<[GroupFilter, string]> = [['all','All Types'],['golden_gate','Golden Gate'],['digest','Digest-ready'],['nicking','Nicking'],['recognition_only','Recognition only']];
const QUICK: Array<[QuickMapGroup, string]> = [['unique','Map all 1x'],['double','Map all 2x'],['three_plus','Map all 3x+'],['nicking','Map nicking'],['type_iis','Map Golden Gate']];

export function DigestPanel({ mobile = false, compactLandscape = false, sequenceData, selection, onHighlight, selectedEnzymes = [], onEnzymesChange, onMapVisibilityRequest, groupSameSiteLabels = true, onGroupSameSiteLabelsChange, catalog, catalogRecords, analysis, authorityLoading, authorityError, digestSimulation, digestLoading, digestError, onDigestSelectionChange, onSimulateDigest, onAnalyzeAll, onReadEnzymeDetails, productEvidence, sequenceId, onUseInAssembly , initialExcluded, onExcludedChange }: DigestPanelProps) {
    const substrateError = sequenceData.moleculeStrandedness !== 'double'
        ? 'Digest requires confirmed double-stranded DNA. Single-stranded or unknown substrates are unsupported.'
        : null;
    const [assemblySelection, setAssemblySelection] = useState<{simulation: RestrictionDigestSimulation; indices: number[]} | null>(null);
    const assemblyIndices = assemblySelection?.simulation === digestSimulation ? assemblySelection.indices : [];
    const [inspectedEndOpsState, setInspectedEndOpsState] = useState<{ simulation: RestrictionDigestSimulation; fragmentIndex: number } | null>(null);
    const [digestEnzymes, setDigestEnzymes] = useState<string[]>([]);
    const detailKey = JSON.stringify([catalog?.catalog_id, catalog?.catalog_sha256, [...new Set([...selectedEnzymes, ...digestEnzymes])].sort()]);
    const [detailState, setDetailState] = useState<{ key: string; records?: RestrictionRecord[]; error?: string } | null>(null);
    const detailOwner = useRef(detailKey);
    detailOwner.current = detailKey;
    const readDetails = async () => {
        if (!onReadEnzymeDetails) return;
        const key = detailKey;
        setDetailState({ key });
        try {
            const records = await onReadEnzymeDetails([...new Set([...selectedEnzymes, ...digestEnzymes])]);
            if (detailOwner.current === key) setDetailState({ key, records });
        } catch (error) {
            if (detailOwner.current === key) setDetailState({ key, error: error instanceof Error ? error.message : 'Enzyme details unavailable.' });
        }
    };
    const visibleDetails = detailState?.key === detailKey ? detailState : null;
    const [saveState, setSaveState] = useState<{ simulation: RestrictionDigestSimulation; pending?: boolean; saved?: RestrictionDigestSaveAcknowledgement; error?: string } | null>(null);
    const [excluded, setExcluded] = useState<string[]>(() => initialExcluded ?? []);
    const onExcludedChangeRef = useRef(onExcludedChange);
    onExcludedChangeRef.current = onExcludedChange;
    useEffect(() => {
        onExcludedChangeRef.current?.(excluded);
    }, [excluded]);
    const [savedOpen, setSavedOpen] = useState(false);
    const [analyzeAllError, setAnalyzeAllError] = useState<string | null>(null);
    const appliedExcluded = digestSimulation?.excluded_cleavage_group_ids ?? [];
    const runDigest = (ids: string[]) => {
        if (ids.length) onSimulateDigest(digestEnzymes, ids);
        else onSimulateDigest(digestEnzymes);
    };
    const saveRequest = useRef<{ simulation: RestrictionDigestSimulation; key: string } | null>(null);
    const saveDigest = async () => {
        if (!digestSimulation) return;
        if (saveRequest.current?.simulation !== digestSimulation) saveRequest.current = { simulation: digestSimulation, key: crypto.randomUUID() };
        setSaveState({ simulation: digestSimulation, pending: true });
        try {
            const saved = await saveRestrictionDigest(digestSimulation, saveRequest.current.key, appliedExcluded);
            setSaveState(current => current?.simulation === digestSimulation ? { simulation: digestSimulation, saved } : current);
        } catch (error) {
            setSaveState(current => current?.simulation === digestSimulation ? { simulation: digestSimulation, error: error instanceof Error ? error.message : 'Digest save failed.' } : current);
        }
    };
    const currentSave = saveState?.simulation === digestSimulation ? saveState : null;
    // The server lists only the sites that were cut, so keep the list from the run with nothing excluded and show it
    // while exclusions are applied; otherwise an unchecked site could not be switched back on.
    const siteListKey = digestSimulation ? JSON.stringify([digestSimulation.source, digestSimulation.selected_enzyme_ids]) : '';
    const allSites = useRef<{ key: string; sites: RestrictionCleavageEvent[] } | null>(null);
    if (digestSimulation && !digestSimulation.excluded_cleavage_group_ids?.length) allSites.current = { key: siteListKey, sites: digestCleavages(digestSimulation) };
    const cleavageSites = !digestSimulation ? []
        : digestSimulation.excluded_cleavage_group_ids?.length && allSites.current?.key === siteListKey ? allSites.current.sites
        : digestCleavages(digestSimulation);
    const [searchQuery, setSearchQuery] = useState('');
    const [displayPage, setDisplayPage] = useState(0);
    const [cutFilter, setCutFilter] = useState<CutFilter>('all');
    const [groupFilter, setGroupFilter] = useState<GroupFilter>('all');
    const [activeQuickMapGroups, setActiveQuickMapGroups] = useState<Set<QuickMapGroup>>(new Set());
    const selectedEnzymesRef = useRef(selectedEnzymes);
    const manualRef = useRef(new Set(selectedEnzymes));
    const recordsRef = useRef(catalogRecords);
    recordsRef.current = catalogRecords;
    const mappingContextRef = useRef({ sequenceId, dna: sequenceData.sequence, circular: sequenceData.circular, catalog: catalog?.catalog_sha256 });

    selectedEnzymesRef.current = selectedEnzymes;
    const activeGroupsRef = useRef(activeQuickMapGroups);
    activeGroupsRef.current = activeQuickMapGroups;
    const mappingGeneration = useRef(0);
    const pendingGroups = useRef(new Map<QuickMapGroup | 'filtered', symbol>());
    const [mappingError, setMappingError] = useState<string | null>(null);
    const [pendingMappingCount, setPendingMappingCount] = useState(0);
    const updateMapped = (ids: string[]) => {
        selectedEnzymesRef.current = ids;
        onEnzymesChange?.(ids);
    };
    const updateGroups = (groups: Set<QuickMapGroup>) => {
        activeGroupsRef.current = groups;
        setActiveQuickMapGroups(groups);
    };
    const cancelPendingMapping = () => {
        mappingGeneration.current++;
        pendingGroups.current.clear();
        setPendingMappingCount(0);
        setMappingError(null);
    };
    useEffect(() => () => { mappingGeneration.current++; }, []);

    useEffect(() => {
        setDigestEnzymes([]);
        setExcluded([]);
        onDigestSelectionChange([]);
        const previous = mappingContextRef.current;
        if (previous.sequenceId !== sequenceId || previous.dna !== sequenceData.sequence || previous.circular !== sequenceData.circular
            || (previous.catalog !== undefined && previous.catalog !== catalog?.catalog_sha256)) cancelPendingMapping();
        mappingContextRef.current = { sequenceId, dna: sequenceData.sequence, circular: sequenceData.circular, catalog: catalog?.catalog_sha256 };
        updateGroups(new Set());
        manualRef.current = new Set(selectedEnzymesRef.current);
        onHighlight([]);
    }, [sequenceId, sequenceData.sequence, sequenceData.circular, catalog?.catalog_sha256, onDigestSelectionChange, onHighlight]);

    const indexedAnalysis = useMemo(() => indexRestrictionAnalysis(analysis), [analysis]);
    const enzymeData = useMemo(() => buildEnzymeRows(catalogRecords, indexedAnalysis, selection, sequenceData), [catalogRecords, indexedAnalysis, selection, sequenceData.sequence, sequenceData.circular]);
    const hasFullAnalysis = catalogRecords.length > 0 && catalogRecords.every(record => indexedAnalysis.summaries.has(record.enzyme_id));
    const filtered = useMemo(() => filterEnzymeRows(enzymeData, searchQuery, groupFilter, cutFilter), [cutFilter, enzymeData, groupFilter, searchQuery]);
    const specialCasesVisible = groupFilter === 'special';
    const displayCounts = useMemo(() => {
        const rows = filtered.flatMap(row => row.summary ? [row.summary] : []);
        return rows.reduce((counts, row) => ({
            definite: counts.definite + row.recognition_site_count_definite,
            possible: counts.possible + row.recognition_site_count_possible,
            dsb: counts.dsb + row.double_strand_break_count,
            nicks: counts.nicks + row.nick_count,
            enzymes: counts.enzymes + 1,
        }), { definite: 0, possible: 0, dsb: 0, nicks: 0, enzymes: 0 });
    }, [filtered]);
    const filteredMapIds = useMemo(() => filtered.filter(({ summary }) => summary !== null && summary.recognition_site_count_definite + summary.recognition_site_count_possible > 0).map(({ record }) => record.enzyme_id), [filtered]);

    // Paging only bounds mounted rows; special cases remain available by explicit choice.
    const pageCount = Math.max(1, Math.ceil(filtered.length / 50));
    const currentPage = Math.min(displayPage, pageCount - 1);
    const displayed = filtered.slice(currentPage * 50, (currentPage + 1) * 50);
    useEffect(() => { setDisplayPage(0); }, [searchQuery, cutFilter, groupFilter, sequenceData.sequence, sequenceData.circular, catalog?.catalog_sha256, groupFilter]);

    const updateDigest = (next: string[]) => { setDigestEnzymes(next); setExcluded([]); onDigestSelectionChange(next); };
    const toggleDigest = (id: string) => updateDigest(digestEnzymes.includes(id) ? digestEnzymes.filter((entry) => entry !== id) : [...digestEnzymes, id]);
    const toggleMap = (id: string) => {
        const isSelected = selectedEnzymes.includes(id);
        const next = isSelected ? selectedEnzymes.filter((entry) => entry !== id) : [...selectedEnzymes, id];
        const nextManual = new Set(manualRef.current);
        if (isSelected) nextManual.delete(id);
        else nextManual.add(id);
        manualRef.current = nextManual;
        updateMapped(next);
        if (!selectedEnzymes.includes(id)) onMapVisibilityRequest?.();
    };
    const fullAnalysisRows = async (): Promise<EnzymeCutData[] | undefined> => {
        if (hasFullAnalysis || !onAnalyzeAll) return enzymeData;
        const batch = await onAnalyzeAll();
        if (batch?.complete === false) {
            throw new Error('The enzyme scan is incomplete. Retry Analyze full catalog before mapping a group; your existing map is unchanged.');
        }
        return batch ? buildEnzymeRows(recordsRef.current, indexRestrictionAnalysis(batch), selection, sequenceData) : undefined;
    };
    const triggerAnalyzeAll = () => {
        if (!onAnalyzeAll) return;
        setAnalyzeAllError(null);
        void Promise.resolve(onAnalyzeAll()).catch((err) => {
            setAnalyzeAllError(err instanceof Error ? err.message : 'Full catalog restriction analysis failed.');
        });
    };
    const requestCountAnalysis = () => {
        if (!hasFullAnalysis) triggerAnalyzeAll();
    };
    const toggleQuick = async (group: QuickMapGroup) => {
        if (pendingGroups.current.delete(group)) {
            setPendingMappingCount(pendingGroups.current.size);
            return;
        }
        const generation = mappingGeneration.current;
        const request = Symbol(group);
        const activate = !activeGroupsRef.current.has(group);
        if (activate) {
            if (group === 'type_iis') {
                setGroupFilter('golden_gate');
                setCutFilter('all');
                setSearchQuery('');
                setDisplayPage(0);
            }
            pendingGroups.current.set(group, request);
            setPendingMappingCount(pendingGroups.current.size);
            setMappingError(null);
            onMapVisibilityRequest?.();
        }
        try {
            const rows = activate ? await fullAnalysisRows() : enzymeData;
            if (generation !== mappingGeneration.current || (activate && pendingGroups.current.get(group) !== request)) return;
            if (!rows) {
                setMappingError('Enzyme mapping did not finish. Retry the mapping button.');
                return;
            }
            const next = toggleQuickMapGroupSelection({ selectedEnzymes: selectedEnzymesRef.current, activeGroups: activeGroupsRef.current }, manualRef.current, rows, group);
            updateGroups(next.activeGroups);
            updateMapped(next.selectedEnzymes);
        } catch (error) {
            if (generation === mappingGeneration.current) setMappingError(error instanceof Error ? error.message : 'Enzyme mapping is unavailable.');
        } finally {
            if (generation === mappingGeneration.current && pendingGroups.current.get(group) === request) {
                pendingGroups.current.delete(group);
                setPendingMappingCount(pendingGroups.current.size);
            }
        }
    };
    const mapFiltered = async () => {
        const generation = mappingGeneration.current;
        const request = Symbol('filtered');
        pendingGroups.current.set('filtered', request);
        setPendingMappingCount(pendingGroups.current.size);
        setMappingError(null);
        try {
            const rows = await fullAnalysisRows();
            if (generation !== mappingGeneration.current || pendingGroups.current.get('filtered') !== request) return;
            if (!rows) {
                setMappingError('Enzyme mapping did not finish. Retry the mapping button.');
                return;
            }
            const ids = filterEnzymeRows(rows, searchQuery, groupFilter, cutFilter)
                .filter(({ summary }) => summary && summary.recognition_site_count_definite + summary.recognition_site_count_possible > 0)
                .map(({ record }) => record.enzyme_id);
            manualRef.current = new Set([...manualRef.current, ...ids]);
            updateMapped(mergeMappedEnzymes(selectedEnzymesRef.current, ids));
            if (ids.length > 0) onMapVisibilityRequest?.();
        } catch (error) {
            if (generation === mappingGeneration.current) setMappingError(error instanceof Error ? error.message : 'Enzyme mapping is unavailable.');
        } finally {
            if (generation === mappingGeneration.current && pendingGroups.current.get('filtered') === request) {
                pendingGroups.current.delete('filtered');
                setPendingMappingCount(pendingGroups.current.size);
            }
        }
    };
    const clearMap = () => {
        cancelPendingMapping();
        manualRef.current = new Set();
        updateGroups(new Set());
        updateMapped([]);
    };

    const comparisonLanes = useMemo(
        () => (digestSimulation && digestSimulation.fragments.length > 0
            ? buildComparisonLanes(digestSimulation, digestEnzymes, analysis, sequenceData)
            : undefined),
        [analysis, digestEnzymes, digestSimulation, sequenceData],
    );

    const activeEndOpsFragment = useMemo(() => {
        if (!digestSimulation || digestSimulation.fragments.length === 0) return null;
        if (inspectedEndOpsState?.simulation === digestSimulation) {
            const match = digestSimulation.fragments.find((f) => f.fragment_index === inspectedEndOpsState.fragmentIndex);
            if (match) return match;
        }
        if (assemblyIndices.length > 0) {
            const firstSelected = digestSimulation.fragments.find((f) => f.fragment_index === assemblyIndices[0]);
            if (firstSelected) return firstSelected;
        }
        return [...digestSimulation.fragments].sort((a, b) => b.reference_span_bp - a.reference_span_bp)[0] ?? null;
    }, [assemblyIndices, digestSimulation, inspectedEndOpsState]);

    const selectedBandSummary = useMemo(() => {
        if (!activeEndOpsFragment) return undefined;
        const ends = digestFragmentEnds(activeEndOpsFragment);
        return `${shortEndBadge(ends.left_end)} / ${shortEndBadge(ends.right_end)}`;
    }, [activeEndOpsFragment]);

    useEffect(() => {
        const regions = digestSimulation?.fragments.flatMap((fragment, index) => fragment.source_segments.map(([start, end]) => ({ start, end, color: index % 2 ? '#34d399' : '#38bdf8', label: `Fragment ${fragment.fragment_index + 1} (${fragment.reference_span_bp} bp)` }))) ?? [];
        onHighlight(regions);
        return () => onHighlight([]);
    }, [digestSimulation, onHighlight]);

    return <div data-digest-layout={mobile ? 'mobile' : 'desktop'} data-digest-compact-landscape={mobile && compactLandscape ? 'true' : undefined} className={mobile ? 'digest-panel flex h-full min-h-0 flex-col overflow-hidden bg-slate-900 text-sm' : 'digest-panel space-y-4 p-3 text-sm'}>
        <div data-digest-scroll-region={mobile ? 'controls' : undefined} className={mobile ? 'min-h-0 flex-1 overflow-y-auto overscroll-contain' : 'contents'}>
        {!compactLandscape && <div className={mobile ? 'px-3 pt-3' : ''}><h4 className="font-semibold text-slate-200">Restriction Analysis</h4><p className="text-xs text-slate-500">Backend catalog and exact cleavage authority</p></div>}
        {(authorityError || digestError || analyzeAllError) && <div role="alert" className="mx-3 rounded border border-red-800 bg-red-900/40 p-2 text-red-200">{authorityError || digestError || analyzeAllError}</div>}
        {pendingMappingCount > 0 && <p role="status" className="px-3 text-xs text-cyan-200">Mapping selected enzyme groups…</p>}
        {mappingError && <p role="alert" className="px-3 text-xs text-red-200">{mappingError}</p>}
        {authorityLoading && <div className="px-3 text-xs text-slate-400">Analyzing requested enzymes; available results remain usable…</div>}
        <div className="flex flex-wrap items-center gap-2 px-3 text-xs">
            <button type="button" onClick={triggerAnalyzeAll} disabled={!onAnalyzeAll || !catalog || catalogRecords.length !== catalog.counts.total || authorityLoading} className="rounded border border-slate-600 px-2 py-1 disabled:opacity-40">Analyze full catalog</button>
            <span className="text-slate-400">Select enzymes for immediate analysis or run the full catalog explicitly.</span>
            <span className="text-slate-500">Supplier information: {productEvidence ? 'loaded separately' : 'unavailable'}</span>
            {analysis?.complete === false && <span className="text-amber-300">Partial scan: {analysis.analysis.enzyme_summaries.length}/{analysis.requested_enzyme_count} requested enzymes analyzed.</span>}
        </div>
        {analysis && <div data-restriction-counts="true" className="grid grid-cols-3 gap-2 px-3 text-xs text-slate-300">
            <p className="col-span-3 text-slate-400">Totals for the current list filters</p>
            <div><strong>{displayCounts.definite}</strong> definite {specialCasesVisible ? 'sequence-motif' : 'enzyme-site'} match{displayCounts.definite === 1 ? '' : 'es'} <span className="text-slate-500">across {displayCounts.enzymes} analyzed enzymes</span><div className="text-slate-500"><strong>{displayCounts.possible}</strong> possible match{displayCounts.possible === 1 ? '' : 'es'}</div></div>
            {specialCasesVisible ? <div className="col-span-2 text-amber-200">Sequence motifs only; no cuts on unmodified DNA.</div> : <><div><strong>{displayCounts.dsb}</strong> predicted DSB{displayCounts.dsb === 1 ? '' : 's'}</div><div><strong>{displayCounts.nicks}</strong> nicks</div></>}
        </div>}
        {analysis && <p className="px-3 text-xs text-slate-500">Each enzyme is counted separately. Shared motifs and context-dependent enzymes may overlap at one sequence position.</p>}

        <div data-digest-mobile-sticky-search={mobile ? 'true' : undefined} className="space-y-2 px-3">
            <button type="button" aria-pressed={specialCasesVisible} onClick={() => { setGroupFilter(specialCasesVisible ? 'all' : 'special'); setCutFilter('all'); setDisplayPage(0); }} className={`${mobile ? 'min-h-12 min-w-12' : ''} rounded border px-3 py-1 ${specialCasesVisible ? 'border-amber-400 bg-amber-900/40' : 'border-slate-600 bg-slate-800'}`}>Special cases</button>
            {specialCasesVisible && <p className="text-xs text-amber-200">These enzymes require modified cytosines. Sequence matches alone do not establish cleavage; substrate requirements differ by enzyme. Map them here to inspect sequence motifs.</p>}
            {groupFilter === 'golden_gate' && <p className="text-xs text-slate-400">Type IIS candidates with compatible cut geometry. Map actions add to the existing selection.</p>}
            <input value={searchQuery} onChange={(event) => setSearchQuery(event.target.value)} placeholder="Search enzyme or recognition site…" data-digest-mobile-touch-target={mobile ? 'true' : undefined} className={`w-full rounded-lg border border-slate-600 bg-slate-800 px-3 py-2 ${mobile ? 'min-h-12 min-w-12' : ''}`} />
            {!compactLandscape && <>{!specialCasesVisible && <div data-digest-mobile-filter-bar={mobile ? 'true' : undefined} className="flex gap-1 overflow-x-auto">{CUT_FILTERS.map(([value,label]) => <button key={value} onClick={() => { setCutFilter(value); if (value !== 'all') requestCountAnalysis(); }} className={`${mobile ? 'min-h-12 min-w-12' : ''} rounded border px-2 ${cutFilter === value ? 'bg-cyan-700' : 'bg-slate-800'}`}>{label}</button>)}</div>}{!specialCasesVisible && <div data-digest-mobile-filter-bar={mobile ? 'true' : undefined} className="flex gap-1 overflow-x-auto">{GROUP_FILTERS.map(([value,label]) => <button key={value} onClick={() => { setGroupFilter(value); if (value === 'nicking') requestCountAnalysis(); }} className={`${mobile ? 'min-h-12 min-w-12' : ''} rounded border px-2 ${groupFilter === value ? 'bg-cyan-700' : 'bg-slate-800'}`}>{label}</button>)}</div>}<div data-digest-bulk-map="true" className="flex gap-1 overflow-x-auto"><button disabled={hasFullAnalysis && filteredMapIds.length === 0} onClick={() => void mapFiltered()} className={`${mobile ? 'min-h-12 min-w-12' : ''} rounded border border-cyan-600 bg-cyan-950/50 px-2 disabled:opacity-40`}>Map filtered ({filteredMapIds.length})</button><button disabled={selectedEnzymes.length === 0 && pendingMappingCount === 0} onClick={clearMap} className={`${mobile ? 'min-h-12 min-w-12' : ''} rounded border px-2 disabled:opacity-40`}>Clear map ({selectedEnzymes.length})</button></div>{!specialCasesVisible && <div data-digest-quick-map="true" className="flex gap-1 overflow-x-auto">{QUICK.map(([value,label]) => <button key={value} aria-pressed={activeQuickMapGroups.has(value)} aria-busy={pendingGroups.current.has(value)} onClick={() => void toggleQuick(value)} className={`${mobile ? 'min-h-12 min-w-12' : ''} ${activeQuickMapGroups.has(value) ? 'border-cyan-400 bg-cyan-700' : 'border-slate-600 bg-slate-800'} rounded border px-2`}>{label}</button>)}</div>}</>}
        </div>
        {onGroupSameSiteLabelsChange && <label className={`flex items-center gap-2 px-3 text-xs text-slate-300 ${mobile ? 'min-h-12' : ''}`}
            title="Keep one label for matching cut positions, favoring the most specific recognition pattern. Hover over a + label for other matches, or uncheck to show every label.">
            <input type="checkbox" checked={groupSameSiteLabels} onChange={event => onGroupSameSiteLabelsChange(event.target.checked)} />
            One label per cut site
        </label>}
        <nav aria-label="Enzyme display pages" className="flex items-center justify-between gap-2 px-3">
            <button type="button" disabled={currentPage === 0} onClick={() => setDisplayPage(currentPage - 1)} className={`${mobile ? 'min-h-12 min-w-12' : ''} rounded border px-2 disabled:opacity-40`}>Previous enzymes</button>
            <span role="status" className="text-xs text-slate-400">{filtered.length === 0 ? '0 enzymes' : `${currentPage * 50 + 1}–${Math.min((currentPage + 1) * 50, filtered.length)} of ${filtered.length} enzymes`} · Page {currentPage + 1}/{pageCount}</span>
            <button type="button" disabled={currentPage + 1 === pageCount} onClick={() => setDisplayPage(currentPage + 1)} className={`${mobile ? 'min-h-12 min-w-12' : ''} rounded border px-2 disabled:opacity-40`}>Next enzymes</button>
        </nav>
        <div data-digest-scroll-region={mobile ? 'enzymes' : undefined} className={mobile ? 'space-y-2 p-3' : 'max-h-[42vh] space-y-2 overflow-y-auto'}>
            {displayed.map(({ record, summary }) => { const special = restrictionSpecialCase(record.enzyme_id); const digestable = record.analysis_capability === 'digest_simulation'; return <div key={record.enzyme_id} data-enzyme-name={record.enzyme_id} className="rounded border border-slate-700 bg-slate-800 p-2"><div className="flex justify-between gap-2"><div><strong>{record.canonical_name}</strong><div className="font-mono text-xs text-slate-400">{restrictionRecognitionSite(record)}</div>{special && <p className="max-w-lg text-xs text-amber-200">{special}</p>}{summary ? <div className="text-xs">{summary.recognition_site_count_definite} definite + {summary.recognition_site_count_possible} possible {special ? 'sequence motifs (not cuts)' : `· ${summary.double_strand_break_count} DSB · ${summary.nick_count} nick`}</div> : <div className="text-xs text-amber-300">{record.analysis_capability === 'recognition_only' ? 'geometry unavailable' : 'not yet analyzed'}</div>}{!digestable && summary && <span className="text-xs text-amber-300">{record.analysis_capability === 'nicking_analysis' ? 'map-only nickase' : 'geometry unavailable'}</span>}</div><div className="flex gap-1"><button onClick={() => toggleMap(record.enzyme_id)} data-digest-mobile-touch-target={mobile ? 'true' : undefined} className={`${mobile ? 'min-h-12 min-w-20' : ''} rounded border px-2 disabled:opacity-40`}>{selectedEnzymes.includes(record.enzyme_id) ? 'Unmap' : 'Map'}</button><button disabled={!digestable} onClick={() => toggleDigest(record.enzyme_id)} data-digest-mobile-touch-target={mobile ? 'true' : undefined} className={`${mobile ? 'min-h-12 min-w-20' : ''} rounded border px-2 disabled:opacity-40`}>{mobile ? (digestEnzymes.includes(record.enzyme_id) ? 'Remove' : 'Add') : 'Digest'}</button></div></div></div>; })}
        </div>
        {onReadEnzymeDetails && <div className="px-3">
            <button type="button" onClick={readDetails} disabled={selectedEnzymes.length + digestEnzymes.length === 0}>Read selected enzyme details</button>
            {visibleDetails?.error && <p role="alert">{visibleDetails.error}</p>}
            {visibleDetails?.records?.map(record => <details key={record.enzyme_id} data-enzyme-detail={record.enzyme_id}>
                <summary>{record.canonical_name} · {record.recognition.site_iupac} · {record.cleavage.status}</summary>
                <pre className="overflow-x-auto whitespace-pre-wrap text-xs">{JSON.stringify({ cleavage: record.cleavage, relationships: record.relationships, source: record.source, supplier_provenance: record.supplier_provenance }, null, 2)}</pre>
            </details>)}
        </div>}
        </div>
        <div data-digest-mobile-footer={mobile ? 'true' : undefined} data-digest-compact-landscape={mobile && compactLandscape ? 'true' : undefined} className={`${mobile ? 'max-h-[40%] shrink-0 overflow-y-auto overscroll-contain' : ''} border-t border-slate-700 bg-slate-950 p-3`}>
            <p className="mb-2 text-xs text-slate-300">Sequence-based cleavage geometry for fully double-stranded DNA. Methylation, buffer conditions and digestion efficiency are not modeled.</p>
            {substrateError && <p role="alert" className="mb-2 text-xs text-amber-200">{substrateError}</p>}
            {digestEnzymes.some(id => id === 'DpnI' || id === 'MalI') && <p className="mb-2 text-xs text-amber-200">DpnI/MalI require methylated adenine at GATC. Ordinary unmethylated PCR products are not substrates.</p>}
            <div className="mb-2 flex gap-1 overflow-x-auto">{digestEnzymes.map((id) => <button key={id} onClick={() => toggleDigest(id)} className="rounded border border-amber-500 px-2">{id} ×</button>)}</div>
            {digestEnzymes.some(id => restrictionSpecialCase(id)) && <p className="mb-2 text-xs text-amber-200">Special-case simulation shows motif-based geometry, not cleavage of unmodified DNA.</p>}
            <button onClick={() => runDigest(excluded)} disabled={digestLoading || digestEnzymes.length === 0 || Boolean(substrateError)} data-digest-mobile-run={mobile ? 'true' : undefined} data-digest-mobile-touch-target={mobile ? 'true' : undefined} className={`w-full rounded bg-cyan-600 py-2 disabled:bg-slate-600 ${mobile ? 'min-h-12 min-w-12' : ''}`}>{digestLoading ? 'Digesting…' : `Run Digest (${digestEnzymes.length} enzyme${digestEnzymes.length === 1 ? '' : 's'})`}</button>
            {digestSimulation?.source?.kind === 'molecular_revision' && <div>
                <button type="button" onClick={saveDigest} disabled={currentSave?.pending || !!currentSave?.saved} className="rounded border px-3 py-2 disabled:opacity-40">{currentSave?.pending ? 'Saving…' : 'Save digest & fragments'}</button>
                {onUseInAssembly && <div className="mt-2 space-y-1 text-xs"><p>Select physical fragments for Assembly (order can be edited there):</p>{digestSimulation.fragments.map(f => <label key={f.fragment_index} className="flex items-center gap-2"><input type="checkbox" aria-label={`Use digest fragment ${f.fragment_index + 1}`} checked={assemblyIndices.includes(f.fragment_index)} onChange={e => setAssemblySelection({simulation:digestSimulation,indices:e.target.checked ? [...assemblyIndices,f.fragment_index] : assemblyIndices.filter(i => i !== f.fragment_index)})}/>#{f.fragment_index + 1}: {f.top_strand_sequence.length} bp</label>)}<button className="mt-1 rounded border px-2 py-1 disabled:opacity-40" disabled={!assemblyIndices.length} onClick={() => onUseInAssembly(digestFragmentsForAssembly(digestSimulation,assemblyIndices,sequenceId,sequenceData.name,currentSave?.saved))}>Use selected fragments in assembly</button></div>}
                {currentSave?.saved && <button type="button" className="ml-2 underline" aria-expanded={savedOpen} onClick={() => setSavedOpen(open => !open)}>Open saved digest</button>}
                {currentSave?.saved && savedOpen && <div data-saved-digest-fragments="true" className="mt-2 space-y-1 rounded border border-slate-700 p-2 text-xs">{currentSave.saved.outputs.map(output => <div key={output.output_edge_id} data-saved-digest-fragment={output.fragment_index} className="flex items-center justify-between gap-2"><span>#{output.fragment_index + 1} · {output.name} · {output.content_length} bp · {output.topology}</span>{onUseInAssembly && <button type="button" className="rounded border px-2" onClick={() => onUseInAssembly(digestFragmentsForAssembly(digestSimulation, [output.fragment_index], sequenceId, sequenceData.name, currentSave.saved))}>Use in assembly</button>}</div>)}</div>}
                {currentSave?.error && <p role="alert">{currentSave.error}</p>}
            </div>}
            {digestSimulation && cleavageSites.length > 0 && <div data-digest-sites="true" className="mt-2 space-y-1 rounded border border-slate-700 p-2 text-xs">
                <div className="text-slate-300">Cleavage sites (uncheck to leave a site uncut):</div>
                {cleavageSites.map(c => <label key={c.contributor_group_id} className="flex items-center gap-2"><input type="checkbox" aria-label={`Cut site ${c.contributor_group_id}`} checked={!excluded.includes(c.contributor_group_id)} onChange={e => setExcluded(e.target.checked ? excluded.filter(id => id !== c.contributor_group_id) : [...excluded, c.contributor_group_id])} />{c.contributing_enzyme_ids.join('/')} · cut after bp {c.top_boundary}</label>)}
                <button type="button" disabled={digestLoading || JSON.stringify([...excluded].sort()) === JSON.stringify([...appliedExcluded].sort())} onClick={() => runDigest(excluded)} className="rounded border px-2 py-1 disabled:opacity-40">Re-digest with selected sites</button>
            </div>}
            {digestSimulation?.not_cuttable?.map(site => <p key={`${site.enzyme_id}:${site.site_start}`} className="mt-1 text-xs text-amber-200">{site.enzyme_id} site at {site.site_start + 1}: not cuttable on this fragment</p>)}
            {digestSimulation && (
                <div className={!mobile ? 'mt-3 grid items-start gap-3 @3xl:grid-cols-[minmax(0,1fr)_minmax(380px,520px)]' : 'mt-2'}>
                    <div data-digest-mobile-result={mobile ? 'true' : undefined} className="space-y-1.5 rounded border border-cyan-700 p-2">
                        <div>{digestSimulation.fragments.length} predicted sequence fragments</div>
                        {[...(digestSimulation.warnings ?? []), ...(digestSimulation.limitations ?? [])].map(note => <p key={note} className="text-amber-200">{note}</p>)}
                        {digestSimulation.fragments.map((fragment) => {
                            const isInspected = activeEndOpsFragment?.fragment_index === fragment.fragment_index;
                            return (
                                <div
                                    key={fragment.fragment_index}
                                    data-fragment-index={fragment.fragment_index}
                                    onClick={() => setInspectedEndOpsState({ simulation: digestSimulation, fragmentIndex: fragment.fragment_index })}
                                    className={`cursor-pointer rounded border p-2 text-xs transition-colors ${isInspected
                                        ? 'border-amber-500/60 bg-slate-800/95'
                                        : 'border-transparent bg-slate-800 hover:border-slate-600'
                                    }`}
                                >
                                    <strong>#{fragment.fragment_index + 1} · {fragment.reference_span_bp} bp</strong>
                                    <div>Left: {endLabel(fragment.left_end)}</div>
                                    <div>Right: {endLabel(fragment.right_end)}</div>
                                </div>
                            );
                        })}
                    </div>
                    {!mobile && digestSimulation.fragments.length > 0 && (
                        <div className="space-y-3">
                            <VirtualGelCanvas
                                fragments={digestSimulation.fragments.map((f) => ({
                                    fragmentIndex: f.fragment_index,
                                    lengthBp: f.reference_span_bp,
                                }))}
                                comparisonLanes={comparisonLanes}
                                sampleLabel={digestEnzymes.join('+') || sequenceData.name}
                                selectedFragmentIndices={assemblyIndices}
                                selectedBandSummary={selectedBandSummary}
                                onToggleFragment={(idx) => {
                                    setInspectedEndOpsState({ simulation: digestSimulation, fragmentIndex: idx });
                                    setAssemblySelection({
                                        simulation: digestSimulation,
                                        indices: assemblyIndices.includes(idx)
                                            ? assemblyIndices.filter((i) => i !== idx)
                                            : [...assemblyIndices, idx],
                                    });
                                }}
                            />
                            {activeEndOpsFragment && (
                                <DigestEndOperationsCard
                                    simulation={digestSimulation}
                                    fragment={activeEndOpsFragment}
                                    sequenceId={sequenceId}
                                    sequenceName={sequenceData.name}
                                    savedDigest={currentSave?.saved}
                                    onSelectFragment={(idx) => setInspectedEndOpsState({ simulation: digestSimulation, fragmentIndex: idx })}
                                    onUseInAssembly={onUseInAssembly}
                                />
                            )}
                        </div>
                    )}
                </div>
            )}
        </div>
    </div>;
}
