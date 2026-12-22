import { useMemo, useState } from 'react';
import type { ActivePanel, SelectionInfo, SequenceData } from '../types';
import { sequenceUnitLabel } from '../utils/nucleotides';

export interface CanvasSelectionHudProps {
    sequenceData: SequenceData;
    selection: SelectionInfo;
    selectionLength: number;
    hasRangeSelection: boolean;
    selectionCoordinateLabel: string;
    readOnly?: boolean;
    onOpenPanel: (panel: ActivePanel) => void;
    onClearSelection: () => void;
}

const COMPLEMENT_DNA: Record<string, string> = {
    A: 'T', T: 'A', C: 'G', G: 'C',
    R: 'Y', Y: 'R', S: 'S', W: 'W', K: 'M', M: 'K',
    B: 'V', V: 'B', D: 'H', H: 'D', N: 'N',
};

const COMPLEMENT_RNA: Record<string, string> = {
    A: 'U', U: 'A', C: 'G', G: 'C',
    R: 'Y', Y: 'R', S: 'S', W: 'W', K: 'M', M: 'K',
    B: 'V', V: 'B', D: 'H', H: 'D', N: 'N',
};

function extractSelectedSequence(sequence: string, selection: SelectionInfo, circular: boolean): string {
    const len = sequence.length;
    if (!len || selection.start === selection.end) return '';
    const start = Math.max(0, Math.min(len, selection.start));
    const end = Math.max(0, Math.min(len, selection.end));
    if (circular && start > end) {
        return sequence.slice(start) + sequence.slice(0, end);
    }
    return sequence.slice(Math.min(start, end), Math.max(start, end));
}

function reverseComplement(seq: string, isRna: boolean): string {
    const table = isRna ? COMPLEMENT_RNA : COMPLEMENT_DNA;
    let out = '';
    for (let i = seq.length - 1; i >= 0; i -= 1) {
        const ch = seq[i].toUpperCase();
        out += table[ch] ?? ch;
    }
    return out;
}

function computeSelectionMetrics(subseq: string): { gcPct: number; quickTm: number | null; aaCount: number } {
    const upper = subseq.toUpperCase();
    const len = upper.length;
    if (len === 0) return { gcPct: 0, quickTm: null, aaCount: 0 };
    let gc = 0;
    let at = 0;
    for (let i = 0; i < len; i += 1) {
        const ch = upper[i];
        if (ch === 'G' || ch === 'C') gc += 1;
        else if (ch === 'A' || ch === 'T' || ch === 'U') at += 1;
    }
    const gcPct = (gc / len) * 100;
    let quickTm: number | null = null;
    if (len > 0 && len <= 10000) {
        quickTm = len < 14
            ? 2 * at + 4 * gc
            : 64.9 + (41 * (gc - 16.4)) / len;
    }
    return {
        gcPct,
        quickTm,
        aaCount: Math.floor(len / 3),
    };
}

