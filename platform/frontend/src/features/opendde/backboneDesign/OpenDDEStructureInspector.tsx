import { useEffect, useMemo, useRef, useState } from 'react';
import EpitopeMolstarViewer from '../../../components/EpitopeMolstarViewer';
import { EpitopeSelector } from '../../../components/EpitopeSelector';
import { createBC2SourceSession, type BC2Document } from '../../../lib/bindcraft2StructureInputs';
import type { OpenDDEBackboneEntityLegendItem } from './OpenDDEBackboneDesignModel';

export interface OpenDDEStructureInspectorProps {
    role: 'target' | 'motif';
    path: string;
    initialDocument?: BC2Document | null;
    entityLegend: OpenDDEBackboneEntityLegendItem[];
    currentTargetChains?: string;
    onAddTargetChains?: (chainsCsv: string) => void;
    onAddDistanceSiteConstraint?: (byChainPositions: Record<string, number[]>, chainIds: string[]) => void;
    onAddTfgEpitopeConstraint?: (byChainPositions: Record<string, number[]>, chainIds: string[]) => void;
    onApplyMotifContig?: (contig: string) => void;
}

const STRUCTURE_EXT = /\.(pdb|ent|cif|mmcif)$/i;

function parseResidueKey(key: string): { chain: string; resNum: number; iCode: string } | null {
    const trimmed = key.trim();
    const explicit = /^([^:]+):([0-9]+)([A-Za-z]?)$/.exec(trimmed);
    if (explicit) return { chain: explicit[1], resNum: Number(explicit[2]), iCode: explicit[3] || '' };
    const compact = /^([A-Za-z0-9_]+?)([0-9]+)([A-Za-z]?)$/.exec(trimmed);
    if (compact) return { chain: compact[1], resNum: Number(compact[2]), iCode: compact[3] || '' };
    return null;
}

function formatContigSpans(byChain: Map<string, number[]>): string {
    const parts: string[] = [];
    for (const [chain, rawNums] of byChain.entries()) {
        const sorted = [...new Set(rawNums)].filter((n) => Number.isInteger(n) && n >= 1).sort((a, b) => a - b);
        if (sorted.length === 0) continue;
        let start = sorted[0];
        let prev = sorted[0];
        for (let i = 1; i < sorted.length; i += 1) {
            if (sorted[i] === prev + 1) { prev = sorted[i]; }
            else {
                parts.push(start === prev ? `${chain}${start}` : `${chain}${start}-${prev}`);
                start = sorted[i]; prev = sorted[i];
            }
        }
        parts.push(start === prev ? `${chain}${start}` : `${chain}${start}-${prev}`);
    }
    return parts.length > 0 ? `10/${parts.join('/10/')}/10` : '';
}

