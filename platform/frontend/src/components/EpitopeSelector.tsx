/**
 * EpitopeSelector Component
 * Interactive grid for selecting epitope residues on antigen chains
 * 
 * Features:
 * - Click to toggle single residue
 * - Shift+click for range selection
 * - Ctrl+click for add/remove individual residues
 * - Color-coded by chain
 */

import { useState, useCallback, useMemo } from 'react';
import type { Chain, Residue } from '../utils/pdbUtils';

export const canonicalResidueKey = (
    r: Pick<Residue, 'resNum' | 'iCode'> & { chainId?: string },
    fallbackChainId?: string,
): string => `${r.chainId || fallbackChainId || ''}:${r.resNum}${r.iCode || ''}`;

export const compactResidueKey = (
    r: Pick<Residue, 'resNum' | 'iCode'> & { chainId?: string },
    fallbackChainId?: string,
): string => `${r.chainId || fallbackChainId || ''}${r.resNum}${r.iCode || ''}`;

export function buildUnambiguousCompactKeySet(chains: readonly Chain[]): Set<string> {
    const seenCanonical = new Set<string>();
    const compactCounts = new Map<string, number>();
    for (const chain of chains) {
        for (const residue of chain.residues) {
            const chainId = residue.chainId || chain.id;
            const canonical = canonicalResidueKey(residue, chainId);
            if (seenCanonical.has(canonical)) continue;
            seenCanonical.add(canonical);
            if (/^[0-9]/.test(chainId)) continue;
            const compact = compactResidueKey(residue, chainId);
            compactCounts.set(compact, (compactCounts.get(compact) ?? 0) + 1);
        }
    }
    const unambiguous = new Set<string>();
    for (const [compact, count] of compactCounts.entries()) {
        if (count === 1) unambiguous.add(compact);
    }
    return unambiguous;
}

export function isResidueSelected(
    residue: Pick<Residue, 'resNum' | 'iCode'> & { chainId?: string },
    selectedResidues: ReadonlySet<string>,
    unambiguousCompactKeys: ReadonlySet<string>,
    fallbackChainId?: string,
): boolean {
    if (selectedResidues.has(canonicalResidueKey(residue, fallbackChainId))) return true;
    const compact = compactResidueKey(residue, fallbackChainId);
    return unambiguousCompactKeys.has(compact) && selectedResidues.has(compact);
}

const extractChainIdFromKey = (key: string): string => {
    const trimmed = key.trim();
    if (trimmed.includes(':')) return trimmed.split(':')[0].trim() || trimmed[0] || '';
    const match = /^([A-Za-z_][A-Za-z0-9_]*?)-?[0-9]/.exec(trimmed);
    return match ? match[1] : trimmed[0] || '';
};

// Chain colors for visual distinction
const CHAIN_COLORS: Record<string, { bg: string; border: string; text: string }> = {
    'A': { bg: 'bg-blue-500/20', border: 'border-blue-500', text: 'text-blue-400' },
    'B': { bg: 'bg-emerald-500/20', border: 'border-emerald-500', text: 'text-emerald-400' },
    'C': { bg: 'bg-amber-500/20', border: 'border-amber-500', text: 'text-amber-400' },
    'D': { bg: 'bg-accent/20', border: 'border-accent', text: 'text-accent' },
    'E': { bg: 'bg-rose-500/20', border: 'border-rose-500', text: 'text-rose-400' },
    'F': { bg: 'bg-cyan-500/20', border: 'border-cyan-500', text: 'text-cyan-400' },
};

const DEFAULT_CHAIN_COLOR = { bg: 'bg-slate-500/20', border: 'border-slate-500', text: 'text-slate-400' };

interface EpitopeSelectorProps {
    chains: Chain[];
    selectedResidues: Set<string>;  // Set of "A45", "B100", etc.
    onSelectionChange: (residues: Set<string>) => void;
    activeChain?: string;  // Optional: limit to single chain
    selectedLabel?: string;
}

