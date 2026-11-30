import { useEffect, useMemo, useRef, type JSX, type MouseEvent } from 'react';
import type { Chain, Residue } from '../utils/pdbUtils';

export interface StructureResidueStripProps {
    chain?: Chain | null;
    sequence: string;
    chainId?: string;
    selectedPositions: ReadonlySet<number>;
    onSelectionChange: (next: Set<number>) => void;
    onResidueFocus?: (info: { seqIndex: number; aa: string; residue?: Residue }) => void;
    disabled?: boolean;
}

interface StripResidueItem {
    seqIndex: number;
    aa: string;
    authorLabel: string;
    residue?: Residue;
    showTick: boolean;
}

function formatAuthorLabel(residue: Residue | undefined, seqIndex: number): string {
    if (!residue) return String(seqIndex);
    return `${residue.resNum}${residue.iCode || ''}`;
}

export function StructureResidueStrip({
    chain,
    sequence,
    chainId,
    selectedPositions,
    onSelectionChange,
    onResidueFocus,
    disabled = false,
}: StructureResidueStripProps): JSX.Element {
    const lastClickedSeqIndexRef = useRef<number | null>(null);
    const resolvedChainId = chainId || chain?.id || 'A';
    const useAuthorChain = Boolean(
        chain &&
        chain.sequence === sequence &&
        chain.residues.length === sequence.length,
    );

    useEffect(() => {
        lastClickedSeqIndexRef.current = null;
    }, [sequence, resolvedChainId, useAuthorChain]);

    const items = useMemo<StripResidueItem[]>(() => {
        if (!sequence) return [];

        if (useAuthorChain && chain) {
            const total = chain.residues.length;
            return chain.residues.map((residue, idx) => {
                const seqIndex = residue.seqIndex ?? (idx + 1);
                const prev = idx > 0 ? chain.residues[idx - 1] : undefined;
                const hasGap = Boolean(
                    prev &&
                    residue.resNum !== prev.resNum &&
                    residue.resNum !== prev.resNum + 1,
                );
                const showTick =
                    idx === 0 ||
                    idx === total - 1 ||
                    seqIndex % 10 === 0 ||
                    residue.resNum % 10 === 0 ||
                    Boolean(residue.iCode) ||
                    hasGap;
                return {
                    seqIndex,
                    aa: residue.aa,
                    authorLabel: formatAuthorLabel(residue, seqIndex),
                    residue,
                    showTick,
                };
            });
        }

        const chars = sequence.split('');
        const total = chars.length;
        return chars.map((ch, idx) => {
            const seqIndex = idx + 1;
            const showTick = idx === 0 || idx === total - 1 || seqIndex % 10 === 0;
            return {
                seqIndex,
                aa: ch.toUpperCase(),
                authorLabel: String(seqIndex),
                residue: undefined,
                showTick,
            };
        });
    }, [chain, sequence, useAuthorChain]);

    const selectedCount = useMemo(() => {
        if (selectedPositions.size === 0 || items.length === 0) return 0;
        let count = 0;
        for (const item of items) {
            if (selectedPositions.has(item.seqIndex)) count += 1;
        }
        return count;
    }, [items, selectedPositions]);

    const handleResidueClick = (item: StripResidueItem, event: MouseEvent<HTMLButtonElement>) => {
        if (disabled) return;
        const next = new Set<number>(selectedPositions);
        const anchor = lastClickedSeqIndexRef.current;

        if (event.shiftKey && anchor !== null) {
            const lo = Math.min(anchor, item.seqIndex);
            const hi = Math.max(anchor, item.seqIndex);
            for (const candidate of items) {
                if (candidate.seqIndex >= lo && candidate.seqIndex <= hi) {
                    next.add(candidate.seqIndex);
                }
            }
        } else if (next.has(item.seqIndex)) {
            next.delete(item.seqIndex);
        } else {
            next.add(item.seqIndex);
        }

        lastClickedSeqIndexRef.current = item.seqIndex;
        onSelectionChange(next);
        onResidueFocus?.({
            seqIndex: item.seqIndex,
            aa: item.aa,
            residue: item.residue,
        });
    };

    const handleClearSelection = () => {
        if (disabled) return;
        lastClickedSeqIndexRef.current = null;
        onSelectionChange(new Set<number>());
    };

    return (
        <div
            className="min-w-0 max-w-full overflow-x-hidden rounded-xl border border-slate-700 bg-slate-900/50 p-3 space-y-2"
            data-testid="structure-residue-strip"
        >
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex flex-wrap items-center gap-2 min-w-0">
                    <span className="inline-flex items-center rounded-md border border-slate-600 bg-slate-800 px-2 py-0.5 font-semibold text-slate-100">
                        Chain {resolvedChainId}
                    </span>
                    <span className="text-slate-300">
                        {items.length} {items.length === 1 ? 'residue' : 'residues'}
                    </span>
                    <span
                        className="inline-flex items-center rounded-full border border-blue-500/30 bg-blue-500/10 px-2 py-0.5 text-[11px] font-medium text-blue-200"
                        data-testid="residue-strip-selected-count"
                    >
                        {selectedCount} selected
                    </span>
                    {useAuthorChain && (
                        <span className="text-[11px] text-slate-400">
                            Author numbering
                        </span>
                    )}
                </div>
                <div className="flex items-center gap-2">
                    <span className="hidden sm:inline text-[11px] text-slate-400">
                        Click to toggle · Shift+Click range
                    </span>
                    <button
                        type="button"
                        onClick={handleClearSelection}
                        disabled={disabled || selectedPositions.size === 0}
                        className="inline-flex items-center rounded-md border border-slate-600 bg-slate-800/80 px-2 py-1 text-[11px] font-medium text-slate-200 hover:bg-slate-700 hover:text-white disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                    >
                        Clear selection
                    </button>
                </div>
            </div>

            {items.length === 0 ? (
                <div className="rounded-lg border border-slate-800 bg-slate-950/40 px-3 py-2 text-xs text-slate-400">
                    No residues available for selection.
                </div>
            ) : (
                <div
                    className="flex flex-wrap gap-1 max-h-44 overflow-y-auto overflow-x-hidden rounded-lg border border-slate-700/70 bg-slate-950/50 p-2"
                    role="group"
                    aria-label={`Chain ${resolvedChainId} residue strip`}
                >
                    {items.map((item) => {
                        const isSelected = selectedPositions.has(item.seqIndex);
                        const title = `${item.aa}${item.authorLabel} (seq ${item.seqIndex})`;
                        return (
                            <div
                                key={item.seqIndex}
                                className="flex flex-col items-center shrink-0"
                            >
                                <span
                                    className={`text-[9px] leading-tight font-mono select-none ${
                                        item.showTick ? 'text-slate-400' : 'text-transparent'
                                    }`}
                                    aria-hidden="true"
                                    data-tick={item.showTick ? item.authorLabel : undefined}
                                >
                                    {item.showTick ? item.authorLabel : '.'}
                                </span>
                                <button
                                    type="button"
                                    aria-pressed={isSelected}
                                    data-seq-index={item.seqIndex}
                                    data-author-res={item.authorLabel}
                                    title={title}
                                    disabled={disabled}
                                    onClick={(event) => handleResidueClick(item, event)}
                                    className={`min-w-[1.75rem] h-7 px-1 rounded border font-mono text-xs font-semibold flex items-center justify-center transition-colors focus:outline-none focus:ring-1 focus:ring-blue-400 disabled:opacity-50 disabled:cursor-not-allowed ${
                                        isSelected
                                            ? 'bg-blue-600 border-blue-400 text-white shadow-sm'
                                            : 'bg-slate-800/90 border-slate-700 text-slate-200 hover:bg-slate-700 hover:border-slate-500 hover:text-white'
                                    }`}
                                >
                                    {item.aa}
                                </button>
                            </div>
                        );
                    })}
                </div>
            )}
        </div>
    );
}