export function CanvasSelectionHud({
    sequenceData,
    selection,
    selectionLength,
    hasRangeSelection,
    selectionCoordinateLabel,
    readOnly = false,
    onOpenPanel,
    onClearSelection,
}: CanvasSelectionHudProps) {
    const [copyNotice, setCopyNotice] = useState<string | null>(null);
    const isRna = sequenceData.sequenceType === 'rna';
    const unitLabel = sequenceUnitLabel(isRna ? 'rna' : 'dna');

    const selectedSubseq = useMemo(
        () => (hasRangeSelection ? extractSelectedSequence(sequenceData.sequence, selection, sequenceData.circular) : ''),
        [hasRangeSelection, selection, sequenceData.circular, sequenceData.sequence],
    );

    const metrics = useMemo(() => computeSelectionMetrics(selectedSubseq), [selectedSubseq]);

    const copyText = (text: string, label: string) => {
        if (!text) return;
        const promise = navigator.clipboard?.writeText(text);
        if (!promise) {
            setCopyNotice('Clipboard unavailable');
            return;
        }
        void promise
            .then(() => {
                setCopyNotice(label);
                window.setTimeout(() => setCopyNotice(null), 1500);
            })
            .catch(() => {
                setCopyNotice('Copy failed');
                window.setTimeout(() => setCopyNotice(null), 1500);
            });
    };

    return (
        <div
            data-canvas-selection-hud="true"
            className="flex flex-wrap items-center justify-between gap-2 border-t px-3 py-2 text-xs shadow-lg"
            style={{
                backgroundColor: 'var(--bg-secondary, #1e293b)',
                borderColor: 'var(--border-primary, #334155)',
                color: 'var(--text-primary, #e2e8f0)',
            }}
        >
            <div className="flex flex-wrap items-center gap-3 font-mono">
                {selectionLength === 0 ? (
                    <span>Cursor: {selection.start + 1}</span>
                ) : (
                    <>
                        <span className="font-semibold text-cyan-300">
                            {selectionCoordinateLabel}
                        </span>
                        <span>{selectionLength.toLocaleString()} {unitLabel}</span>
                        <span>GC {metrics.gcPct.toFixed(1)}%</span>
                        {metrics.quickTm !== null && (
                            <span>Tm ~{metrics.quickTm.toFixed(1)}°C</span>
                        )}
                        {metrics.aaCount > 0 && (
                            <span>{metrics.aaCount} aa</span>
                        )}
                    </>
                )}
                {copyNotice && (
                    <span role="status" className="text-emerald-300 font-sans">
                        {copyNotice}
                    </span>
                )}
            </div>

            <div className="flex flex-wrap items-center gap-1.5">
                {hasRangeSelection && (
                    <>
                        <button
                            type="button"
                            onClick={() => copyText(selectedSubseq, 'Copied')}
                            className="rounded-md border border-slate-600 bg-slate-800 px-2 py-1 text-xs text-slate-200 transition-colors hover:bg-slate-700"
                            title="Copy selected sequence"
                        >
                            Copy
                        </button>
                        <button
                            type="button"
                            onClick={() => copyText(reverseComplement(selectedSubseq, isRna), 'Copied RevComp')}
                            className="rounded-md border border-slate-600 bg-slate-800 px-2 py-1 text-xs text-slate-200 transition-colors hover:bg-slate-700"
                            title="Copy reverse complement of selected sequence"
                        >
                            RevComp
                        </button>
                        {!readOnly && (
                            <button
                                type="button"
                                onClick={() => onOpenPanel('primers')}
                                className="rounded-md bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-emerald-500"
                                title="Open Primer Studio for selection"
                            >
                                Primers
                            </button>
                        )}
                        <button
                            type="button"
                            onClick={() => onOpenPanel('assembly')}
                            className="rounded-md bg-indigo-600 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-indigo-500"
                            title="Open Cloning Studio for selection"
                        >
                            Cloning
                        </button>
                        {!isRna && (
                            <button
                                type="button"
                                onClick={() => onOpenPanel('digest')}
                                className="rounded-md bg-cyan-700 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-cyan-600"
                                title="Open Digest & Virtual Gel Studio"
                            >
                                Digest &amp; Gel
                            </button>
                        )}
                        {!readOnly && !isRna && (
                            <button
                                type="button"
                                onClick={() => onOpenPanel('sdm')}
                                className="rounded-md bg-fuchsia-700 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-fuchsia-600"
                                title="Open Mutagenesis (SDM) Studio for selection"
                            >
                                Mutagenesis
                            </button>
                        )}
                        <button
                            type="button"
                            onClick={() => onOpenPanel('align')}
                            className="rounded-md bg-sky-600 px-2.5 py-1 text-xs font-medium text-white transition-colors hover:bg-sky-500"
                            title="Open Alignment Studio for selection"
                        >
                            Align
                        </button>
                    </>
                )}
                <button
                    type="button"
                    onClick={onClearSelection}
                    className="rounded-md border border-slate-600 px-2 py-1 text-xs text-slate-300 transition-colors hover:bg-slate-700"
                    title="Clear current selection"
                >
                    Clear
                </button>
            </div>
        </div>
    );
}

export default CanvasSelectionHud;
