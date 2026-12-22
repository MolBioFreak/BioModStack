import { useMemo, useState } from 'react';
import type {
    Primer as LibraryPrimer,
    PrimerPairQcEntry,
    PrimerQcEntry,
    PrimerQcProfile,
    PrimerQcResponse,
    PrimerThermoEntry,
    PrimerThermoPairResult,
    PrimerThermoResponse,
    PrimerThermoStructure,
    PrimerTmOptionsResponse,
    PrimerTmSettings,
} from '../../../../lib/api';
import type { Primer } from '../../types';
import { PrimerThermoSection, usePrimerThermo } from '../PrimerThermoSection';
import { calculateGcPercentPrecise, cleanNucleotideSequence, inferSequenceTypeFromSequence, sequenceUnitLabel } from '../../utils/nucleotides';
import { AmpliconBindingMap } from './AmpliconBindingMap';

type MatrixCellStatus = 'clean' | 'warning' | 'risk' | 'unavailable';

interface MatrixNode {
    key: string;
    id: string | null;
    name: string;
    sequence: string;
    strand: 1 | -1 | null;
    tm: number | null;
    gcPercent: number | null;
    primer: Primer | null;
    primerIndex: number | null;
    entry: PrimerQcEntry | null;
    thermoEntry: PrimerThermoEntry | null;
}

interface ResolvedMatrixCell {
    cellKey: string;
    row: MatrixNode;
    col: MatrixNode;
    isDiagonal: boolean;
    status: MatrixCellStatus;
    label: string;
    title: string;
    thermoStructure: PrimerThermoStructure | null;
    qcPair: PrimerPairQcEntry | null;
}

const MATRIX_STATUS_CLASS: Record<MatrixCellStatus, string> = {
    clean: 'border-emerald-500/40 bg-emerald-500/20 text-emerald-200 hover:border-emerald-400',
    warning: 'border-amber-500/45 bg-amber-500/25 text-amber-200 hover:border-amber-400',
    risk: 'border-rose-500/50 bg-rose-500/25 text-rose-200 font-semibold hover:border-rose-400',
    unavailable: 'border-slate-700 bg-slate-800/70 text-slate-400 hover:border-slate-500',
};

const COMPLEMENT_MAP: Record<string, string> = {
    A: 'T',
    T: 'A',
    U: 'A',
    G: 'C',
    C: 'G',
};

function isWatsonCrickPair(a: string, b: string): boolean {
    return Boolean(a && b && COMPLEMENT_MAP[a] === b);
}

function formatDg(dg: number): string {
    if (dg === 0 || Object.is(dg, -0)) return '0.0';
    return dg.toFixed(1);
}

function dgColorClass(dg: number | null | undefined, threePrimePaired?: boolean): string {
    if (dg === null || dg === undefined) return 'text-slate-500';
    if (dg <= -10 || threePrimePaired) return 'text-rose-300 font-semibold';
    if (dg <= -5) return 'text-amber-300 font-medium';
    return 'text-emerald-300';
}

function readOptionalDeltaG(pair: PrimerPairQcEntry): number | null {
    const candidate = pair as PrimerPairQcEntry & { heterodimer_dg?: unknown; dg_kcal_mol?: unknown };
    const value = typeof candidate.heterodimer_dg === 'number'
        ? candidate.heterodimer_dg
        : typeof candidate.dg_kcal_mol === 'number'
            ? candidate.dg_kcal_mol
            : null;
    return value !== null && Number.isFinite(value) ? value : null;
}

function classifyThermoStructure(
    structure: PrimerThermoStructure,
    yellowAt: number,
    orangeAt: number,
    leftName: string,
    rightName: string,
    isSelf: boolean,
): { status: MatrixCellStatus; label: string; title: string } {
    const dg = structure.dg_kcal_mol;
    const isRisk = dg <= orangeAt || (structure.three_prime_paired && dg < 0);
    const isWarning = !isRisk && dg <= yellowAt;
    const status: MatrixCellStatus = isRisk ? 'risk' : isWarning ? 'warning' : 'clean';
    const dgStr = formatDg(dg);
    const label = structure.three_prime_paired ? `${dgStr} 3′` : dgStr;
    const parts = [
        isSelf ? `${leftName} (self-dimer)` : `${leftName} × ${rightName}`,
        `ViennaRNA ΔG ${dgStr} kcal/mol`,
        structure.three_prime_paired ? "3′ window paired" : null,
    ].filter(Boolean);
    return { status, label, title: parts.join(' • ') };
}

function classifyPairStatus(
    pair: PrimerPairQcEntry | undefined,
    qcProfile: PrimerQcProfile | undefined,
): { status: MatrixCellStatus; label: string; title: string } {
    if (!pair) {
        return { status: 'unavailable', label: '—', title: 'No pairwise QC data' };
    }
    const dg = readOptionalDeltaG(pair);
    const moderate = qcProfile?.moderate_complement_bases ?? 6;
    const strong = qcProfile?.strong_complement_bases ?? 8;
    const threePrimeWarn = qcProfile?.three_prime_warning_bases ?? 4;
    const hetero = pair.heterodimer_complement;
    const threePrime = pair.three_prime_heterodimer;

    let status: MatrixCellStatus = 'unavailable';
    if (dg !== null) {
        status = dg <= -10 ? 'risk' : dg <= -5 ? 'warning' : 'clean';
    } else if (hetero !== null || threePrime !== null) {
        const isRisk = (hetero !== null && hetero >= strong)
            || (threePrime !== null && threePrime >= threePrimeWarn + 2)
            || (threePrime !== null && threePrime >= threePrimeWarn && hetero !== null && hetero >= moderate);
        const isWarning = (hetero !== null && hetero >= moderate)
            || (threePrime !== null && threePrime >= threePrimeWarn)
            || pair.warnings.length > 0;
        status = isRisk ? 'risk' : isWarning ? 'warning' : 'clean';
    } else if (pair.warnings.length > 0) {
        status = 'warning';
    }

    const label = dg !== null
        ? `${dg.toFixed(1)}`
        : hetero !== null
            ? `${hetero} bp`
            : '—';

    const parts = [
        `${pair.left_name || 'Primer A'} × ${pair.right_name || 'Primer B'}`,
        dg !== null ? `ΔG ${dg.toFixed(1)} kcal/mol` : null,
        `heterodimer ${hetero ?? 'unavailable'} bp`,
        `3′ ${threePrime ?? 'unavailable'} bp`,
        pair.warnings.length > 0 ? pair.warnings.join('; ') : null,
    ].filter(Boolean);

    return { status, label, title: parts.join(' • ') };
}

function classifySelfStatus(
    entry: PrimerQcEntry | null,
    name: string,
    qcProfile: PrimerQcProfile | undefined,
): { status: MatrixCellStatus; label: string; title: string } {
    if (!entry) {
        return { status: 'unavailable', label: 'self', title: `${name} self-dimer: unavailable` };
    }
    const moderate = qcProfile?.moderate_complement_bases ?? 6;
    const strong = qcProfile?.strong_complement_bases ?? 8;
    const threePrimeWarn = qcProfile?.three_prime_warning_bases ?? 4;
    const selfComp = entry.qc.max_self_complement;
    const threePrimeSelf = entry.qc.three_prime_self_complement;

    let status: MatrixCellStatus = 'unavailable';
    if (selfComp !== null || threePrimeSelf !== null) {
        const isRisk = (selfComp !== null && selfComp >= strong)
            || (threePrimeSelf !== null && threePrimeSelf >= threePrimeWarn + 2);
        const isWarning = (selfComp !== null && selfComp >= moderate)
            || (threePrimeSelf !== null && threePrimeSelf >= threePrimeWarn)
            || entry.qc.warnings.length > 0;
        status = isRisk ? 'risk' : isWarning ? 'warning' : 'clean';
    } else if (entry.qc.warnings.length > 0) {
        status = 'warning';
    }

    const label = selfComp !== null ? `self ${selfComp}` : 'self';
    const title = [
        `${name} (self)`,
        `self ${selfComp ?? 'unavailable'} bp`,
        `3′ self ${threePrimeSelf ?? 'unavailable'} bp`,
        `hairpin ${entry.qc.max_hairpin_stem ?? 'unavailable'} bp`,
        entry.qc.warnings.length > 0 ? entry.qc.warnings.join('; ') : null,
    ].filter(Boolean).join(' • ');

    return { status, label, title };
}

