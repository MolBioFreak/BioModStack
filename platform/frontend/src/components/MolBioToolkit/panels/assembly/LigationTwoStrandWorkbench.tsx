import { useMemo, useState } from 'react';
import type {
    AssemblyFragmentEnd,
    AssemblyFragmentInput,
    AssemblyOperationResponse,
    EndOperationName,
    FivePrimePhosphate,
} from '../../../../lib/api';

export interface LigationWorkbenchJunctionSite {
    left_fragment_id?: string;
    right_fragment_id?: string;
    between?: string;
    regenerated?: string[];
    destroyed?: string[];
    note?: string;
}

export interface LigationTwoStrandWorkbenchProps {
    fragments: AssemblyFragmentInput[];
    circular: boolean;
    assemblyResult?: AssemblyOperationResponse | null;
    junctionSites?: LigationWorkbenchJunctionSite[];
    headerBadge?: string;
    title?: string;
    onApplyEndOperation?: (
        fragment: AssemblyFragmentInput,
        operation: EndOperationName,
        end: 'left' | 'right' | 'both',
    ) => Promise<string[] | void> | void;
    onKeepSticky?: (fragment: AssemblyFragmentInput) => void;
    onLoadResult?: () => void;
    readOnly?: boolean;
}

const COMPLEMENT_MAP: Record<string, string> = {
    A: 'T', T: 'A', C: 'G', G: 'C',
    R: 'Y', Y: 'R', S: 'S', W: 'W',
    K: 'M', M: 'K', B: 'V', V: 'B',
    D: 'H', H: 'D', N: 'N',
};

function complement(seq: string): string {
    return seq
        .toUpperCase()
        .split('')
        .map((base) => COMPLEMENT_MAP[base] ?? base)
        .join('');
}

function reverseComplement(seq: string): string {
    return complement(seq).split('').reverse().join('');
}

interface OrientedDisplayFragment {
    id: string;
    name: string;
    sequence: string;
    leftEnd: AssemblyFragmentEnd | null | undefined;
    rightEnd: AssemblyFragmentEnd | null | undefined;
    leftEnzymes: string[];
    rightEnzymes: string[];
}

function orientFragmentForDisplay(fragment: AssemblyFragmentInput): OrientedDisplayFragment {
    const cleanSeq = (fragment.sequence || '').toUpperCase().replace(/[^A-Z]/g, '');
    const endEnzymes = (fragment.metadata as { end_enzymes?: { left?: string[]; right?: string[] } } | null | undefined)?.end_enzymes;
    if (fragment.orientation === 'reverse') {
        return {
            id: fragment.id,
            name: fragment.name,
            sequence: reverseComplement(cleanSeq),
            leftEnd: fragment.right_end,
            rightEnd: fragment.left_end,
            leftEnzymes: endEnzymes?.right ?? [],
            rightEnzymes: endEnzymes?.left ?? [],
        };
    }
    return {
        id: fragment.id,
        name: fragment.name,
        sequence: cleanSeq,
        leftEnd: fragment.left_end,
        rightEnd: fragment.right_end,
        leftEnzymes: endEnzymes?.left ?? [],
        rightEnzymes: endEnzymes?.right ?? [],
    };
}

type SealedVerdict = 'both' | 'one_strand' | 'none' | 'unknown';

function deriveJunctionSeal(
    leftEnd: AssemblyFragmentEnd | null | undefined,
    rightEnd: AssemblyFragmentEnd | null | undefined,
): SealedVerdict {
    const leftP: FivePrimePhosphate = leftEnd?.five_prime_phosphate ?? 'unknown';
    const rightP: FivePrimePhosphate = rightEnd?.five_prime_phosphate ?? 'unknown';
    if (leftP === 'unknown' || rightP === 'unknown') return 'unknown';
    const count = (leftP === 'phosphorylated' ? 1 : 0) + (rightP === 'phosphorylated' ? 1 : 0);
    return count === 2 ? 'both' : count === 1 ? 'one_strand' : 'none';
}

