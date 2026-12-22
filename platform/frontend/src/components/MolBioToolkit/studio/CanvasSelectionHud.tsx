import { useEffect, useMemo, useState } from 'react';
import { api, type PrimerTmResult } from '../../../lib/api';
import type { ActivePanel, SelectionInfo, SequenceData } from '../types';
import { calculateGcPercentPrecise, cleanNucleotideSequence, sequenceUnitLabel } from '../utils/nucleotides';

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
    const gcPct = calculateGcPercentPrecise(upper);
    const gcWeight = (gcPct / 100) * len;
    const atWeight = Math.max(0, len - gcWeight);
    let quickTm: number | null = null;
    if (len > 0 && len <= 10000) {
        quickTm = len < 14
            ? 2 * atWeight + 4 * gcWeight
            : 64.9 + (41 * (gcWeight - 16.4)) / len;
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
    const [nnTmState, setNnTmState] = useState<{ key: string; tm: number; algorithmLabel?: string } | null>(null);
    const isRna = sequenceData.sequenceType === 'rna';
    const sequenceType: 'dna' | 'rna' = isRna ? 'rna' : 'dna';
    const unitLabel = sequenceUnitLabel(sequenceType);

    const selectedSubseq = useMemo(
        () => (hasRangeSelection ? extractSelectedSequence(sequenceData.sequence, selection, sequenceData.circular) : ''),
        [hasRangeSelection, selection, sequenceData.circular, sequenceData.sequence],
    );

    const cleanedSubseq = useMemo(() => cleanNucleotideSequence(selectedSubseq), [selectedSubseq]);
    const metrics = useMemo(() => computeSelectionMetrics(selectedSubseq), [selectedSubseq]);

    const tmQueryKey = hasRangeSelection && cleanedSubseq.length >= 6 && cleanedSubseq.length <= 120
        ? `${sequenceType}:${cleanedSubseq}`
        : '';

    useEffect(() => {
        if (!tmQueryKey) return;
        let cancelled = false;
        const controller = new AbortController();
        const timer = window.setTimeout(() => {
            void api.post<PrimerTmResult[]>(
                '/api/molbio/primer-tm/calculate',
                {
                    schema_version: 'primer-tm-batch-v1',
                    primers: [
                        {
                            schema_version: 'primer-tm-input-v1',
                            sequence: cleanedSubseq,
                            sequence_type: sequenceType,
                        },
                    ],
                },
                { signal: controller.signal },
            )
                .then((response) => {
                    if (cancelled || controller.signal.aborted) return;
                    const first = Array.isArray(response.data) ? response.data[0] : null;
                    if (first && typeof first.tm === 'number' && Number.isFinite(first.tm)) {
                        setNnTmState({
                            key: tmQueryKey,
                            tm: first.tm,
                            algorithmLabel: first.algorithm_label,
                        });
                    }
                })
                .catch(() => {
                    // Silently keep the quick Tm estimate when offline, aborted, or unavailable.
                });
        }, 250);
        return () => {
            cancelled = true;
            window.clearTimeout(timer);
            controller.abort();
        };
    }, [cleanedSubseq, sequenceType, tmQueryKey]);

    const resolvedNnTm = nnTmState && nnTmState.key === tmQueryKey ? nnTmState.tm : null;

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
            className="sticky bottom-0 z-20 flex flex-wrap items-center justify-between gap-2 border-t px-3 py-2 text-xs shadow-lg"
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
                        {resolvedNnTm !== null ? (
                            <span
                                data-selection-tm-source="nn"
                                title={nnTmState?.algorithmLabel ? `Biopython nearest-neighbor Tm (${nnTmState.algorithmLabel})` : 'Biopython nearest-neighbor Tm'}
                            >
                                Tm_NN {resolvedNnTm.toFixed(1)}°C
                            </span>
                        ) : metrics.quickTm !== null ? (
                            <span
                                data-selection-tm-source="estimate"
                                title={cleanedSubseq.length > 120 ? 'Quick estimate (oligo Tm_NN applies to 6–120 bases)' : 'Quick Tm estimate'}
                            >
                                Tm ~{metrics.quickTm.toFixed(1)}°C
                            </span>
                        ) : null}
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