function findThermoEntry(
    thermoResult: PrimerThermoResponse | null,
    primerIndex: number | null,
    id: string | null,
    name: string,
    sequence: string,
): PrimerThermoEntry | null {
    if (!thermoResult) return null;
    if (primerIndex !== null && thermoResult.primers[primerIndex]) {
        return thermoResult.primers[primerIndex];
    }
    const cleaned = cleanNucleotideSequence(sequence).replace(/U/g, 'T');
    return thermoResult.primers.find((entry) => (
        (id && entry.id && entry.id === id)
        || (Boolean(entry.name) && entry.name === name)
        || (Boolean(cleaned) && entry.sequence === cleaned)
    )) ?? null;
}

function buildMatrixNodes(
    primers: Primer[],
    sequenceQc: PrimerQcResponse | null,
    thermoResult: PrimerThermoResponse | null,
): MatrixNode[] {
    if (primers.length > 0) {
        return primers.map((primer, idx) => {
            const cleanedSeq = cleanNucleotideSequence(primer.sequence);
            const qcEntry = sequenceQc?.primers.find((entry) => (
                (entry.id && entry.id === primer.id)
                || (entry.name && entry.name === primer.name)
                || (entry.qc.sequence && cleanNucleotideSequence(entry.qc.sequence) === cleanedSeq)
            )) ?? null;
            const thermoEntry = findThermoEntry(thermoResult, idx, primer.id, primer.name, cleanedSeq);
            const gc = qcEntry?.qc.gc_percent ?? primer.gc_percent ?? calculateGcPercentPrecise(cleanedSeq);
            return {
                key: primer.id || `${primer.name}:${idx}`,
                id: primer.id || null,
                name: primer.name || `Primer ${idx + 1}`,
                sequence: cleanedSeq,
                strand: primer.strand === -1 ? -1 : 1,
                tm: primer.binding_status === 'needs_review' ? null : (typeof primer.tm === 'number' ? primer.tm : null),
                gcPercent: typeof gc === 'number' && Number.isFinite(gc) ? gc : null,
                primer,
                primerIndex: idx,
                entry: qcEntry,
                thermoEntry,
            };
        });
    }

    if (!sequenceQc) return [];
    if (sequenceQc.primers.length > 0) {
        return sequenceQc.primers.map((entry, idx) => {
            const name = entry.name || `Primer ${idx + 1}`;
            const id = entry.id ?? null;
            const cleanedSeq = cleanNucleotideSequence(entry.qc.sequence || '');
            const thermoEntry = findThermoEntry(thermoResult, null, id, name, cleanedSeq);
            return {
                key: id || `${name}:${idx}`,
                id,
                name,
                sequence: cleanedSeq,
                strand: null,
                tm: null,
                gcPercent: typeof entry.qc.gc_percent === 'number' ? entry.qc.gc_percent : null,
                primer: null,
                primerIndex: null,
                entry,
                thermoEntry,
            };
        });
    }

    if (sequenceQc.pairwise.length === 0) return [];
    const seen = new Map<string, MatrixNode>();
    for (const pair of sequenceQc.pairwise) {
        const sides: Array<{ id: string | null; name: string }> = [
            { id: pair.left_id ?? null, name: pair.left_name || 'Primer A' },
            { id: pair.right_id ?? null, name: pair.right_name || 'Primer B' },
        ];
        for (const side of sides) {
            const key = side.id || side.name;
            if (!seen.has(key)) {
                seen.set(key, {
                    key,
                    id: side.id,
                    name: side.name,
                    sequence: '',
                    strand: null,
                    tm: null,
                    gcPercent: null,
                    primer: null,
                    primerIndex: null,
                    entry: null,
                    thermoEntry: findThermoEntry(thermoResult, null, side.id, side.name, ''),
                });
            }
        }
    }
    return Array.from(seen.values());
}

function findPairEntry(
    pairwise: PrimerPairQcEntry[],
    left: MatrixNode,
    right: MatrixNode,
): PrimerPairQcEntry | undefined {
    const matchesNode = (id: string | null | undefined, name: string | null | undefined, node: MatrixNode) => (
        (node.id && id && node.id === id) || (Boolean(name) && name === node.name)
    );
    return pairwise.find((pair) => (
        (matchesNode(pair.left_id, pair.left_name, left) && matchesNode(pair.right_id, pair.right_name, right))
        || (matchesNode(pair.left_id, pair.left_name, right) && matchesNode(pair.right_id, pair.right_name, left))
    ));
}

function findThermoPair(
    thermoResult: PrimerThermoResponse | null,
    row: MatrixNode,
    col: MatrixNode,
): { pair: PrimerThermoPairResult; reversed: boolean } | null {
    if (!thermoResult) return null;
    const matchesSide = (index: number, name: string | null | undefined, node: MatrixNode): boolean => {
        if (node.primerIndex !== null && index === node.primerIndex) return true;
        const entry = thermoResult.primers[index];
        if (node.id && entry?.id && entry.id === node.id) return true;
        if (name && name === node.name) return true;
        if (entry?.name && entry.name === node.name) return true;
        return false;
    };
    for (const pair of thermoResult.pairs) {
        if (matchesSide(pair.left, pair.left_name, row) && matchesSide(pair.right, pair.right_name, col)) {
            return { pair, reversed: false };
        }
        if (matchesSide(pair.left, pair.left_name, col) && matchesSide(pair.right, pair.right_name, row)) {
            return { pair, reversed: true };
        }
    }
    return null;
}

interface DuplexColumn {
    top: string;
    bond: '|' | ':' | ' ';
    bot: string;
    topHighlight: boolean;
    botHighlight: boolean;
    threePrimeHot: boolean;
}

interface DuplexVisualization {
    cols: DuplexColumn[];
    topOffset: number;
    topLength: number;
    botOffset: number;
    botLength: number;
    pairCount: number;
    dotBracket: string | null;
    source: 'viennarna' | 'exact_match';
}