export function OpenDDEStructureInspector({
    role, path, initialDocument, entityLegend: _entityLegend, currentTargetChains = '',
    onAddTargetChains, onAddDistanceSiteConstraint, onAddTfgEpitopeConstraint, onApplyMotifContig,
}: OpenDDEStructureInspectorProps) {
    const trimmedPath = path.trim();
    const [session] = useState(createBC2SourceSession);
    const [document, setDocument] = useState<BC2Document | null>(initialDocument ?? null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [selectedModelNumber, setSelectedModelNumber] = useState<number | null>(null);
    const [selectedResidues, setSelectedResidues] = useState<Set<string>>(() => new Set());
    const [showViewer, setShowViewer] = useState(true);
    const epochRef = useRef(0);

    useEffect(() => {
        const token = ++epochRef.current;
        setSelectedResidues(new Set());
        setError(null);
        if (!trimmedPath || !STRUCTURE_EXT.test(trimmedPath)) {
            setDocument(null); setSelectedModelNumber(null); setLoading(false); return;
        }
        if (initialDocument && initialDocument.source?.path === trimmedPath) {
            setDocument(initialDocument); setSelectedModelNumber(initialDocument.models[0]?.number ?? null); setLoading(false); return;
        }
        setLoading(true);
        void session.read({ name: trimmedPath, path: trimmedPath }).then((doc) => {
            if (epochRef.current !== token) return;
            setDocument(doc); setSelectedModelNumber(doc.models[0]?.number ?? null); setLoading(false);
        }).catch((err) => {
            if (epochRef.current !== token) return;
            setDocument(null); setSelectedModelNumber(null); setLoading(false);
            setError(err instanceof Error ? err.message : String(err));
        });
        return () => { epochRef.current += 1; };
    }, [trimmedPath, initialDocument, session]);

    const activeModel = useMemo(() => {
        if (!document || document.models.length === 0) return null;
        return document.models.find((m) => m.number === selectedModelNumber) ?? document.models[0];
    }, [document, selectedModelNumber]);

    const parsedSelection = useMemo(() => {
        const byChainAuthor = new Map<string, number[]>();
        const byChainSeq = new Map<string, Set<number>>();
        const chainIndexLookup = new Map<string, Map<string, number>>();
        for (const chain of activeModel?.chains ?? []) {
            const map = new Map<string, number>();
            chain.residues.forEach((res, idx) => {
                const iCode = res.iCode || '';
                map.set(`${res.resNum}:${iCode}`, idx + 1);
                if (!iCode && !map.has(`${res.resNum}:`)) map.set(`${res.resNum}:`, idx + 1);
            });
            chainIndexLookup.set(chain.id, map);
        }
        const allPositions = new Set<number>();
        for (const key of selectedResidues) {
            const parsed = parseResidueKey(key);
            if (!parsed) continue;
            const authorList = byChainAuthor.get(parsed.chain) ?? [];
            authorList.push(parsed.resNum);
            byChainAuthor.set(parsed.chain, authorList);
            const seqPos = chainIndexLookup.get(parsed.chain)?.get(`${parsed.resNum}:${parsed.iCode}`) ?? parsed.resNum;
            const seqSet = byChainSeq.get(parsed.chain) ?? new Set<number>();
            seqSet.add(seqPos);
            byChainSeq.set(parsed.chain, seqSet);
            allPositions.add(seqPos);
        }
        const byChainSeqRecord: Record<string, number[]> = {};
        for (const [chain, set] of byChainSeq.entries()) {
            byChainSeqRecord[chain] = [...set].filter((n) => Number.isInteger(n) && n >= 1).sort((a, b) => a - b);
        }
        return {
            chains: [...byChainAuthor.keys()],
            byChain: byChainAuthor,
            byChainSeq: byChainSeqRecord,
            positions: [...allPositions].sort((a, b) => a - b),
        };
    }, [selectedResidues, activeModel]);

    if (!trimmedPath || !STRUCTURE_EXT.test(trimmedPath)) return null;

    const toggleResidue = (residueKey: string) => {
        setSelectedResidues((previous) => {
            const next = new Set(previous);
            if (next.has(residueKey)) next.delete(residueKey); else next.add(residueKey);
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
            {document && activeModel && (
                <div className="space-y-3">
                    {document.models.length > 1 && (
                        <label className="block">
                            <span>Conformation / MODEL ({document.models.length} models)</span>
                            <select aria-label="OpenDDE inspected structure model" className="mt-1 w-full max-w-xs rounded border px-2 py-1" value={activeModel.number} onChange={(e) => { setSelectedModelNumber(Number(e.target.value)); setSelectedResidues(new Set()); }}>
                                {document.models.map((model) => <option key={model.number} value={model.number}>Model {model.number} ({model.chains.map((c) => c.id).join(', ') || 'no chains'})</option>)}
                            </select>
                        </label>
                    )}
                    {activeModel.chains.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1.5">
                            <span className="opacity-80">Detected chains:</span>
                            {activeModel.chains.map((chain) => (
                                <button key={chain.id} type="button" aria-label={`Add chain ${chain.id} to target chains`} className="rounded border border-indigo-500/40 bg-indigo-950/40 px-2 py-0.5 text-[11px] hover:bg-indigo-900/50" onClick={() => onAddTargetChains?.(mergeChainsCsv([chain.id]))}>Chain {chain.id} ({chain.residues.length} aa)</button>
                            ))}
                        </div>
                    )}
                    {showViewer && document.format !== 'fasta' && (
                        <div data-testid={`opendde-${role}-molstar-viewer`}>
                            <EpitopeMolstarViewer pdbData={activeModel.content} format={document.format === 'cif' ? 'cif' : 'pdb'} documentId={`${trimmedPath}:model-${activeModel.number}`} defaultFullView={false} selectedResidues={selectedResidues} onResidueClick={toggleResidue} />
                        </div>
                    )}
                    <EpitopeSelector chains={activeModel.chains} selectedResidues={selectedResidues} onSelectionChange={setSelectedResidues} selectedLabel={role === 'target' ? 'Selected target residues' : 'Selected motif residues'} />
                    {parsedSelection.positions.length > 0 && (
                        <div className="flex flex-wrap items-center gap-2 pt-1">
                            <span className="opacity-80">Selected {parsedSelection.positions.length} residue(s) on chain(s) {parsedSelection.chains.join(', ')}:</span>
                            {role === 'target' && onAddTargetChains && <button type="button" className="rounded border border-indigo-500/50 bg-indigo-950/50 px-2 py-1 text-[11px] hover:bg-indigo-900/60" onClick={() => onAddTargetChains(mergeChainsCsv(parsedSelection.chains))}>Add selected chains to target chains</button>}
                            {role === 'target' && onAddDistanceSiteConstraint && <button type="button" className="rounded border border-violet-500/50 bg-violet-950/50 px-2 py-1 text-[11px] hover:bg-violet-900/60" onClick={() => onAddDistanceSiteConstraint(parsedSelection.byChainSeq, parsedSelection.chains)}>Add selected residues to distance constraint</button>}
                            {role === 'target' && onAddTfgEpitopeConstraint && <button type="button" className="rounded border border-violet-500/50 bg-violet-950/50 px-2 py-1 text-[11px] hover:bg-violet-900/60" onClick={() => onAddTfgEpitopeConstraint(parsedSelection.byChainSeq, parsedSelection.chains)}>Add selected residues to TFG epitope</button>}
                            {role === 'motif' && onApplyMotifContig && <button type="button" className="rounded border border-emerald-500/50 bg-emerald-950/50 px-2 py-1 text-[11px] hover:bg-emerald-900/60" onClick={() => { const contig = formatContigSpans(parsedSelection.byChain); if (contig) onApplyMotifContig(contig); }}>Use selected residues in motif contig</button>}
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