export function EpitopeSelector({
    chains,
    selectedResidues,
    onSelectionChange,
    activeChain,
    selectedLabel = 'Selected Residues',
}: EpitopeSelectorProps) {
    const [lastClickedResidue, setLastClickedResidue] = useState<string | null>(null);

    // Filter chains if activeChain is specified
    const displayChains = useMemo(() =>
        activeChain ? chains.filter(c => c.id === activeChain) : chains,
        [chains, activeChain]
    );

    // Get all residues flat list for range selection
    const allResidues = useMemo(() =>
        displayChains.flatMap(chain => chain.residues.map(residue => (
            residue.chainId ? residue : { ...residue, chainId: chain.id }
        ))),
        [displayChains]
    );

    const unambiguousCompactKeys = useMemo(() => buildUnambiguousCompactKeySet(chains), [chains]);

    // Create canonical residue key (chain:resNum[iCode])
    const getResKey = (r: Residue, chainId?: string) => canonicalResidueKey(r, chainId);

    // Handle residue click
    const handleResidueClick = useCallback((residue: Residue, chainId: string, event: React.MouseEvent) => {
        const key = getResKey(residue, chainId);
        const compact = compactResidueKey(residue, chainId);
        const newSelection = new Set(selectedResidues);
        const clearLegacyAlias = (r: Residue, fallbackChain?: string) => {
            const legacy = compactResidueKey(r, fallbackChain);
            if (unambiguousCompactKeys.has(legacy)) {
                newSelection.delete(legacy);
            }
        };

        if (event.shiftKey && lastClickedResidue) {
            // Range selection: select all between last clicked and current
            const lastIdx = allResidues.findIndex(r => getResKey(r) === lastClickedResidue);
            const currIdx = allResidues.findIndex(r => getResKey(r) === key);

            if (lastIdx !== -1 && currIdx !== -1) {
                const start = Math.min(lastIdx, currIdx);
                const end = Math.max(lastIdx, currIdx);

                for (let i = start; i <= end; i++) {
                    clearLegacyAlias(allResidues[i]);
                    newSelection.add(getResKey(allResidues[i]));
                }
            }
        } else if (event.ctrlKey || event.metaKey) {
            // Toggle single residue (add or remove)
            if (isResidueSelected(residue, newSelection, unambiguousCompactKeys, chainId)) {
                newSelection.delete(key);
                if (unambiguousCompactKeys.has(compact)) newSelection.delete(compact);
            } else {
                if (unambiguousCompactKeys.has(compact)) newSelection.delete(compact);
                newSelection.add(key);
            }
        } else {
            // Regular click: toggle single residue
            if (isResidueSelected(residue, newSelection, unambiguousCompactKeys, chainId)) {
                newSelection.delete(key);
                if (unambiguousCompactKeys.has(compact)) newSelection.delete(compact);
            } else {
                if (unambiguousCompactKeys.has(compact)) newSelection.delete(compact);
                newSelection.add(key);
            }
        }

        setLastClickedResidue(key);
        onSelectionChange(newSelection);
    }, [selectedResidues, lastClickedResidue, allResidues, unambiguousCompactKeys, onSelectionChange]);

    // Get chain color
    const getChainColors = (chainId: string) => CHAIN_COLORS[chainId] || DEFAULT_CHAIN_COLOR;

    // Clear selection
    const handleClearSelection = () => {
        onSelectionChange(new Set());
        setLastClickedResidue(null);
    };

    if (displayChains.length === 0) {
        return (
            <div className="p-8 border border-dashed border-slate-700 rounded-lg text-center text-slate-500 text-sm">
                Upload a PDB file to select epitope residues
            </div>
        );
    }

    return (
        <div className="space-y-4">
            {/* Selection Controls */}
            <div className="flex justify-between items-center">
                <div className="flex items-center gap-4">
                    <span className="text-sm text-[var(--text-secondary)]">
                        <span className="text-emerald-400 font-bold">{selectedResidues.size}</span> residues selected
                    </span>
                    <div className="text-xs text-[var(--text-secondary)]">
                        Click: toggle • Shift+Click: range • Ctrl+Click: add/remove
                    </div>
                </div>
                {selectedResidues.size > 0 && (
                    <button
                        type="button"
                        onClick={handleClearSelection}
                        className="text-xs text-red-400 hover:text-red-300 px-2 py-1 rounded hover:bg-red-500/10 transition-colors"
                    >
                        Clear Selection
                    </button>
                )}
            </div>

            {/* Chain Legend */}
            <div className="flex flex-wrap gap-2">
                {displayChains.map(chain => {
                    const colors = getChainColors(chain.id);
                    const chainSelectedCount = chain.residues.filter(r => isResidueSelected(r, selectedResidues, unambiguousCompactKeys, chain.id)).length;
                    return (
                        <div
                            key={chain.id}
                            className={`px-3 py-1.5 rounded-lg border ${colors.bg} ${colors.border} ${colors.text} text-sm flex items-center gap-2`}
                        >
                            <span className="font-bold">Chain {chain.id}</span>
                            <span className="text-xs opacity-70">({chain.length} aa)</span>
                            {chainSelectedCount > 0 && (
                                <span className="bg-white/20 px-1.5 py-0.5 rounded text-xs">
                                    {chainSelectedCount} sel
                                </span>
                            )}
                        </div>
                    );
                })}
            </div>

            {/* Residue Grid per Chain */}
            {displayChains.map(chain => {
                const colors = getChainColors(chain.id);
                const firstResNum = chain.residues[0]?.resNum ?? 1;
                return (
                    <div key={chain.id} className="space-y-2">
                        <div className={`text-xs font-medium ${colors.text} flex items-center gap-2`}>
                            Chain {chain.id}
                            <span className="text-slate-500 font-normal">
                                (residues {firstResNum}–{chain.residues[chain.residues.length - 1]?.resNum ?? firstResNum})
                            </span>
                        </div>
                        <div className="flex max-h-[52vh] flex-wrap gap-x-0.5 gap-y-4 overflow-auto rounded-lg border border-[var(--border-color)] bg-[var(--bg-primary)] px-3 pb-3 pt-5 pr-2 font-mono text-sm leading-none">
                            {chain.residues.map((residue) => {
                                const key = getResKey(residue, chain.id);
                                const isSelected = isResidueSelected(residue, selectedResidues, unambiguousCompactKeys, chain.id);

                                return (
                                    <div key={key} className="relative group">
                                        {/* Position Marker - shows PDB residue number for every AA */}
                                        <div className="absolute -top-3.5 left-1/2 -translate-x-1/2 text-[9px] text-[var(--text-secondary)] select-none whitespace-nowrap">
                                            {residue.resNum}{residue.iCode || ''}
                                        </div>

                                        <button
                                            type="button"
                                            data-residue-key={key}
                                            aria-label={`${chain.id}${residue.resNum}${residue.iCode || ''} (${residue.resName})`}
                                            aria-pressed={isSelected}
                                            onClick={(e) => handleResidueClick(residue, chain.id, e)}
                                            className={`w-6 h-6 flex items-center justify-center rounded text-xs transition-colors border ${isSelected
                                                ? 'bg-accent border-accent text-[var(--text-on-accent)] ring-1 ring-accent'
                                                : 'bg-[var(--surface-control)] border-transparent text-[var(--text-primary)] hover:border-accent'
                                                }`}
                                            title={`${chain.id}${residue.resNum}${residue.iCode || ''} (${residue.resName})`}
                                        >
                                            {residue.aa}
                                        </button>

                                        {/* Selection indicator */}
                                        {isSelected && (
                                            <div className="absolute -bottom-1 left-1/2 -translate-x-1/2 w-0.5 h-0.5 rounded-full bg-current" />
                                        )}
                                    </div>
                                );
                            })}
                        </div>
                        {chain.residues.length > 120 && (
                            <div className="text-[11px] text-slate-500">
                                Scroll inside the residue grid to inspect the full chain without pushing the rest of the redesign controls off screen.
                            </div>
                        )}
                    </div>
                );
            })}

            {/* Selected Residues Summary */}
            {selectedResidues.size > 0 && (
                <div className="bg-[var(--bg-primary)] rounded-lg p-3 border border-[var(--border-color)]">
                    <div className="text-xs text-[var(--text-secondary)] mb-2">{selectedLabel}:</div>
                    <div className="flex flex-wrap gap-1">
                        {Array.from(selectedResidues).sort().map(key => {
                            const chainId = extractChainIdFromKey(key);
                            const colors = getChainColors(chainId);
                            return (
                                <span
                                    key={key}
                                    className={`px-2 py-0.5 rounded text-xs ${colors.bg} ${colors.text} border ${colors.border}`}
                                >
                                    {key}
                                </span>
                            );
                        })}
                    </div>
                </div>
            )}
        </div>
    );
}

export default EpitopeSelector;