function buildDuplexVisualization(
    leftSeqRaw: string,
    rightSeqRaw: string,
    structure: string | null | undefined,
): DuplexVisualization {
    const leftSeq = cleanNucleotideSequence(leftSeqRaw).replace(/U/g, 'T');
    const rightSeq = cleanNucleotideSequence(rightSeqRaw).replace(/U/g, 'T');
    const L1 = leftSeq.length;
    const L2 = rightSeq.length;
    const revRight = rightSeq.split('').reverse().join('');

    if (L1 === 0 || L2 === 0) {
        return {
            cols: [],
            topOffset: 0,
            topLength: L1,
            botOffset: 0,
            botLength: L2,
            pairCount: 0,
            dotBracket: structure ?? null,
            source: structure ? 'viennarna' : 'exact_match',
        };
    }

    if (structure) {
        const flat = structure.replace(/&/g, '');
        if (flat.length === L1 + L2) {
            const dotBracket = `${flat.slice(0, L1)}&${flat.slice(L1)}`;
            const stack: number[] = [];
            const crossPairs: Array<[number, number]> = [];
            for (let idx = 0; idx < flat.length; idx += 1) {
                const ch = flat[idx];
                if (ch === '(') {
                    stack.push(idx);
                } else if (ch === ')' && stack.length > 0) {
                    const open = stack.pop()!;
                    if (open < L1 && idx >= L1) {
                        crossPairs.push([open, idx - L1]);
                    }
                }
            }

            if (crossPairs.length === 0) {
                const width = Math.max(L1, L2);
                const cols: DuplexColumn[] = [];
                for (let c = 0; c < width; c += 1) {
                    cols.push({
                        top: c < L1 ? leftSeq[c] : ' ',
                        bond: ' ',
                        bot: c < L2 ? revRight[c] : ' ',
                        topHighlight: false,
                        botHighlight: false,
                        threePrimeHot: false,
                    });
                }
                return { cols, topOffset: 0, topLength: L1, botOffset: 0, botLength: L2, pairCount: 0, dotBracket, source: 'viennarna' };
            }

            // Pick the modal antiparallel offset shift = i - r where r = (L2 - 1) - j2.
            const shiftCounts = new Map<number, number>();
            for (const [i, j2] of crossPairs) {
                const r = (L2 - 1) - j2;
                const d = i - r;
                shiftCounts.set(d, (shiftCounts.get(d) ?? 0) + 1);
            }
            let bestShift = 0;
            let bestCount = -1;
            for (const [d, count] of shiftCounts.entries()) {
                if (count > bestCount) {
                    bestCount = count;
                    bestShift = d;
                }
            }

            const topOffset = bestShift < 0 ? -bestShift : 0;
            const botOffset = bestShift > 0 ? bestShift : 0;
            const width = Math.max(topOffset + L1, botOffset + L2);
            const exactPairSet = new Set(crossPairs.map(([i, j2]) => `${i}:${j2}`));
            const topPairedSet = new Set(crossPairs.map(([i]) => i));
            const botPairedSet = new Set(crossPairs.map(([, j2]) => j2));

            const cols: DuplexColumn[] = [];
            for (let c = 0; c < width; c += 1) {
                const i = c - topOffset;
                const r = c - botOffset;
                const j2 = (L2 - 1) - r;
                const inTop = i >= 0 && i < L1;
                const inBot = r >= 0 && r < L2;
                const top = inTop ? leftSeq[i] : ' ';
                const bot = inBot ? revRight[r] : ' ';
                const exactBond = inTop && inBot && exactPairSet.has(`${i}:${j2}`);
                const approxBond = !exactBond && inTop && inBot && topPairedSet.has(i) && botPairedSet.has(j2) && isWatsonCrickPair(top, bot);
                const bond: '|' | ':' | ' ' = exactBond ? '|' : approxBond ? ':' : ' ';
                const topHighlight = inTop && topPairedSet.has(i);
                const botHighlight = inBot && botPairedSet.has(j2);
                const threePrimeHot = Boolean(
                    (topHighlight && i >= L1 - 4)
                    || (botHighlight && j2 >= L2 - 4),
                );
                cols.push({ top, bond, bot, topHighlight, botHighlight, threePrimeHot });
            }
            return { cols, topOffset, topLength: L1, botOffset, botLength: L2, pairCount: crossPairs.length, dotBracket, source: 'viennarna' };
        }
    }

    // Fallback: best exact-match contiguous complementary run for preview before ViennaRNA loads.
    let bestShift = 0;
    let bestRun = 0;
    let bestTotal = 0;
    for (let shift = -(L2 - 1); shift <= L1 - 1; shift += 1) {
        let curRun = 0;
        let maxRun = 0;
        let total = 0;
        for (let i = 0; i < L1; i += 1) {
            const r = i - shift;
            if (r >= 0 && r < L2 && isWatsonCrickPair(leftSeq[i], revRight[r])) {
                curRun += 1;
                total += 1;
                if (curRun > maxRun) maxRun = curRun;
            } else {
                curRun = 0;
            }
        }
        if (maxRun > bestRun || (maxRun === bestRun && total > bestTotal)) {
            bestRun = maxRun;
            bestTotal = total;
            bestShift = shift;
        }
    }

    const topOffset = bestShift < 0 ? -bestShift : 0;
    const botOffset = bestShift > 0 ? bestShift : 0;
    const width = Math.max(topOffset + L1, botOffset + L2);
    const cols: DuplexColumn[] = [];
    let matchedCount = 0;
    for (let c = 0; c < width; c += 1) {
        const i = c - topOffset;
        const r = c - botOffset;
        const j2 = (L2 - 1) - r;
        const inTop = i >= 0 && i < L1;
        const inBot = r >= 0 && r < L2;
        const top = inTop ? leftSeq[i] : ' ';
        const bot = inBot ? revRight[r] : ' ';
        const paired = inTop && inBot && isWatsonCrickPair(top, bot);
        if (paired) matchedCount += 1;
        const threePrimeHot = paired && (i >= L1 - 4 || j2 >= L2 - 4);
        cols.push({
            top,
            bond: paired ? '|' : ' ',
            bot,
            topHighlight: paired,
            botHighlight: paired,
            threePrimeHot,
        });
    }
    return { cols, topOffset, topLength: L1, botOffset, botLength: L2, pairCount: bestRun > 0 ? bestRun : matchedCount, dotBracket: null, source: 'exact_match' };
}