function sealBadgeMeta(sealed: SealedVerdict): { label: string; className: string } {
    if (sealed === 'both') {
        return {
            label: 'Both strands sealed',
            className: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300',
        };
    }
    if (sealed === 'one_strand') {
        return {
            label: 'One Strand Sealed (Nicked)',
            className: 'border-amber-500/40 bg-amber-500/15 text-amber-300',
        };
    }
    return {
        label: 'Unsealed',
        className: sealed === 'none'
            ? 'border-rose-500/40 bg-rose-500/15 text-rose-300'
            : 'border-slate-600/60 bg-slate-700/40 text-slate-300',
    };
}

function PhosphateBadge({ state }: { state: FivePrimePhosphate }) {
    if (state === 'phosphorylated') {
        return (
            <span
                data-phosphate-badge="5p"
                className="inline-flex items-center rounded border border-emerald-500 bg-emerald-500/20 px-1.5 py-px text-[10px] font-bold text-emerald-300"
            >
                5&prime;-P
            </span>
        );
    }
    if (state === 'unphosphorylated') {
        return (
            <span
                data-phosphate-badge="5oh"
                className="inline-flex items-center rounded border border-amber-500 bg-amber-500/20 px-1.5 py-px text-[10px] font-bold text-amber-300"
            >
                5&prime;-OH
            </span>
        );
    }
    return (
        <span
            data-phosphate-badge="unknown"
            title="5'-phosphate state unspecified"
            className="inline-flex items-center rounded border border-amber-500/60 bg-amber-500/10 px-1.5 py-px text-[10px] font-bold text-amber-200/80"
        >
            5&prime;-OH?
        </span>
    );
}

function strandStatusTag(state: FivePrimePhosphate): { label: string; className: string } {
    if (state === 'phosphorylated') {
        return { label: '← Sealed', className: 'text-emerald-300' };
    }
    if (state === 'unphosphorylated') {
        return { label: '← Nick (5\'-OH)', className: 'text-amber-300' };
    }
    return { label: '← Unspecified', className: 'text-slate-400' };
}

interface BuiltJunction {
    key: string;
    index: number;
    leftName: string;
    rightName: string;
    leftEnzymeLabel: string;
    rightEnzymeLabel: string;
    endKind: 'sticky_5' | 'sticky_3' | 'blunt';
    overhang: string;
    leftTopFlank: string;
    rightTopFlank: string;
    topPhosphate: FivePrimePhosphate;
    bottomPhosphate: FivePrimePhosphate;
    sealed: SealedVerdict;
    siteNote?: string;
    notes: string[];
}

function sliceJunctionFlanks(
    leftSeq: string,
    rightSeq: string,
    endKind: 'sticky_5' | 'sticky_3' | 'blunt',
    overhang: string,
    junctionSeq?: string,
): { leftTopFlank: string; rightTopFlank: string; overhangDisplay: string } {
    const cleanOh = overhang.toUpperCase().replace(/[^A-Z]/g, '');
    const k = cleanOh.length;
    const flankLen = 8;

    let leftFull = leftSeq;
    let rightFull = rightSeq;
    if ((!leftFull || !rightFull) && junctionSeq) {
        const mid = Math.floor(junctionSeq.length / 2);
        leftFull = leftFull || junctionSeq.slice(0, mid);
        rightFull = rightFull || junctionSeq.slice(mid);
    }

    if (endKind === 'sticky_5' && k > 0) {
        const rightBody = rightFull.startsWith(cleanOh) ? rightFull.slice(k) : rightFull;
        const leftBody = leftFull.endsWith(cleanOh) && leftFull.length > k ? leftFull.slice(0, -k) : leftFull;
        return {
            leftTopFlank: leftBody.slice(-flankLen) || 'NNNNNN',
            rightTopFlank: rightBody.slice(0, flankLen) || 'NNNNNN',
            overhangDisplay: cleanOh,
        };
    }
    if (endKind === 'sticky_3' && k > 0) {
        const leftBody = leftFull.endsWith(cleanOh) ? leftFull.slice(0, -k) : leftFull;
        const rightBody = rightFull.startsWith(cleanOh) && rightFull.length > k ? rightFull.slice(k) : rightFull;
        return {
            leftTopFlank: leftBody.slice(-flankLen) || 'NNNNNN',
            rightTopFlank: rightBody.slice(0, flankLen) || 'NNNNNN',
            overhangDisplay: cleanOh,
        };
    }
    return {
        leftTopFlank: leftFull.slice(-flankLen) || 'NNNNNN',
        rightTopFlank: rightFull.slice(0, flankLen) || 'NNNNNN',
        overhangDisplay: '',
    };
}

