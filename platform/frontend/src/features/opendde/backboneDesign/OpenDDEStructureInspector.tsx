import { useEffect, useMemo, useRef, useState } from 'react';
import EpitopeMolstarViewer from '../../../components/EpitopeMolstarViewer';
import {
    EpitopeSelector,
    buildUnambiguousCompactKeySet,
    canonicalResidueKey,
    compactResidueKey,
} from '../../../components/EpitopeSelector';
import { createBC2SourceSession, type BC2Document } from '../../../lib/bindcraft2StructureInputs';
import type { OpenDDEBackboneEntityLegendItem } from './OpenDDEBackboneDesignModel';

export interface OpenDDEStructureInspectorProps {
    role: 'target' | 'motif';
    path: string;
    initialDocument?: BC2Document | null;
    modelNumber?: number;
    onModelNumberChange?: (modelNumber: number | undefined) => void;
    entityLegend: OpenDDEBackboneEntityLegendItem[];
    currentTargetChains?: string;
    onAddTargetChains?: (chainsCsv: string) => void;
    onAddDistanceSiteConstraint?: (byChainPositions: Record<string, number[]>, chainIds: string[]) => void;
    onAddTfgEpitopeConstraint?: (byChainPositions: Record<string, number[]>, chainIds: string[]) => void;
    onApplyMotifContig?: (contig: string) => void;
}

const STRUCTURE_EXT = /\.(pdb|ent|cif|mmcif)$/i;

export interface AuthorResidueRef {
    resNum: number;
    iCode: string;
}

export function parseResidueKey(key: string): { chain: string; resNum: number; iCode: string } | null {
    const trimmed = key.trim();
    const explicit = /^([^:]+):(-?[0-9]+)([A-Za-z]?)$/.exec(trimmed);
    if (explicit) {
        const chain = explicit[1].trim();
        const resNum = Number(explicit[2]);
        if (!chain || !Number.isSafeInteger(resNum)) return null;
        return { chain, resNum, iCode: explicit[3] || '' };
    }
    const compact = /^([A-Za-z_][A-Za-z0-9_]*?)(-?[0-9]+)([A-Za-z]?)$/.exec(trimmed);
    if (compact) {
        const chain = compact[1].trim();
        const resNum = Number(compact[2]);
        if (!chain || !Number.isSafeInteger(resNum)) return null;
        return { chain, resNum, iCode: compact[3] || '' };
    }
    return null;
}

const formatContigChainPrefix = (chain: string): string => (/^[A-Za-z]$/.test(chain) ? chain : `${chain}:`);

export function formatContigSpans(
    byChain: Map<string, Array<number | AuthorResidueRef>>,
    chainOrder?: Map<string, readonly AuthorResidueRef[]>,
): string {
    const parts: string[] = [];
    for (const [chain, rawEntries] of byChain.entries()) {
        const prefix = formatContigChainPrefix(chain);
        const orderLookup = new Map<string, number>();
        const orderedChain = chainOrder?.get(chain);
        if (orderedChain) {
            orderedChain.forEach((entry, idx) => {
                orderLookup.set(`${entry.resNum}:${entry.iCode || ''}`, idx);
            });
        }
        const deduped = new Map<string, AuthorResidueRef>();
        for (const raw of rawEntries) {
            const ref: AuthorResidueRef = typeof raw === 'number'
                ? { resNum: raw, iCode: '' }
                : { resNum: raw.resNum, iCode: (raw.iCode || '').trim() };
            if (!Number.isInteger(ref.resNum)) continue;
            const dedupeKey = `${ref.resNum}:${ref.iCode}`;
            if (!deduped.has(dedupeKey)) deduped.set(dedupeKey, ref);
        }
        const sorted = [...deduped.values()].sort((a, b) => {
            const idxA = orderLookup.get(`${a.resNum}:${a.iCode}`);
            const idxB = orderLookup.get(`${b.resNum}:${b.iCode}`);
            if (idxA !== undefined && idxB !== undefined) return idxA - idxB;
            if (a.resNum !== b.resNum) return a.resNum - b.resNum;
            return a.iCode.localeCompare(b.iCode);
        });
        if (sorted.length === 0) continue;

        const areAdjacent = (prev: AuthorResidueRef, curr: AuthorResidueRef): boolean => {
            const idxPrev = orderLookup.get(`${prev.resNum}:${prev.iCode}`);
            const idxCurr = orderLookup.get(`${curr.resNum}:${curr.iCode}`);
            if (idxPrev !== undefined && idxCurr !== undefined && idxCurr !== idxPrev + 1) {
                return false;
            }
            if (prev.resNum === curr.resNum && prev.iCode !== curr.iCode) return true;
            if (curr.resNum === prev.resNum + 1) return true;
            return false;
        };

        const blocks: AuthorResidueRef[][] = [];
        for (const ref of sorted) {
            const currentBlock = blocks[blocks.length - 1];
            if (currentBlock && areAdjacent(currentBlock[currentBlock.length - 1], ref)) {
                currentBlock.push(ref);
            } else {
                blocks.push([ref]);
            }
        }

        for (const block of blocks) {
            const blockTokens: string[] = [];
            let i = 0;
            while (i < block.length) {
                const first = block[i];
                if (first.iCode) {
                    blockTokens.push(`${prefix}${first.resNum}${first.iCode}`);
                    i += 1;
                    continue;
                }
                let end = first.resNum;
                let j = i + 1;
                while (j < block.length && !block[j].iCode && block[j].resNum === end + 1) {
                    end = block[j].resNum;
                    j += 1;
                }
                blockTokens.push(first.resNum === end ? `${prefix}${first.resNum}` : `${prefix}${first.resNum}-${end}`);
                i = j;
            }
            parts.push(blockTokens.join('/'));
        }
    }
    return parts.length > 0 ? `10/${parts.join('/10/')}/10` : '';
}