function SelectedPairDuplexInspector({
    cell,
    recommendationNote,
    onFocusAmpliconPair,
}: {
    cell: ResolvedMatrixCell;
    recommendationNote: string | null;
    onFocusAmpliconPair?: (fwdKey: string, revKey: string) => void;
}) {
    const leftSeq = cell.row.sequence;
    const rightSeq = cell.col.sequence;
    const thermo = cell.thermoStructure;
    const viz = useMemo(
        () => buildDuplexVisualization(leftSeq, rightSeq, thermo?.structure),
        [leftSeq, rightSeq, thermo?.structure],
    );

    const badgeTone = cell.status === 'risk'
        ? 'border-rose-500/50 bg-rose-500/20 text-rose-200'
        : cell.status === 'warning'
            ? 'border-amber-500/50 bg-amber-500/20 text-amber-200'
            : cell.status === 'clean'
                ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                : 'border-slate-700 bg-slate-800 text-slate-300';

    const badgeText = thermo
        ? `ΔG ${formatDg(thermo.dg_kcal_mol)} kcal/mol${thermo.three_prime_paired ? ' · 3′ Window Paired' : cell.status === 'clean' ? ' · Clean' : ' · Moderate'}`
        : cell.isDiagonal
            ? `Self-complement ${cell.row.entry?.qc.max_self_complement ?? 'n/a'} bp`
            : `Heterodimer ${cell.qcPair?.heterodimer_complement ?? 'n/a'} bp${(cell.qcPair?.three_prime_heterodimer ?? 0) > 0 ? ` · 3′ ${cell.qcPair?.three_prime_heterodimer} bp` : ''}`;

    const pairHighlightClass = cell.status === 'risk'
        ? 'bg-rose-500/30 text-rose-100 font-semibold'
        : cell.status === 'warning'
            ? 'bg-amber-500/25 text-amber-100 font-semibold'
            : 'bg-emerald-500/20 text-emerald-200';

    const canFocusOnMap = Boolean(
        onFocusAmpliconPair
        && !cell.isDiagonal
        && cell.row.strand === 1
        && cell.col.strand === -1,
    );

    return (
        <section
            data-primer-duplex-inspector="true"
            aria-label="Selected Pair Duplex Inspector"
            className="space-y-2.5 rounded-xl border border-slate-700/90 bg-slate-900/80 p-3 text-xs"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h5 className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-200">
                    Selected Pair Duplex Inspector ({cell.row.name} × {cell.col.name})
                </h5>
                <span className={`rounded-full border px-2 py-0.5 font-mono text-[11px] ${badgeTone}`}>
                    {badgeText}
                </span>
            </div>

            <div className="rounded-lg border border-slate-800 bg-[#070f1c] p-3 font-mono text-[11px] leading-relaxed">
                <div className="mb-1.5 font-sans text-[11px] text-slate-400">
                    {viz.source === 'viennarna'
                        ? `ViennaRNA mfe_dimer (intramolecular pairs forbidden) — ${viz.pairCount} intermolecular bp:`
                        : `Exact-match complementarity preview (${viz.pairCount} bp run; ViennaRNA ΔG ${thermo ? 'loaded' : 'pending'}):`}
                </div>
                {viz.cols.length > 0 ? (
                    <div className="overflow-x-auto whitespace-pre">
                        <div>
                            <span className="text-sky-400">5&apos;-</span>
                            <span>{' '.repeat(viz.topOffset)}</span>
                            {viz.cols.slice(viz.topOffset, viz.topOffset + viz.topLength).map((col, idx) => (
                                <span
                                    key={`t-${idx}`}
                                    className={col.topHighlight ? (col.threePrimeHot ? 'bg-rose-500/35 text-rose-100 font-semibold' : pairHighlightClass) : 'text-sky-200'}
                                >
                                    {col.top}
                                </span>
                            ))}
                            <span className="text-sky-400">-3&apos;</span>
                        </div>
                        <div>
                            <span>{'   '}</span>
                            {viz.cols.map((col, idx) => (
                                <span
                                    key={`b-${idx}`}
                                    className={col.bond !== ' ' ? (col.threePrimeHot ? 'text-rose-400 font-bold' : cell.status === 'warning' ? 'text-amber-300' : 'text-emerald-400') : ''}
                                >
                                    {col.bond}
                                </span>
                            ))}
                        </div>
                        <div>
                            <span className="text-purple-400">3&apos;-</span>
                            <span>{' '.repeat(viz.botOffset)}</span>
                            {viz.cols.slice(viz.botOffset, viz.botOffset + viz.botLength).map((col, idx) => (
                                <span
                                    key={`r-${idx}`}
                                    className={col.botHighlight ? (col.threePrimeHot ? 'bg-rose-500/35 text-rose-100 font-semibold' : pairHighlightClass) : 'text-slate-300'}
                                >
                                    {col.bot}
                                </span>
                            ))}
                            <span className="text-purple-400">-5&apos;</span>
                        </div>
                    </div>
                ) : (
                    <div className="font-sans text-xs text-slate-500">Sequence unavailable for duplex alignment.</div>
                )}

                {viz.dotBracket && (
                    <div className="mt-2 overflow-x-auto whitespace-pre border-t border-slate-800/80 pt-1.5 text-[10px] text-slate-400">
                        <span className="text-slate-500">Dot-bracket: </span>
                        {viz.dotBracket}
                    </div>
                )}
            </div>

            {(thermo?.three_prime_paired || (cell.qcPair?.warnings.length ?? 0) > 0) && (
                <div className="rounded border border-rose-500/35 bg-rose-500/10 px-2.5 py-1.5 text-[11px] text-rose-200">
                    {thermo?.three_prime_paired
                        ? "3′-window pairing detected (within last 4 nt of a primer) — may form extendable primer-dimers (advisory only)."
                        : cell.qcPair?.warnings.join(' • ')}
                </div>
            )}

            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-300">
                {recommendationNote ? (
                    <p className="text-slate-300">{recommendationNote}</p>
                ) : (
                    <p className="text-slate-400">Flags are thermodynamic advice only and never block saving or PCR simulation.</p>
                )}
                {canFocusOnMap && (
                    <button
                        type="button"
                        onClick={() => onFocusAmpliconPair?.(cell.row.key, cell.col.key)}
                        className="shrink-0 rounded border border-cyan-500/40 bg-cyan-500/15 px-2 py-1 text-[11px] font-medium text-cyan-200 hover:bg-cyan-500/25"
                    >
                        Show on Amplicon Map
                    </button>
                )}
            </div>
        </section>
    );
}