function endSummaryText(end: AssemblyFragmentEnd | null | undefined): string {
    if (!end || end.type === 'blunt') return 'Blunt';
    const prefix = end.type === 'sticky_5' ? "5'" : "3'";
    return end.overhang ? `${prefix} ${end.overhang}` : `${prefix} sticky`;
}

function hasStickyEnds(fragment: AssemblyFragmentInput): boolean {
    return (fragment.left_end?.type && fragment.left_end.type !== 'blunt')
        || (fragment.right_end?.type && fragment.right_end.type !== 'blunt')
        ? true
        : false;
}

function targetEndsMatchPhosphate(
    fragment: AssemblyFragmentInput,
    targetEnd: 'left' | 'right' | 'both',
    expected: FivePrimePhosphate,
): boolean {
    const ends = targetEnd === 'left'
        ? [fragment.left_end]
        : targetEnd === 'right'
            ? [fragment.right_end]
            : [fragment.left_end, fragment.right_end];
    return ends.every((end) => end?.five_prime_phosphate === expected);
}

const QUICK_END_OPS: Array<{
    operation: EndOperationName;
    label: string;
    tone: 'default' | 'warn' | 'phos';
}> = [
    { operation: 'fill_in', label: 'Fill-in (Klenow)', tone: 'default' },
    { operation: 'remove_3_overhang', label: "3'→5' Exo", tone: 'default' },
    { operation: 'remove_5_overhang_nuclease', label: 'ss-Nuclease', tone: 'default' },
    { operation: 'dephosphorylate', label: 'Dephos (rSAP)', tone: 'warn' },
    { operation: 'phosphorylate', label: 'Phosphorylate (T4 PNK)', tone: 'phos' },
];