export function OpenDDEStructureInspector({
    role, path, initialDocument, modelNumber, onModelNumberChange, entityLegend: _entityLegend, currentTargetChains = '',
    onAddTargetChains, onAddDistanceSiteConstraint, onAddTfgEpitopeConstraint, onApplyMotifContig,
}: OpenDDEStructureInspectorProps) {
    const trimmedPath = path.trim();
    const [session] = useState(createBC2SourceSession);
    const [document, setDocument] = useState<BC2Document | null>(() =>
        initialDocument && initialDocument.source?.path === trimmedPath ? initialDocument : null,
    );
    const [loadedPath, setLoadedPath] = useState<string | null>(() =>
        initialDocument && initialDocument.source?.path === trimmedPath ? trimmedPath : null,
    );
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [selectedModelNumber, setSelectedModelNumber] = useState<number | null>(() =>
        modelNumber ?? (initialDocument && initialDocument.source?.path === trimmedPath ? (initialDocument.models[0]?.number ?? null) : null),
    );
    const [selectedResidues, setSelectedResidues] = useState<Set<string>>(() => new Set());
    const [showViewer, setShowViewer] = useState(true);
    const epochRef = useRef(0);
    const modelNumberRef = useRef(modelNumber);
    modelNumberRef.current = modelNumber;
    const onModelNumberChangeRef = useRef(onModelNumberChange);
    onModelNumberChangeRef.current = onModelNumberChange;

    useEffect(() => {
        const token = ++epochRef.current;
        setSelectedResidues(new Set());
        setError(null);
        if (!trimmedPath || !STRUCTURE_EXT.test(trimmedPath)) {
            setDocument(null); setLoadedPath(null); setSelectedModelNumber(null); setLoading(false); return;
        }
        const resolveInitialModel = (doc: BC2Document): number | null => {
            const preferred = modelNumberRef.current;
            if (preferred !== undefined && doc.models.some((m) => m.number === preferred)) {
                return preferred;
            }
            return doc.models[0]?.number ?? null;
        };
        if (initialDocument && initialDocument.source?.path === trimmedPath) {
            const resolved = resolveInitialModel(initialDocument);
            setDocument(initialDocument);
            setLoadedPath(trimmedPath);
            setSelectedModelNumber(resolved);
            setLoading(false);
            if (modelNumberRef.current === undefined && resolved !== null && resolved !== 1) {
                onModelNumberChangeRef.current?.(resolved);
            }
            return;
        }
        setDocument(null);
        setLoadedPath(null);
        setSelectedModelNumber(null);
        setLoading(true);
        void session.read({ name: trimmedPath, path: trimmedPath }).then((doc) => {
            if (epochRef.current !== token) return;
            const resolved = resolveInitialModel(doc);
            setDocument(doc);
            setLoadedPath(trimmedPath);
            setSelectedModelNumber(resolved);
            setLoading(false);
            if (modelNumberRef.current === undefined && resolved !== null && resolved !== 1) {
                onModelNumberChangeRef.current?.(resolved);
            }
        }).catch((err) => {
            if (epochRef.current !== token) return;
            setDocument(null); setLoadedPath(null); setSelectedModelNumber(null); setLoading(false);
            setError(err instanceof Error ? err.message : String(err));
        });
        return () => { epochRef.current += 1; };
    }, [trimmedPath, initialDocument, session]);

    useEffect(() => {
        if (modelNumber === undefined || !document || loadedPath !== trimmedPath) return;
        if (document.models.some((m) => m.number === modelNumber)) {
            setSelectedModelNumber(modelNumber);
        }
    }, [modelNumber, document, loadedPath, trimmedPath]);

    const isCurrentDocument = Boolean(document && loadedPath === trimmedPath && !loading);

    const activeModel = useMemo(() => {
        if (!isCurrentDocument || !document || document.models.length === 0) return null;
        return document.models.find((m) => m.number === selectedModelNumber) ?? document.models[0];
    }, [isCurrentDocument, document, selectedModelNumber]);

    const unambiguousCompactKeys = useMemo(
        () => buildUnambiguousCompactKeySet(activeModel?.chains ?? []),
        [activeModel],
    );

    const parsedSelection = useMemo(() => {
        const byChainAuthor = new Map<string, AuthorResidueRef[]>();
        const byChainSeq = new Map<string, Set<number>>();
        const chainIndexLookup = new Map<string, Map<string, number>>();
        const chainOrder = new Map<string, AuthorResidueRef[]>();
        for (const chain of activeModel?.chains ?? []) {
            const map = new Map<string, number>();
            const ordered: AuthorResidueRef[] = [];
            chain.residues.forEach((res, idx) => {
                const iCode = res.iCode || '';
                map.set(`${res.resNum}:${iCode}`, idx + 1);
                if (!iCode && !map.has(`${res.resNum}:`)) map.set(`${res.resNum}:`, idx + 1);
                ordered.push({ resNum: res.resNum, iCode });
            });
            chainIndexLookup.set(chain.id, map);
            chainOrder.set(chain.id, ordered);
        }
        const allPositions = new Set<number>();
        for (const key of selectedResidues) {
            const parsed = parseResidueKey(key);
            if (!parsed) continue;
            const authorList = byChainAuthor.get(parsed.chain) ?? [];
            authorList.push({ resNum: parsed.resNum, iCode: parsed.iCode });
            byChainAuthor.set(parsed.chain, authorList);
            const chainMap = chainIndexLookup.get(parsed.chain);
            const mappedSeqPos = chainMap?.get(`${parsed.resNum}:${parsed.iCode}`);
            const seqPos = mappedSeqPos !== undefined ? mappedSeqPos : (!chainMap && parsed.resNum >= 1 ? parsed.resNum : -1);
            if (Number.isInteger(seqPos) && seqPos >= 1) {
                const seqSet = byChainSeq.get(parsed.chain) ?? new Set<number>();
                seqSet.add(seqPos);
                byChainSeq.set(parsed.chain, seqSet);
                allPositions.add(seqPos);
            }
        }
        const byChainSeqRecord: Record<string, number[]> = {};
        for (const [chain, set] of byChainSeq.entries()) {
            byChainSeqRecord[chain] = [...set].filter((n) => Number.isInteger(n) && n >= 1).sort((a, b) => a - b);
        }
        const selectedCount = [...byChainAuthor.values()].reduce((sum, list) => sum + list.length, 0);
        return {
            chains: [...byChainAuthor.keys()],
            byChain: byChainAuthor,
            chainOrder,
            byChainSeq: byChainSeqRecord,
            positions: [...allPositions].sort((a, b) => a - b),
            selectedCount,
        };
    }, [selectedResidues, activeModel]);

    if (!trimmedPath || !STRUCTURE_EXT.test(trimmedPath)) return null;

    const toggleResidue = (residueKey: string) => {
        if (loading || !isCurrentDocument) return;
        const parsed = parseResidueKey(residueKey);
        const canonical = parsed ? canonicalResidueKey({ chainId: parsed.chain, resNum: parsed.resNum, iCode: parsed.iCode }) : residueKey;
        const compact = parsed ? compactResidueKey({ chainId: parsed.chain, resNum: parsed.resNum, iCode: parsed.iCode }) : null;
        setSelectedResidues((previous) => {
            const next = new Set(previous);
            const hasLegacy = Boolean(compact && unambiguousCompactKeys.has(compact) && next.has(compact));
            if (next.has(canonical) || hasLegacy) {
                next.delete(canonical);
                if (compact && unambiguousCompactKeys.has(compact)) next.delete(compact);
            } else {
                if (compact && unambiguousCompactKeys.has(compact)) next.delete(compact);
                next.add(canonical);
            }
            return next;
        });
    };


    const mergeChainsCsv = (addChains: string[]) => {
        const existing = currentTargetChains.split(',').map((c) => c.trim()).filter(Boolean);
        return [...new Set([...existing, ...addChains])].join(',');
    };

    return (
        <div className="space-y-3 rounded border border-slate-700/70 bg-slate-900/40 p-3 text-xs" data-testid={`opendde-${role}-structure-inspector`}>
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <span className="font-semibold">{role === 'target' ? 'Target Structure Inspection (Mol*)' : 'Motif Structure Inspection (Mol*)'}</span>
                    <span className="ml-2 opacity-75 break-all">{trimmedPath}</span>
                </div>
                <button type="button" className="rounded border px-2 py-0.5 text-[11px]" onClick={() => setShowViewer((v) => !v)}>{showViewer ? 'Hide 3D viewer' : 'Show 3D viewer'}</button>
            </div>
            {loading && <p role="status" className="opacity-75">Loading structure for Mol* inspection...</p>}
            {error && <p role="alert" className="text-amber-300">Structure preview unavailable: {error}</p>}
            {isCurrentDocument && document && activeModel && (
                <div className="space-y-3">
                    {document.models.length > 1 && (
                        <label className="block">
                            <span>Conformation / MODEL ({document.models.length} models)</span>
                            <select aria-label="OpenDDE inspected structure model" className="mt-1 w-full max-w-xs rounded border px-2 py-1" value={activeModel.number} onChange={(e) => { const nextModel = Number(e.target.value); setSelectedModelNumber(nextModel); setSelectedResidues(new Set()); onModelNumberChange?.(nextModel); }}>
                                {document.models.map((model) => <option key={model.number} value={model.number}>Model {model.number} ({model.chains.map((c) => c.id).join(', ') || 'no chains'})</option>)}
                            </select>
                        </label>
                    )}
                    {activeModel.chains.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5">
                            <span className="opacity-80">Detected chains:</span>
                            {activeModel.chains.map((chain) => (
                                <button key={chain.id} type="button" disabled={loading || !isCurrentDocument} aria-label={`Add chain ${chain.id} to target chains`} className="rounded border border-indigo-500/40 bg-indigo-950/40 px-2 py-0.5 text-[11px] hover:bg-indigo-900/50 disabled:opacity-50" onClick={() => { if (loading || !isCurrentDocument) return; onAddTargetChains?.(mergeChainsCsv([chain.id])); }}>Chain {chain.id} ({chain.residues.length} aa)</button>
                            ))}
                        </div>
                    )}
                    {showViewer && document.format !== 'fasta' && (
                        <div data-testid={`opendde-${role}-molstar-viewer`}>
                            <EpitopeMolstarViewer pdbData={activeModel.content} format={document.format === 'cif' ? 'cif' : 'pdb'} documentId={`${trimmedPath}:model-${activeModel.number}`} defaultFullView={false} selectedResidues={selectedResidues} onResidueClick={toggleResidue} />
                        </div>
                    )}
                    <EpitopeSelector chains={activeModel.chains} selectedResidues={selectedResidues} onSelectionChange={setSelectedResidues} selectedLabel={role === 'target' ? 'Selected target residues' : 'Selected motif residues'} />
                    {parsedSelection.selectedCount > 0 && (
                        <div className="flex flex-wrap items-center gap-2 pt-1">
                            <span className="opacity-80">Selected {parsedSelection.selectedCount} residue(s) on chain(s) {parsedSelection.chains.join(', ')}:</span>
                            {role === 'target' && onAddTargetChains && <button type="button" disabled={loading || !isCurrentDocument} className="rounded border border-indigo-500/50 bg-indigo-950/50 px-2 py-1 text-[11px] hover:bg-indigo-900/60 disabled:opacity-50" onClick={() => { if (loading || !isCurrentDocument) return; onAddTargetChains(mergeChainsCsv(parsedSelection.chains)); }}>Add selected chains to target chains</button>}
                            {role === 'target' && onAddDistanceSiteConstraint && <button type="button" disabled={loading || !isCurrentDocument} className="rounded border border-violet-500/50 bg-violet-950/50 px-2 py-1 text-[11px] hover:bg-violet-900/60 disabled:opacity-50" onClick={() => { if (loading || !isCurrentDocument) return; onAddDistanceSiteConstraint(parsedSelection.byChainSeq, parsedSelection.chains); }}>Add selected residues to distance constraint</button>}
                            {role === 'target' && onAddTfgEpitopeConstraint && <button type="button" disabled={loading || !isCurrentDocument} className="rounded border border-violet-500/50 bg-violet-950/50 px-2 py-1 text-[11px] hover:bg-violet-900/60 disabled:opacity-50" onClick={() => { if (loading || !isCurrentDocument) return; onAddTfgEpitopeConstraint(parsedSelection.byChainSeq, parsedSelection.chains); }}>Add selected residues to TFG epitope</button>}
                            {role === 'motif' && onApplyMotifContig && <button type="button" disabled={loading || !isCurrentDocument} className="rounded border border-emerald-500/50 bg-emerald-950/50 px-2 py-1 text-[11px] hover:bg-emerald-900/60 disabled:opacity-50" onClick={() => { if (loading || !isCurrentDocument) return; const contig = formatContigSpans(parsedSelection.byChain, parsedSelection.chainOrder); if (contig) onApplyMotifContig(contig); }}>Use selected residues in motif contig</button>}
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