function CandidatePrimersThermoTable({
    nodes,
    selectedFwdKey,
    selectedRevKey,
    thermoLoading,
    qcProfile,
    onSelectPrimer,
}: {
    nodes: MatrixNode[];
    selectedFwdKey: string | null;
    selectedRevKey: string | null;
    thermoLoading: boolean;
    qcProfile: PrimerQcProfile | undefined;
    onSelectPrimer: (node: MatrixNode) => void;
}) {
    if (nodes.length === 0) return null;

    return (
        <section
            data-primer-thermo-table="true"
            aria-label="Candidate Primers and ViennaRNA DNA Thermodynamics"
            className="space-y-2 rounded-xl border border-slate-700/90 bg-slate-900/80 p-3 text-xs"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h5 className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-200">
                    Candidate Primers &amp; ViennaRNA DNA Thermodynamics
                </h5>
                <span className="rounded border border-slate-700 bg-slate-950/70 px-2 py-0.5 font-mono text-[10px] text-slate-400">
                    {nodes.length} primer{nodes.length === 1 ? '' : 's'}
                </span>
            </div>

            <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-[11px]">
                    <thead>
                        <tr className="border-b border-slate-800 text-[10px] uppercase tracking-[0.06em] text-slate-400">
                            <th className="py-1.5 pr-2 font-medium">Name</th>
                            <th className="px-1.5 py-1.5 font-medium text-right">Len</th>
                            <th className="px-1.5 py-1.5 font-medium text-right">Tm_NN</th>
                            <th className="px-1.5 py-1.5 font-medium text-right">GC%</th>
                            <th className="px-1.5 py-1.5 font-medium text-right">Hairpin ΔG</th>
                            <th className="px-1.5 py-1.5 font-medium text-right">Self ΔG</th>
                            <th className="px-1.5 py-1.5 font-medium text-center">3′ Paired</th>
                            <th className="py-1.5 pl-1.5 font-medium text-right">Status</th>
                        </tr>
                    </thead>
                    <tbody className="divide-y divide-slate-800/70">
                        {nodes.map((node) => {
                            const isSelected = node.key === selectedFwdKey || node.key === selectedRevKey;
                            const hairpin = node.thermoEntry?.hairpin ?? null;
                            const selfDimer = node.thermoEntry?.self_dimer ?? null;
                            const threePrimeFlag = Boolean(
                                selfDimer?.three_prime_paired
                                || hairpin?.three_prime_paired
                                || ((node.entry?.qc.three_prime_self_complement ?? 0) >= (qcProfile?.three_prime_warning_bases ?? 4)),
                            );
                            const threePrimeLabel = selfDimer?.three_prime_paired || hairpin?.three_prime_paired
                                ? '3′ Paired!'
                                : ((node.entry?.qc.three_prime_self_complement ?? 0) >= (qcProfile?.three_prime_warning_bases ?? 4))
                                    ? `3′ ${node.entry?.qc.three_prime_self_complement} bp`
                                    : 'Clean';

                            const dimerRisk = Boolean(
                                (selfDimer && (selfDimer.dg_kcal_mol <= -10 || selfDimer.three_prime_paired))
                                || ((node.entry?.qc.max_self_complement ?? 0) >= (qcProfile?.strong_complement_bases ?? 8)),
                            );
                            const hairpinWarn = Boolean(
                                (hairpin && (hairpin.dg_kcal_mol <= -5 || hairpin.three_prime_paired))
                                || ((node.entry?.qc.max_hairpin_stem ?? 0) >= (qcProfile?.hairpin_warning_stem_bases ?? 5)),
                            );
                            const offTarget = node.entry?.qc.off_target_site_count ?? 0;

                            const statusBadge = dimerRisk
                                ? { text: 'Dimer', cls: 'border-rose-500/45 bg-rose-500/20 text-rose-200' }
                                : hairpinWarn
                                    ? { text: 'Hairpin', cls: 'border-amber-500/45 bg-amber-500/20 text-amber-200' }
                                    : isSelected
                                        ? { text: 'Selected', cls: 'border-blue-500/50 bg-blue-500/20 text-blue-200' }
                                        : offTarget > 0
                                            ? { text: `${offTarget} Off-tgt`, cls: 'border-amber-500/45 bg-amber-500/15 text-amber-200' }
                                            : { text: 'Ready', cls: 'border-slate-700 bg-slate-800 text-slate-300' };

                            return (
                                <tr
                                    key={node.key}
                                    onClick={() => onSelectPrimer(node)}
                                    className={`cursor-pointer transition-colors ${isSelected
                                        ? 'bg-blue-950/40 ring-1 ring-inset ring-blue-500/40'
                                        : 'hover:bg-slate-800/50'
                                    }`}
                                >
                                    <td className="py-2 pr-2 font-medium text-slate-100 whitespace-nowrap">
                                        <span className="inline-flex items-center gap-1.5">
                                            <span className="max-w-[120px] truncate" title={node.name}>{node.name}</span>
                                            {node.strand === 1 && <span className="text-[10px] font-semibold text-sky-400">Fwd</span>}
                                            {node.strand === -1 && <span className="text-[10px] font-semibold text-purple-400">Rev</span>}
                                        </span>
                                    </td>
                                    <td className="px-1.5 py-2 text-right font-mono text-slate-300">
                                        {node.sequence.length || node.entry?.qc.length || '—'}
                                    </td>
                                    <td className="px-1.5 py-2 text-right font-mono text-slate-200">
                                        {node.tm !== null ? `${node.tm.toFixed(1)}°C` : '—'}
                                    </td>
                                    <td className="px-1.5 py-2 text-right font-mono text-slate-300">
                                        {node.gcPercent !== null ? `${node.gcPercent.toFixed(1)}%` : '—'}
                                    </td>
                                    <td className={`px-1.5 py-2 text-right font-mono ${dgColorClass(hairpin?.dg_kcal_mol, hairpin?.three_prime_paired)}`}>
                                        {hairpin
                                            ? formatDg(hairpin.dg_kcal_mol)
                                            : thermoLoading
                                                ? '…'
                                                : node.entry?.qc.max_hairpin_stem != null
                                                    ? `${node.entry.qc.max_hairpin_stem} bp`
                                                    : '—'}
                                    </td>
                                    <td className={`px-1.5 py-2 text-right font-mono ${dgColorClass(selfDimer?.dg_kcal_mol, selfDimer?.three_prime_paired)}`}>
                                        {selfDimer
                                            ? formatDg(selfDimer.dg_kcal_mol)
                                            : thermoLoading
                                                ? '…'
                                                : node.entry?.qc.max_self_complement != null
                                                    ? `${node.entry.qc.max_self_complement} bp`
                                                    : '—'}
                                    </td>
                                    <td className="px-1.5 py-2 text-center">
                                        <span className={`inline-flex rounded-full border px-2 py-0.5 font-mono text-[10px] ${threePrimeFlag
                                            ? 'border-rose-500/45 bg-rose-500/20 text-rose-200'
                                            : 'border-emerald-500/35 bg-emerald-500/15 text-emerald-300'
                                        }`}>
                                            {threePrimeLabel}
                                        </span>
                                    </td>
                                    <td className="py-2 pl-1.5 text-right">
                                        <span className={`inline-flex rounded-full border px-2 py-0.5 text-[10px] font-medium ${statusBadge.cls}`}>
                                            {statusBadge.text}
                                        </span>
                                    </td>
                                </tr>
                            );
                        })}
                    </tbody>
                </table>
            </div>
        </section>
    );
}

function reverseIntermolecularStructure(structure: string, originalLeftLen: number): string {
    const flat = structure.replace(/&/g, '');
    if (originalLeftLen <= 0 || originalLeftLen >= flat.length) return flat;
    const origLeft = flat.slice(0, originalLeftLen).replace(/\(/g, ')');
    const origRight = flat.slice(originalLeftLen).replace(/\)/g, '(');
    return `${origRight}${origLeft}`;
}