export function LigationTwoStrandWorkbench({
    fragments,
    circular,
    assemblyResult,
    junctionSites,
    headerBadge,
    title = '2-Strand Junction Sealing & Physical End Workbench',
    onApplyEndOperation,
    onKeepSticky,
    onLoadResult,
    readOnly = false,
}: LigationTwoStrandWorkbenchProps) {
    const [targetEnd, setTargetEnd] = useState<'both' | 'left' | 'right'>('both');
    const [pendingKey, setPendingKey] = useState<string | null>(null);
    const [feedbackByFragment, setFeedbackByFragment] = useState<Record<string, { notes?: string[]; error?: string }>>({});

    const orientedById = useMemo(() => {
        const map = new Map<string, OrientedDisplayFragment>();
        for (const fragment of fragments) {
            map.set(fragment.id, orientFragmentForDisplay(fragment));
        }
        return map;
    }, [fragments]);

    const orientedList = useMemo(() => fragments.map(orientFragmentForDisplay), [fragments]);

    const builtJunctions = useMemo<BuiltJunction[]>(() => {
        const resultSites = assemblyResult?.junction_sites ?? junctionSites ?? [];
        if (assemblyResult?.product.junctions?.length) {
            return assemblyResult.product.junctions.map((junction, index) => {
                const leftFrag = orientedById.get(junction.left_fragment_id);
                const rightFrag = orientedById.get(junction.right_fragment_id);
                const endType = (junction.left_end_type || leftFrag?.rightEnd?.type || rightFrag?.leftEnd?.type || 'blunt') as 'sticky_5' | 'sticky_3' | 'blunt';
                const overhang = junction.overhang_sequence || leftFrag?.rightEnd?.overhang || rightFrag?.leftEnd?.overhang || '';
                const flanks = sliceJunctionFlanks(
                    leftFrag?.sequence ?? '',
                    rightFrag?.sequence ?? '',
                    endType,
                    overhang,
                    junction.junction_sequence,
                );
                // Top strand 5' terminus comes from right fragment's left end; bottom strand 5' terminus comes from left fragment's right end.
                const topPhosphate: FivePrimePhosphate = rightFrag?.leftEnd?.five_prime_phosphate ?? 'unknown';
                const bottomPhosphate: FivePrimePhosphate = leftFrag?.rightEnd?.five_prime_phosphate ?? 'unknown';
                const sealed: SealedVerdict = junction.sealed ?? deriveJunctionSeal(leftFrag?.rightEnd, rightFrag?.leftEnd);
                const matchedSite = resultSites.find((site) => (
                    (site.left_fragment_id === junction.left_fragment_id && site.right_fragment_id === junction.right_fragment_id)
                )) ?? resultSites[index];
                const leftEnz = leftFrag?.rightEnzymes?.length ? ` (${leftFrag.rightEnzymes.join('/')})` : '';
                const rightEnz = rightFrag?.leftEnzymes?.length ? ` (${rightFrag.leftEnzymes.join('/')})` : '';
                return {
                    key: `${junction.left_fragment_id}:${junction.right_fragment_id}:${index}`,
                    index,
                    leftName: junction.left_fragment_name,
                    rightName: junction.right_fragment_name,
                    leftEnzymeLabel: leftEnz,
                    rightEnzymeLabel: rightEnz,
                    endKind: endType === 'sticky_5' || endType === 'sticky_3' ? endType : 'blunt',
                    overhang: flanks.overhangDisplay,
                    leftTopFlank: flanks.leftTopFlank,
                    rightTopFlank: flanks.rightTopFlank,
                    topPhosphate,
                    bottomPhosphate,
                    sealed,
                    siteNote: matchedSite?.note,
                    notes: junction.notes ?? [],
                };
            });
        }

        if (orientedList.length === 0) return [];
        const pairs: Array<[OrientedDisplayFragment, OrientedDisplayFragment]> = [];
        for (let i = 0; i < orientedList.length - 1; i += 1) {
            pairs.push([orientedList[i], orientedList[i + 1]]);
        }
        if (circular && orientedList.length >= 1) {
            pairs.push([orientedList[orientedList.length - 1], orientedList[0]]);
        }

        return pairs.map(([leftFrag, rightFrag], index) => {
            const rawType = leftFrag.rightEnd?.type || rightFrag.leftEnd?.type || 'blunt';
            const endKind: 'sticky_5' | 'sticky_3' | 'blunt' = rawType === 'sticky_5' || rawType === 'sticky_3' ? rawType : 'blunt';
            const overhang = leftFrag.rightEnd?.overhang || rightFrag.leftEnd?.overhang || '';
            const flanks = sliceJunctionFlanks(leftFrag.sequence, rightFrag.sequence, endKind, overhang);
            const topPhosphate: FivePrimePhosphate = rightFrag.leftEnd?.five_prime_phosphate ?? 'unknown';
            const bottomPhosphate: FivePrimePhosphate = leftFrag.rightEnd?.five_prime_phosphate ?? 'unknown';
            const sealed = deriveJunctionSeal(leftFrag.rightEnd, rightFrag.leftEnd);
            const matchedSite = resultSites[index];
            const leftEnz = leftFrag.rightEnzymes.length ? ` (${leftFrag.rightEnzymes.join('/')})` : '';
            const rightEnz = rightFrag.leftEnzymes.length ? ` (${rightFrag.leftEnzymes.join('/')})` : '';
            return {
                key: `${leftFrag.id}:${rightFrag.id}:${index}`,
                index,
                leftName: leftFrag.name,
                rightName: rightFrag.name,
                leftEnzymeLabel: leftEnz,
                rightEnzymeLabel: rightEnz,
                endKind,
                overhang: flanks.overhangDisplay,
                leftTopFlank: flanks.leftTopFlank,
                rightTopFlank: flanks.rightTopFlank,
                topPhosphate,
                bottomPhosphate,
                sealed,
                siteNote: matchedSite?.note,
                notes: [],
            };
        });
    }, [assemblyResult, junctionSites, circular, orientedById, orientedList]);

    const summarySealBadge = useMemo(() => {
        if (headerBadge) {
            return { label: headerBadge, className: 'border-amber-500/40 bg-amber-500/15 text-amber-200' };
        }
        if (builtJunctions.length === 0) {
            return { label: 'Awaiting fragments', className: 'border-slate-600/60 bg-slate-800/70 text-slate-300' };
        }
        if (builtJunctions.every((junction) => junction.sealed === 'both')) {
            return { label: 'All junctions sealed', className: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300' };
        }
        if (builtJunctions.some((junction) => junction.sealed === 'none')) {
            return { label: 'Unsealed junction(s)', className: 'border-rose-500/40 bg-rose-500/15 text-rose-300' };
        }
        if (builtJunctions.some((junction) => junction.sealed === 'one_strand')) {
            return { label: 'Nicked (One Strand Sealed)', className: 'border-amber-500/40 bg-amber-500/15 text-amber-300' };
        }
        return { label: '5\'-P chemistry unspecified', className: 'border-slate-600/60 bg-slate-800/70 text-slate-300' };
    }, [builtJunctions, headerBadge]);

    const sealCheckText = useMemo(() => {
        if (builtJunctions.length === 0) {
            return 'Add two or more fragments (or one circularizing fragment) to inspect explicit 2-strand overhangs and 5\'-phosphate sealing.';
        }
        if (builtJunctions.every((junction) => junction.sealed === 'both')) {
            return 'Both strands carry 5\'-phosphates across every junction and seal completely in vitro during T4 DNA ligation.';
        }
        if (builtJunctions.some((junction) => junction.sealed === 'none')) {
            return 'At least one junction lacks 5\'-phosphates on both strands (unsealed). Phosphorylate with T4 PNK on the insert or vector before ligation.';
        }
        if (builtJunctions.some((junction) => junction.sealed === 'one_strand')) {
            return 'Dephosphorylating the vector prevents self-ligation; each nicked junction seals on one strand in vitro and resolves in E. coli after transformation.';
        }
        return '5\'-phosphate states are not yet established on one or more ends. Apply Dephos (rSAP) or Phosphorylate (T4 PNK) to evaluate exact 2-strand sealing.';
    }, [builtJunctions]);

    const handleQuickOp = async (fragment: AssemblyFragmentInput, operation: EndOperationName) => {
        if (!onApplyEndOperation) return;
        const opKey = `${fragment.id}:${operation}`;
        setPendingKey(opKey);
        setFeedbackByFragment((current) => ({ ...current, [fragment.id]: {} }));
        try {
            const notes = await onApplyEndOperation(fragment, operation, targetEnd);
            if (Array.isArray(notes) && notes.length > 0) {
                setFeedbackByFragment((current) => ({ ...current, [fragment.id]: { notes } }));
            }
        } catch (error: unknown) {
            const err = error as { response?: { data?: { detail?: unknown } }; message?: string };
            const detail = typeof err?.response?.data?.detail === 'string'
                ? err.response.data.detail
                : err?.message || 'End operation failed';
            setFeedbackByFragment((current) => ({ ...current, [fragment.id]: { error: detail } }));
        } finally {
            setPendingKey(null);
        }
    };

    return (
        <section
            data-ligation-workbench="true"
            aria-label="2-strand junction sealing and physical end workbench"
            className="flex min-w-0 flex-col gap-3 rounded-xl border border-slate-700 bg-slate-900 p-4 shadow-sm"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h5 className="text-[11px] font-bold uppercase tracking-[0.06em] text-slate-400">
                    {title}
                </h5>
                <span className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${summarySealBadge.className}`}>
                    {summarySealBadge.label}
                </span>
            </div>

            {/* EXPLICIT 2-STRAND JUNCTION VIEW */}
            <div className="space-y-3 rounded-xl border border-slate-700 bg-slate-950 p-3.5">
                {builtJunctions.length === 0 ? (
                    <div className="rounded-lg border border-dashed border-slate-700 bg-slate-950 px-3 py-4 text-xs text-slate-400">
                        No ligation junctions configured yet. Add fragments or run Suggest plan to inspect 2-strand sealing.
                    </div>
                ) : (
                    builtJunctions.map((junction) => {
                        const verdict = sealBadgeMeta(junction.sealed);
                        const topTag = strandStatusTag(junction.topPhosphate);
                        const bottomTag = strandStatusTag(junction.bottomPhosphate);
                        const leftBottomFlank = complement(junction.leftTopFlank);
                        const rightBottomFlank = complement(junction.rightTopFlank);
                        const bottomOverhang = complement(junction.overhang);

                        return (
                            <div key={junction.key} data-ligation-junction={junction.index + 1} className="space-y-2">
                                <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                                    <strong className="min-w-0 break-words font-semibold text-slate-100">
                                        Junction {junction.index + 1}: {junction.leftName} Right{junction.leftEnzymeLabel} → {junction.rightName} Left{junction.rightEnzymeLabel}
                                    </strong>
                                    <span
                                        data-ligation-verdict={junction.sealed}
                                        className={`inline-flex shrink-0 items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${verdict.className}`}
                                    >
                                        {verdict.label}
                                    </span>
                                </div>

                                <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950 px-3 py-2.5 font-mono text-xs leading-7">
                                    {/* Top strand 5' -> 3' */}
                                    <div className="flex flex-wrap items-center gap-x-1 whitespace-nowrap">
                                        <span className="text-slate-400">5&prime;-...{junction.leftTopFlank}</span>
                                        {junction.endKind === 'sticky_3' && junction.overhang && (
                                            <span className="rounded bg-teal-500/20 px-1 font-bold text-cyan-300">
                                                {junction.overhang}
                                            </span>
                                        )}
                                        <PhosphateBadge state={junction.topPhosphate} />
                                        {junction.endKind === 'sticky_5' && junction.overhang && (
                                            <span className="rounded bg-teal-500/20 px-1 font-bold text-cyan-300">
                                                {junction.overhang}
                                            </span>
                                        )}
                                        <span className="text-slate-100">{junction.rightTopFlank}...-3&prime;</span>
                                        <span className={`ml-2 text-[11px] font-sans font-medium ${topTag.className}`}>
                                            {topTag.label}
                                        </span>
                                    </div>

                                    {/* Bottom strand 3' <- 5' */}
                                    <div className="flex flex-wrap items-center gap-x-1 whitespace-nowrap">
                                        <span className="text-slate-400">3&prime;-...{leftBottomFlank}</span>
                                        {junction.endKind === 'sticky_5' && bottomOverhang && (
                                            <span className="rounded bg-teal-500/20 px-1 font-bold text-cyan-300">
                                                {bottomOverhang}
                                            </span>
                                        )}
                                        <PhosphateBadge state={junction.bottomPhosphate} />
                                        {junction.endKind === 'sticky_3' && bottomOverhang && (
                                            <span className="rounded bg-teal-500/20 px-1 font-bold text-cyan-300">
                                                {bottomOverhang}
                                            </span>
                                        )}
                                        <span className="text-slate-100">{rightBottomFlank}...-5&prime;</span>
                                        <span className={`ml-2 text-[11px] font-sans font-medium ${bottomTag.className}`}>
                                            {bottomTag.label}
                                        </span>
                                    </div>
                                </div>

                                {junction.siteNote && (
                                    <div className="text-[11px] text-cyan-200/80">{junction.siteNote}</div>
                                )}
                            </div>
                        );
                    })
                )}
            </div>

            {/* PER-FRAGMENT PHYSICAL END OPERATION PILLS */}
            {fragments.length > 0 && (
                <div className="space-y-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-[11px] font-bold uppercase tracking-[0.06em] text-slate-400">
                            Physical End Operations
                        </span>
                        {!readOnly && onApplyEndOperation && (
                            <div className="inline-flex items-center gap-1 rounded-md border border-slate-700 bg-slate-950 p-0.5 text-[11px]">
                                {([['both', 'Both ends'], ['left', 'Left'], ['right', 'Right']] as const).map(([value, label]) => (
                                    <button
                                        key={value}
                                        type="button"
                                        aria-pressed={targetEnd === value}
                                        onClick={() => setTargetEnd(value)}
                                        className={`rounded px-2 py-0.5 font-medium transition-colors ${
                                            targetEnd === value
                                                ? 'bg-blue-600/30 text-blue-200'
                                                : 'text-slate-400 hover:text-slate-200'
                                        }`}
                                    >
                                        {label}
                                    </button>
                                ))}
                            </div>
                        )}
                    </div>

                    <div className="grid grid-cols-1 gap-2.5 @xl:grid-cols-2">
                        {fragments.map((fragment, index) => {
                            const isSticky = hasStickyEnds(fragment);
                            const isDephos = targetEndsMatchPhosphate(fragment, targetEnd, 'unphosphorylated');
                            const isPhos = targetEndsMatchPhosphate(fragment, targetEnd, 'phosphorylated');
                            const feedback = feedbackByFragment[fragment.id];
                            const fragmentBusy = pendingKey !== null && pendingKey.startsWith(`${fragment.id}:`);

                            return (
                                <div
                                    key={fragment.id}
                                    data-ligation-fragment-card={fragment.id}
                                    className="flex min-w-0 flex-col gap-2 rounded-lg border border-slate-700 bg-slate-950 p-3"
                                >
                                    <div className="flex items-center justify-between gap-2 text-xs">
                                        <strong className="truncate font-semibold text-slate-100" title={fragment.name}>
                                            Fragment {index + 1}: {fragment.name}
                                        </strong>
                                        <span className="shrink-0 font-mono text-[11px] text-slate-400">
                                            {fragment.sequence.length.toLocaleString()} bp
                                        </span>
                                    </div>

                                    <div className="text-[11px] text-slate-400">
                                        L: <span className="font-mono text-cyan-300">{endSummaryText(fragment.left_end)}</span>
                                        {' · '}
                                        R: <span className="font-mono text-cyan-300">{endSummaryText(fragment.right_end)}</span>
                                    </div>

                                    <div className="flex flex-wrap gap-1.5">
                                        <button
                                            type="button"
                                            disabled={readOnly || fragmentBusy}
                                            onClick={() => onKeepSticky?.(fragment)}
                                            className={`rounded-md border px-2 py-1 text-[11px] font-semibold transition-colors disabled:opacity-50 ${
                                                isSticky
                                                    ? 'border-blue-400/70 bg-blue-600/25 text-blue-200'
                                                    : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:border-slate-500'
                                            }`}
                                        >
                                            Keep Sticky{isSticky ? ' ✓' : ''}
                                        </button>

                                        {QUICK_END_OPS.map(({ operation, label, tone }) => {
                                            const isThisPending = pendingKey === `${fragment.id}:${operation}`;
                                            const active = (operation === 'dephosphorylate' && isDephos)
                                                || (operation === 'phosphorylate' && isPhos);
                                            const style = active && tone === 'warn'
                                                ? 'border-amber-500/70 bg-amber-500/20 text-amber-200'
                                                : active && tone === 'phos'
                                                    ? 'border-emerald-500/70 bg-emerald-500/20 text-emerald-200'
                                                    : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:border-blue-400/60 hover:text-slate-100';

                                            return (
                                                <button
                                                    key={operation}
                                                    type="button"
                                                    disabled={readOnly || !onApplyEndOperation || fragmentBusy}
                                                    onClick={() => void handleQuickOp(fragment, operation)}
                                                    className={`rounded-md border px-2 py-1 text-[11px] font-semibold transition-colors disabled:opacity-45 ${style}`}
                                                >
                                                    {isThisPending ? `${label}…` : `${label}${active ? ' ✓' : ''}`}
                                                </button>
                                            );
                                        })}
                                    </div>

                                    {feedback?.notes && feedback.notes.length > 0 && (
                                        <div className="space-y-0.5 text-[11px] text-amber-300">
                                            {feedback.notes.map((note) => <div key={note}>{note}</div>)}
                                        </div>
                                    )}
                                    {feedback?.error && (
                                        <div role="alert" className="text-[11px] text-red-300">
                                            {feedback.error}
                                        </div>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                </div>
            )}

            {/* BMS PHYSICAL SEAL CHECK FOOTER */}
            <div className="mt-auto flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-700 bg-slate-950 px-3 py-2.5 text-xs text-slate-300">
                <div className="min-w-0 flex-1 leading-relaxed">
                    <strong className="font-semibold text-slate-100">BMS Physical Seal Check:</strong>{' '}
                    {sealCheckText}
                </div>
                {assemblyResult && onLoadResult && (
                    <button
                        type="button"
                        onClick={onLoadResult}
                        className="shrink-0 rounded-lg bg-gradient-to-b from-blue-500 to-blue-600 px-3 py-1.5 text-xs font-semibold text-white shadow-sm hover:from-blue-400 hover:to-blue-500"
                    >
                        Open Construct
                    </button>
                )}
            </div>
        </section>
    );
}