function PairCompatibilityMatrix({
    nodes,
    sequenceQc,
    qcProfile,
    thermoResult,
    thermoLoading,
    onFocusAmpliconPair,
}: {
    nodes: MatrixNode[];
    sequenceQc: PrimerQcResponse | null;
    qcProfile: PrimerQcProfile | undefined;
    thermoResult: PrimerThermoResponse | null;
    thermoLoading: boolean;
    onFocusAmpliconPair?: (fwdKey: string, revKey: string) => void;
}) {
    const fwdNodes = useMemo(() => nodes.filter((n) => n.strand === 1), [nodes]);
    const revNodes = useMemo(() => nodes.filter((n) => n.strand === -1), [nodes]);
    const isFwdRevMode = fwdNodes.length > 0 && revNodes.length > 0;
    const rowNodes = isFwdRevMode ? fwdNodes : nodes;
    const colNodes = isFwdRevMode ? revNodes : nodes;

    const yellowAt = thermoResult?.thresholds_kcal_mol.yellow_at_or_below ?? -5;
    const orangeAt = thermoResult?.thresholds_kcal_mol.orange_at_or_below ?? -10;
    const pairwise = sequenceQc?.pairwise ?? [];

    const cellsGrid: ResolvedMatrixCell[][] = useMemo(() => (
        rowNodes.map((row) => colNodes.map((col) => {
            const isDiagonal = !isFwdRevMode && row.key === col.key;
            const cellKey = `${row.key}::${col.key}`;
            const qcPair = isDiagonal ? null : (findPairEntry(pairwise, row, col) ?? null);

            if (isDiagonal) {
                const selfThermo = row.thermoEntry?.self_dimer ?? null;
                const classified = selfThermo
                    ? classifyThermoStructure(selfThermo, yellowAt, orangeAt, row.name, col.name, true)
                    : classifySelfStatus(row.entry, row.name, qcProfile);
                return {
                    cellKey,
                    row,
                    col,
                    isDiagonal: true,
                    status: classified.status,
                    label: classified.label,
                    title: classified.title,
                    thermoStructure: selfThermo,
                    qcPair: null,
                };
            }

            const matchedThermo = findThermoPair(thermoResult, row, col);
            const pairThermo = matchedThermo?.pair ?? null;
            const classified = pairThermo
                ? classifyThermoStructure(pairThermo, yellowAt, orangeAt, row.name, col.name, false)
                : classifyPairStatus(qcPair ?? undefined, qcProfile);

            return {
                cellKey,
                row,
                col,
                isDiagonal: false,
                status: classified.status,
                label: classified.label,
                title: classified.title,
                thermoStructure: pairThermo
                    ? (matchedThermo?.reversed
                        ? {
                            ...pairThermo,
                            structure: reverseIntermolecularStructure(pairThermo.structure, col.sequence.length),
                        }
                        : pairThermo)
                    : null,
                qcPair,
            };
        }))
    ), [colNodes, isFwdRevMode, orangeAt, pairwise, qcProfile, rowNodes, thermoResult, yellowAt]);

    const flatCells = useMemo(() => cellsGrid.flat(), [cellsGrid]);

    const defaultSelectedKey = useMemo(() => {
        if (flatCells.length === 0) return null;
        const severityRank: Record<MatrixCellStatus, number> = { risk: 3, warning: 2, clean: 1, unavailable: 0 };
        const offDiag = flatCells.filter((c) => !c.isDiagonal);
        const candidates = offDiag.length > 0 ? offDiag : flatCells;
        const best = [...candidates].sort((a, b) => {
            const rankDiff = severityRank[b.status] - severityRank[a.status];
            if (rankDiff !== 0) return rankDiff;
            const dgA = a.thermoStructure?.dg_kcal_mol ?? 0;
            const dgB = b.thermoStructure?.dg_kcal_mol ?? 0;
            return dgA - dgB;
        })[0];
        return best?.cellKey ?? null;
    }, [flatCells]);

    const [clickedCellKey, setClickedCellKey] = useState<string | null>(null);
    const activeCell = useMemo(() => {
        if (clickedCellKey) {
            const exact = flatCells.find((c) => c.cellKey === clickedCellKey);
            if (exact) return exact;
        }
        return flatCells.find((c) => c.cellKey === defaultSelectedKey) ?? flatCells[0] ?? null;
    }, [clickedCellKey, defaultSelectedKey, flatCells]);

    const recommendationNote = useMemo(() => {
        const offDiag = flatCells.filter((c) => !c.isDiagonal);
        if (offDiag.length === 0) return null;
        const score = (cell: ResolvedMatrixCell) => {
            const penalty = cell.status === 'clean' ? 0 : cell.status === 'warning' ? 10 : cell.status === 'risk' ? 30 : 20;
            const threePrimePenalty = cell.thermoStructure?.three_prime_paired ? 25 : 0;
            const tmDelta = cell.row.tm !== null && cell.col.tm !== null ? Math.abs(cell.row.tm - cell.col.tm) : 2;
            const dgMag = cell.thermoStructure ? Math.abs(cell.thermoStructure.dg_kcal_mol) * 0.2 : 0;
            return penalty + threePrimePenalty + tmDelta + dgMag;
        };
        const best = [...offDiag].sort((a, b) => score(a) - score(b))[0];
        if (!best) return null;
        const details: string[] = [];
        if (best.row.tm !== null && best.col.tm !== null) {
            const deltaTm = Math.abs(best.row.tm - best.col.tm);
            const recTa = Math.min(best.row.tm, best.col.tm) - 2;
            details.push(`ΔTm ${deltaTm.toFixed(1)}°C`, `est. Ta ${recTa.toFixed(1)}°C`);
        }
        if (best.thermoStructure) {
            details.push(`pair ΔG ${formatDg(best.thermoStructure.dg_kcal_mol)} kcal/mol`);
            if (!best.thermoStructure.three_prime_paired) details.push('zero 3′-extendable dimer');
        } else if (best.qcPair?.heterodimer_complement != null) {
            details.push(`heterodimer ${best.qcPair.heterodimer_complement} bp`);
        }
        return `Recommended PCR Pair: ${best.row.name} + ${best.col.name}${details.length > 0 ? ` (${details.join(', ')})` : ''}.`;
    }, [flatCells]);

    if ((!isFwdRevMode && nodes.length < 2) || flatCells.length === 0) return null;

    return (
        <div className="space-y-4">
            <div
                data-primer-qc-matrix="true"
                className="space-y-2.5 rounded-xl border border-slate-700/90 bg-slate-900/80 p-3"
            >
                <div className="flex flex-wrap items-start justify-between gap-2 text-xs">
                    <div>
                        <h5 className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-200">
                            {isFwdRevMode
                                ? 'Forward × Reverse Intermolecular Pair-Dimer Matrix (ΔG kcal/mol)'
                                : 'Pair Compatibility Matrix'}
                        </h5>
                        <p className="mt-0.5 text-[11px] text-slate-400">
                            Click any cell to inspect aligned 5′→3′ / 3′←5′ duplex structure
                        </p>
                    </div>
                    <span className="rounded-full border border-slate-700 bg-slate-950/80 px-2 py-0.5 font-mono text-[10px] text-slate-300">
                        {thermoResult
                            ? 'Isolated Subprocess · RNAcofold'
                            : thermoLoading
                                ? 'ViennaRNA loading…'
                                : 'Exact-match screen'}
                    </span>
                </div>

                <div className="overflow-x-auto">
                    <table className="w-full border-separate border-spacing-1.5 text-[11px]">
                        <thead>
                            <tr>
                                <th className="px-1.5 py-1 text-left font-medium text-slate-400">
                                    {isFwdRevMode ? 'Fwd \\ Rev' : 'Primer'}
                                </th>
                                {colNodes.map((col) => (
                                    <th
                                        key={col.key}
                                        title={col.name}
                                        className="max-w-[96px] truncate px-1.5 py-1 text-center font-medium text-slate-300"
                                    >
                                        {col.name}
                                    </th>
                                ))}
                            </tr>
                        </thead>
                        <tbody>
                            {rowNodes.map((row, rowIdx) => (
                                <tr key={row.key}>
                                    <th
                                        title={row.name}
                                        className="max-w-[110px] truncate px-1.5 py-1 text-left font-medium text-slate-300"
                                    >
                                        {row.name}
                                    </th>
                                    {cellsGrid[rowIdx].map((cell) => {
                                        const isSelected = activeCell?.cellKey === cell.cellKey;
                                        return (
                                            <td
                                                key={cell.cellKey}
                                                role="button"
                                                tabIndex={0}
                                                aria-pressed={isSelected}
                                                aria-label={`${cell.row.name} × ${cell.col.name}: ${cell.label}`}
                                                data-qc-status={cell.status}
                                                data-qc-diagonal={cell.isDiagonal ? 'true' : 'false'}
                                                data-qc-selected={isSelected ? 'true' : 'false'}
                                                title={cell.title}
                                                onClick={() => setClickedCellKey(cell.cellKey)}
                                                onKeyDown={(event) => {
                                                    if (event.key === 'Enter' || event.key === ' ') {
                                                        event.preventDefault();
                                                        setClickedCellKey(cell.cellKey);
                                                    }
                                                }}
                                                className={`cursor-pointer select-none rounded-md border px-2 py-1.5 text-center font-mono whitespace-nowrap transition-all ${MATRIX_STATUS_CLASS[cell.status]} ${isSelected ? 'ring-2 ring-cyan-400/80 ring-offset-1 ring-offset-slate-950' : ''}`}
                                            >
                                                {cell.label}
                                            </td>
                                        );
                                    })}
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>

                <div className="flex flex-wrap items-center gap-3 text-[11px] text-slate-400">
                    <span className="inline-flex items-center gap-1.5">
                        <span className="inline-block h-2 w-2 rounded-sm bg-emerald-400" />
                        {thermoResult ? 'Clean (> -5.0)' : 'Clean'}
                    </span>
                    <span className="inline-flex items-center gap-1.5">
                        <span className="inline-block h-2 w-2 rounded-sm bg-amber-400" />
                        {thermoResult ? 'Moderate (-5.0 to -10.0)' : 'Warning'}
                    </span>
                    <span className="inline-flex items-center gap-1.5">
                        <span className="inline-block h-2 w-2 rounded-sm bg-rose-400" />
                        {thermoResult ? 'Strong (< -10.0 / 3′ paired)' : 'Risk'}
                    </span>
                </div>
            </div>

            {activeCell && (
                <SelectedPairDuplexInspector
                    cell={activeCell}
                    recommendationNote={recommendationNote}
                    onFocusAmpliconPair={onFocusAmpliconPair}
                />
            )}
        </div>
    );
}

function resolveBoundCoords(node: MatrixNode): { start: number; end: number; tailLength: number } | null {
    if (node.primer && node.primer.binding_status !== 'needs_review' && node.primer.end > node.primer.start) {
        const span = node.primer.end - node.primer.start;
        return {
            start: node.primer.start,
            end: node.primer.end,
            tailLength: Math.max(0, node.sequence.length - span),
        };
    }
    const pos = node.entry?.qc.binding_positions?.[0];
    if (pos && pos.end > pos.start) {
        return {
            start: pos.start,
            end: pos.end,
            tailLength: pos.overhang_length ?? 0,
        };
    }
    return null;
}

export function PrimerQcTab({
    qcProfile,
    qcError,
    qcLoading,
    sequenceQc,
    primers,
    tmSettings,
    sequenceName = 'Construct',
    sequenceLength,
    circular = false,
}: {
    qcProfile: PrimerTmOptionsResponse['qc_profile'] | undefined;
    qcError: string | null;
    qcLoading: boolean;
    sequenceQc: PrimerQcResponse | null;
    primers: Primer[];
    tmSettings: PrimerTmSettings;
    sequenceName?: string;
    sequenceLength?: number;
    circular?: boolean;
}) {
    const thermoState = usePrimerThermo(primers, tmSettings);
    const thermoResult = thermoState.value;

    const nodes = useMemo(
        () => buildMatrixNodes(primers, sequenceQc, thermoResult),
        [primers, sequenceQc, thermoResult],
    );

    const boundFwdNodes = useMemo(
        () => nodes.filter((n) => n.strand === 1 && resolveBoundCoords(n) !== null),
        [nodes],
    );
    const boundRevNodes = useMemo(
        () => nodes.filter((n) => n.strand === -1 && resolveBoundCoords(n) !== null),
        [nodes],
    );

    const [selectedFwdKeyState, setSelectedFwdKeyState] = useState<string | null>(null);
    const [selectedRevKeyState, setSelectedRevKeyState] = useState<string | null>(null);

    const defaultAmpliconPair = useMemo(() => {
        for (const fwd of boundFwdNodes) {
            const fCoords = resolveBoundCoords(fwd);
            if (!fCoords) continue;
            for (const rev of boundRevNodes) {
                const rCoords = resolveBoundCoords(rev);
                if (!rCoords) continue;
                if (circular || rCoords.end > fCoords.start) {
                    return { fwd, rev };
                }
            }
        }
        return { fwd: boundFwdNodes[0] ?? null, rev: boundRevNodes[0] ?? null };
    }, [boundFwdNodes, boundRevNodes, circular]);

    const activeFwd = useMemo(
        () => boundFwdNodes.find((n) => n.key === selectedFwdKeyState) ?? defaultAmpliconPair.fwd,
        [boundFwdNodes, defaultAmpliconPair.fwd, selectedFwdKeyState],
    );
    const activeRev = useMemo(
        () => boundRevNodes.find((n) => n.key === selectedRevKeyState) ?? defaultAmpliconPair.rev,
        [boundRevNodes, defaultAmpliconPair.rev, selectedRevKeyState],
    );

    const activeAmpliconProps = useMemo(() => {
        if (!activeFwd || !activeRev) return null;
        const fwdCoords = resolveBoundCoords(activeFwd);
        const revCoords = resolveBoundCoords(activeRev);
        if (!fwdCoords || !revCoords) return null;
        const seqLen = sequenceLength && sequenceLength > 0
            ? sequenceLength
            : Math.max(fwdCoords.end, revCoords.end, 1);
        const wrapsOrigin = Boolean(circular && revCoords.end <= fwdCoords.start);
        const templateSpan = wrapsOrigin
            ? (seqLen - fwdCoords.start) + revCoords.end
            : Math.max(0, revCoords.end - fwdCoords.start);
        if (templateSpan <= 0) return null;
        const ampliconLength = templateSpan + fwdCoords.tailLength + revCoords.tailLength;

        const fwdOff = activeFwd.entry?.qc.off_target_site_count;
        const revOff = activeRev.entry?.qc.off_target_site_count;
        const offTargetCount = fwdOff != null && revOff != null
            ? fwdOff + revOff
            : fwdOff != null
                ? fwdOff
                : revOff != null
                    ? revOff
                    : null;

        return {
            templateName: sequenceName,
            templateLength: seqLen,
            circular,
            forwardName: activeFwd.name,
            forwardLength: activeFwd.sequence.length,
            forwardTm: activeFwd.tm,
            forwardTailLength: fwdCoords.tailLength,
            reverseName: activeRev.name,
            reverseLength: activeRev.sequence.length,
            reverseTm: activeRev.tm,
            reverseTailLength: revCoords.tailLength,
            ampliconStart: fwdCoords.start,
            ampliconEnd: revCoords.end,
            ampliconLength,
            wrapsOrigin,
            offTargetCount,
            ampliconName: `${sequenceName} Amplicon`,
        };
    }, [activeFwd, activeRev, circular, sequenceLength, sequenceName]);

    const handleSelectPrimerRow = (node: MatrixNode) => {
        if (node.strand === 1) setSelectedFwdKeyState(node.key);
        else if (node.strand === -1) setSelectedRevKeyState(node.key);
    };

    const handleFocusAmpliconPair = (fwdKey: string, revKey: string) => {
        setSelectedFwdKeyState(fwdKey);
        setSelectedRevKeyState(revKey);
    };

    const hasStudioData = nodes.length > 0;
    const hasMatrix = (nodes.filter((n) => n.strand === 1).length > 0 && nodes.filter((n) => n.strand === -1).length > 0)
        || nodes.length >= 2;

    return (
        <div className="space-y-3">
            <p className="text-xs text-slate-400">Exact-match screen on this construct only. Sites use a 12-base 3′ core (whole primer if shorter); mismatches and the wider genome are not searched. Dimer scores count paired bases, not binding energy; “3′” requires both ends paired. Hairpins search 3–12-base loops. Zero does not rule out secondary structure or mispriming.</p>
            {qcProfile && (
                <details className="text-xs text-slate-400">
                    <summary>Fixed QC profile: {qcProfile.version}</summary>
                    <p>Binding core {qcProfile.binding_core_bases} bases; hairpin stems ≥{qcProfile.hairpin_min_stem}, loops {qcProfile.hairpin_min_loop}–{qcProfile.hairpin_max_loop}. Complementarity warnings: {qcProfile.moderate_complement_bases} moderate, {qcProfile.strong_complement_bases} strong; both-3′ ends {qcProfile.three_prime_warning_bases}; hairpin stem {qcProfile.hairpin_warning_stem_bases}. These are fixed exact-match thresholds.</p>
                </details>
            )}
            {qcError && <div role="alert" className="text-sm text-red-300">Current QC unavailable: {qcError}</div>}
            {!qcProfile ? (
                <p role="status" className="text-sm text-amber-300">Primer QC is waiting for model settings from the server.</p>
            ) : qcLoading ? (
                <div className="rounded border border-slate-700 bg-slate-900/50 px-3 py-4 text-sm text-slate-400">
                    Calculating primer QC…
                </div>
            ) : (
                <>
                    {!qcError && !hasStudioData ? (
                        <div className="rounded border border-dashed border-slate-700 bg-slate-900/40 px-3 py-4 text-xs text-slate-500">
                            Add primers to the construct to run QC.
                        </div>
                    ) : (
                        <div className="grid grid-cols-1 items-start gap-4 @4xl:grid-cols-2">
                            <div className="min-w-0 space-y-4">
                                {activeAmpliconProps && <AmpliconBindingMap {...activeAmpliconProps} />}
                                <CandidatePrimersThermoTable
                                    nodes={nodes}
                                    selectedFwdKey={activeFwd?.key ?? null}
                                    selectedRevKey={activeRev?.key ?? null}
                                    thermoLoading={thermoState.loading}
                                    qcProfile={qcProfile}
                                    onSelectPrimer={handleSelectPrimerRow}
                                />
                            </div>

                            <div className="min-w-0 space-y-4">
                                {hasMatrix && (
                                    <PairCompatibilityMatrix
                                        nodes={nodes}
                                        sequenceQc={sequenceQc}
                                        qcProfile={qcProfile}
                                        thermoResult={thermoResult}
                                        thermoLoading={thermoState.loading}
                                        onFocusAmpliconPair={handleFocusAmpliconPair}
                                    />
                                )}
                            </div>
                        </div>
                    )}

                    {(sequenceQc?.primers || []).some((entry) => entry.qc.warnings.length > 0) && (
                        <details className="rounded-lg border border-slate-800 bg-slate-900/40 p-2.5 text-xs text-slate-400">
                            <summary className="cursor-pointer font-medium text-slate-300">
                                Exact-match per-primer details &amp; warnings ({sequenceQc?.primers.length ?? 0})
                            </summary>
                            <div className="mt-2 space-y-2">
                                {(sequenceQc?.primers || []).map((entry) => (
                                    <div key={entry.id || entry.name || entry.qc.sequence} className="rounded border border-slate-800 bg-slate-950/70 p-2.5">
                                        <div className="flex items-center justify-between gap-3">
                                            <div>
                                                <div className="font-medium text-slate-100">{entry.name || 'Primer'}</div>
                                                <div className="mt-0.5 text-xs text-slate-500">
                                                    self {entry.qc.max_self_complement ?? 'unavailable'} • 3′ self {entry.qc.three_prime_self_complement ?? 'unavailable'} • hairpin {entry.qc.max_hairpin_stem ?? 'unavailable'}
                                                    {entry.qc.binding_site_count != null ? ` • sites ${entry.qc.binding_site_count}` : ''}
                                                </div>
                                            </div>
                                            <div className="text-xs text-slate-400">
                                                off-target {entry.qc.off_target_site_count ?? 'unknown (intended site unverified)'}
                                            </div>
                                        </div>
                                        <div className="mt-1.5 break-all font-mono text-xs text-slate-300">{entry.qc.sequence}</div>
                                        {entry.qc.warnings.length > 0 && (
                                            <div className="mt-1.5 rounded border border-amber-800/40 bg-amber-500/10 px-2.5 py-1.5 text-xs text-amber-200">
                                                {entry.qc.warnings.join(' • ')}
                                            </div>
                                        )}
                                    </div>
                                ))}
                            </div>
                        </details>
                    )}
                </>
            )}
            <PrimerThermoSection primers={primers} tmSettings={tmSettings} thermoState={thermoState} />
        </div>
    );
}

export function PrimerLibraryTab({
    librarySearch,
    showFavoritesOnly,
    libraryLoading,
    libraryPrimers,
    libraryHasMore,
    onSearchChange,
    onToggleFavoritesFilter,
    onAddLibraryPrimer,
    onToggleFavorite,
    onDeleteFromLibrary,
    onLoadMore,
}: {
    librarySearch: string;
    showFavoritesOnly: boolean;
    libraryLoading: boolean;
    libraryPrimers: LibraryPrimer[];
    libraryHasMore: boolean;
    onSearchChange: (value: string) => void;
    onToggleFavoritesFilter: () => void;
    onAddLibraryPrimer: (primer: LibraryPrimer) => void;
    onToggleFavorite: (primerId: string) => void;
    onDeleteFromLibrary: (primerId: string) => void;
    onLoadMore: () => void;
}) {
    return (
        <div className="space-y-3">
            <div className="flex gap-2">
                <input
                    type="text"
                    value={librarySearch}
                    onChange={(event) => onSearchChange(event.target.value)}
                    placeholder="Search primers..."
                    className="flex-1 px-2 py-1.5 bg-slate-700 border border-slate-600 rounded text-sm focus:border-blue-500 focus:outline-none"
                />
                <button
                    onClick={onToggleFavoritesFilter}
                    className={`px-2 py-1.5 rounded text-sm transition-colors ${showFavoritesOnly ? 'bg-amber-600 text-white' : 'bg-slate-700 hover:bg-slate-600 text-slate-300'}`}
                    title="Show favorites only"
                >
                    ★
                </button>
            </div>

            {libraryLoading ? (
                <div className="text-center text-slate-500 py-4">Loading...</div>
            ) : libraryPrimers.length === 0 ? (
                <div className="text-center text-slate-500 text-sm py-4">
                    {librarySearch ? 'No matching primers' : 'Library is empty'}
                </div>
            ) : (
                <div className="space-y-1 max-h-64 overflow-y-auto">
                    {libraryPrimers.map((primer) => (
                        <div key={primer.id} className="flex items-center justify-between p-2 bg-slate-700/50 hover:bg-slate-700 rounded transition-colors">
                            <div className="flex-1 min-w-0">
                                <div className="flex items-center gap-2">
                                    <span className={`w-2 h-2 rounded-full ${primer.primer_type === 'reverse' ? 'bg-red-500' : 'bg-emerald-500'}`} />
                                    <span className="text-sm text-slate-200 truncate">{primer.name}</span>
                                    {primer.is_favorite && <span className="text-amber-400 text-xs">★</span>}
                                </div>
                                <div className="text-xs text-slate-400 mt-0.5 font-mono truncate">
                                    {primer.sequence.slice(0, 30)}{primer.length > 30 ? '...' : ''}
                                </div>
                                <div className="text-xs text-slate-500 mt-0.5">
                                    {primer.length} {sequenceUnitLabel(primer.sequence_type || inferSequenceTypeFromSequence(primer.sequence))} • Full-oligo Tm: {primer.tm?.toFixed(1) ?? 'n/a'}°C • GC: {primer.gc_percent?.toFixed(0) ?? 'n/a'}%
                                </div>
                            </div>
                            <div className="flex items-center gap-1 ml-2">
                                <button onClick={() => onAddLibraryPrimer(primer)} className="p-1 hover:bg-blue-600 rounded text-blue-400 hover:text-white" title="Add to sequence">
                                    <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
                                    </svg>
                                </button>
                                <button
                                    onClick={() => onToggleFavorite(primer.id)}
                                    className={`p-1 rounded transition-colors ${primer.is_favorite ? 'text-amber-400 hover:text-amber-300' : 'text-slate-500 hover:text-amber-400'}`}
                                    title="Toggle favorite"
                                >
                                    ★
                                </button>
                                <button onClick={() => onDeleteFromLibrary(primer.id)} className="p-1 hover:bg-red-600 rounded text-slate-400 hover:text-white" title="Delete from library">
                                    <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
                                    </svg>
                                </button>
                            </div>
                        </div>
                    ))}
                </div>
            )}

            {libraryHasMore && (
                <button type="button" disabled={libraryLoading} onClick={onLoadMore} className="rounded bg-slate-700 px-3 py-2 text-slate-200 disabled:opacity-50">
                    Load more primers
                </button>
            )}
            <div className="text-xs text-slate-500 text-center">
                {libraryPrimers.length} primers loaded. Refine search or load more when available.
                Click + to add a library primer to the current construct using the active Tm model.
            </div>
        </div>
    );
}
