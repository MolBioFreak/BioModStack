import {
    EpitopeSelector,
    buildUnambiguousCompactKeySet,
    canonicalResidueKey,
    compactResidueKey,
} from '../../components/EpitopeSelector';
import EpitopeMolstarViewer from '../../components/EpitopeMolstarViewer';
import { TargetAntigenSelector } from '../../components/TargetAntigenSelector';
import type { Chain } from '../../utils/pdbUtils';
import { collectResiduesFromDetectedRange, residueKeyMatchesChain, resolveFrameworkChains, themedInsetStyle, themedMutedInsetStyle, themedSelectedStyle } from './helpers';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

export function resolveTargetPanelResidueClick(
    residueKey: string,
    parsedChains: readonly Chain[],
    activeTargetResidues: ReadonlySet<string>,
    selectedChain: string | null,
    prevSelected: ReadonlySet<string>,
): Set<string> | null {
    const trimmed = residueKey.trim();
    if (!trimmed) return null;
    const unambiguousCompact = buildUnambiguousCompactKeySet(parsedChains);
    let matched: { chainId: string; resNum: number; iCode?: string } | undefined;
    for (const chain of parsedChains) {
        for (const residue of chain.residues) {
            const chainId = residue.chainId || chain.id;
            const canon = canonicalResidueKey(residue, chainId);
            const compact = compactResidueKey(residue, chainId);
            if (canon === trimmed || (unambiguousCompact.has(compact) && compact === trimmed)) {
                matched = { chainId, resNum: residue.resNum, iCode: residue.iCode };
                break;
            }
        }
        if (matched) break;
    }
    if (!matched) {
        if (!activeTargetResidues.has(trimmed)) return null;
        if (selectedChain && !residueKeyMatchesChain(trimmed, selectedChain, parsedChains as Chain[])) return null;
        const next = new Set(prevSelected);
        if (next.has(trimmed)) next.delete(trimmed);
        else next.add(trimmed);
        return next;
    }
    const canon = canonicalResidueKey(matched);
    const compact = compactResidueKey(matched);
    const isCompactUnambiguous = unambiguousCompact.has(compact);
    const isActive = activeTargetResidues.has(canon) || activeTargetResidues.has(compact);
    if (!isActive) return null;
    if (selectedChain && matched.chainId !== selectedChain) return null;
    const storedKey = activeTargetResidues.has(canon)
        ? canon
        : (isCompactUnambiguous && activeTargetResidues.has(compact) ? compact : canon);
    const next = new Set(prevSelected);
    const alreadySelected = next.has(canon) || (isCompactUnambiguous && next.has(compact));
    if (alreadySelected) {
        next.delete(canon);
        if (isCompactUnambiguous) next.delete(compact);
    } else {
        next.delete(canon);
        if (isCompactUnambiguous) next.delete(compact);
        next.add(storedKey);
    }
    return next;
}

export function normalizeTargetPanelSelection(
    selection: ReadonlySet<string>,
    parsedChains: readonly Chain[],
    activeTargetResidues: ReadonlySet<string>,
): Set<string> {
    const unambiguousCompact = buildUnambiguousCompactKeySet(parsedChains);
    const byCanonical = new Map<string, { canon: string; compact: string; isCompactUnambiguous: boolean }>();
    for (const chain of parsedChains) {
        for (const residue of chain.residues) {
            const chainId = residue.chainId || chain.id;
            const canon = canonicalResidueKey(residue, chainId);
            const compact = compactResidueKey(residue, chainId);
            byCanonical.set(canon, {
                canon,
                compact,
                isCompactUnambiguous: unambiguousCompact.has(compact),
            });
        }
    }
    const normalized = new Set<string>();
    for (const key of selection) {
        const entry = byCanonical.get(key);
        if (entry) {
            const storedKey = activeTargetResidues.has(entry.canon)
                ? entry.canon
                : (entry.isCompactUnambiguous && activeTargetResidues.has(entry.compact) ? entry.compact : entry.canon);
            normalized.add(storedKey);
        } else {
            normalized.add(key);
        }
    }
    return normalized;
}

interface TargetSourcesPanelProps {
    controller: AntibodyDenovoController;
}

export const TargetSourcesPanel = ({ controller }: TargetSourcesPanelProps) => {
    const {
        gpuOptions, sectionHidden, jobName, setJobName, pinnedGpus,
        setPinnedGpus, lockGpus, setLockGpus,
    } = controller;
    const { isRefinementMode } = controller.refinement;
    const {
        targetPdb, targetSource, targetFormat, parsedChains, selectedTargetModel,
        setSelectedTargetModel, selectedChain, setSelectedChain, selectedResidues, setSelectedResidues,
        isParsing, pdbBlobUrl, handleSelectTarget, availableTargetModels, activeTargetModel,
        activeTargetResidues,
    } = controller.target;
    const {
        sabdabFramework, detectedCDRs, parsedFrameworkChains, show3DViewer, setShow3DViewer,
        viewerMode, setViewerMode, frameworkPdbUrl,
    } = controller.framework;
    return (
        <div hidden={sectionHidden('sources')} className="space-y-5">
        {/* Job Name & GPU Pinning */}
        <div className="flex gap-6">
            <div className="flex-1">
                <label className="mb-2 block text-sm font-medium text-[var(--text-secondary)]">Job Name</label>
                <input
                    type="text"
                    value={jobName}
                    onChange={(e) => setJobName(e.target.value)}
                    className="w-full rounded-lg border px-4 py-2.5 text-[var(--text-primary)] outline-none focus:ring-2"
                    style={{ backgroundColor: 'var(--bg-tertiary)', borderColor: 'var(--border-primary)', caretColor: 'var(--accent-primary)' }}
                    placeholder="antibody_design"
                />
            </div>
            <div>
                <label className="mb-2 block text-sm font-medium text-[var(--text-secondary)]">
                    GPU Pinning {pinnedGpus.length > 0 && <span className="text-[var(--accent-primary)]">({pinnedGpus.length} selected)</span>}
                </label>
                <div className="flex gap-2">
                    <button
                        onClick={() => setPinnedGpus([])}
                        className="rounded-lg border px-3 py-2 text-sm font-medium transition-all"
                        style={pinnedGpus.length === 0 ? themedSelectedStyle('var(--accent-primary)') : themedInsetStyle}
                    >
                        Auto
                    </button>
                    {gpuOptions.map(gpu => (
                        <button
                            key={gpu.index}
                            onClick={() => {
                                setPinnedGpus(prev =>
                                    prev.includes(gpu.index)
                                        ? prev.filter(g => g !== gpu.index)
                                        : [...prev, gpu.index].sort((a, b) => a - b)
                                );
                            }}
                            className="rounded-lg border px-3 py-2 text-sm font-medium transition-all"
                            style={pinnedGpus.includes(gpu.index) ? themedSelectedStyle('var(--accent-primary)') : themedInsetStyle}
                        >
                            {gpu.label}
                        </button>
                    ))}
                </div>
                {pinnedGpus.length > 0 && (
                    <label className="flex items-center gap-2 mt-3 cursor-pointer">
                        <input
                            type="checkbox"
                            checked={lockGpus}
                            onChange={e => setLockGpus(e.target.checked)}
                            className="h-4 w-4 rounded"
                            style={{ borderColor: 'var(--border-primary)', backgroundColor: 'var(--bg-tertiary)', color: 'var(--accent-primary)' }}
                        />
                        <span className="text-sm text-[var(--text-secondary)]">Lock selected GPU(s) exclusively during workflow</span>
                    </label>
                )}
            </div>
        </div>

        {/* Target PDB Selection - Now with multiple sources */}
        {!isRefinementMode && (
            <TargetAntigenSelector
                onInspect={() => { setViewerMode('target'); setShow3DViewer(true); }}
                onSelect={handleSelectTarget}
                selectedTarget={targetPdb || targetSource ? { ...targetSource, type: (targetSource?.type || 'upload') as 'upload' | 'run' | 'preset' | 'rcsb', name: targetSource?.name || targetPdb?.name || 'Selected target' } : undefined}
            />
        )}

        {/* Chain Selector (when PDB is parsed) */}
        {(availableTargetModels.length > 1 || parsedChains.length > 1) && (
            <div className="grid gap-4 md:grid-cols-2">
                {availableTargetModels.length > 1 && (
                    <div>
                        <label className="mb-2 block text-sm font-medium text-[var(--text-secondary)]">Target Conformation</label>
                        <div className="flex items-center gap-3">
                            <select
                                value={selectedTargetModel ?? availableTargetModels[0]?.modelNumber ?? 1}
                                onChange={(e) => setSelectedTargetModel(Number(e.target.value))}
                                className="min-w-[12rem] rounded-lg border px-3 py-2 text-sm text-[var(--text-primary)] outline-none"
                                style={{ backgroundColor: 'var(--bg-tertiary)', borderColor: 'var(--border-primary)' }}
                            >
                                {availableTargetModels.map((model) => (
                                    <option key={model.modelNumber} value={model.modelNumber}>
                                        {model.label}
                                    </option>
                                ))}
                            </select>
                            <span className="text-xs text-[var(--text-secondary)]">
                                {activeTargetModel
                                    ? `${activeTargetModel.chains.length} chain${activeTargetModel.chains.length === 1 ? '' : 's'}`
                                    : `${availableTargetModels.length} models`}
                            </span>
                        </div>
                        <p className="mt-1 text-xs text-[var(--text-secondary)]">
                            Choose the specific target conformation to visualize, select hotspots on, and launch into the workflow.
                        </p>
                    </div>
                )}
                {parsedChains.length > 1 && (
                    <div>
                        <label className="mb-2 block text-sm font-medium text-[var(--text-secondary)]">Antigen Chain</label>
                        <div className="flex flex-wrap gap-2">
                            {parsedChains.map((chain) => (
                                <button
                                    key={chain.id}
                                    onClick={() => {
                                        setSelectedChain(chain.id);
                                    }}
                                    className="rounded-lg border px-4 py-2 font-medium transition-all"
                                    style={selectedChain === chain.id ? themedSelectedStyle('var(--link)') : themedInsetStyle}
                                >
                                    Chain {chain.id} ({chain.length} aa)
                                </button>
                            ))}
                        </div>
                        <p className="mt-1 text-xs text-[var(--text-secondary)]">Select the chain representing the antigen/target</p>
                    </div>
                )}
            </div>
        )}

        {/* Interactive Epitope Selector with 3D Viewer */}
        {parsedChains.length > 0 && (
            <div className="space-y-4">
                <div className="flex items-center justify-between">
                    <label className="block text-sm font-medium text-[var(--text-secondary)]">
                        Epitope Selection
                        <span className="ml-2 text-xs font-normal text-[var(--text-secondary)]">
                            (Select hotspot residues the antibody should target)
                        </span>
                    </label>

                    {/* Explicit Toggle Buttons for Target and Framework Viewers */}
                    <div className="flex gap-2">
                        {pdbBlobUrl && (
                            <button
                                type="button"
                                onClick={() => {
                                    setViewerMode('target');
                                    setShow3DViewer(show3DViewer && viewerMode === 'target' ? false : true);
                                }}
                                className="flex items-center gap-2 rounded-lg border px-3 py-1.5 text-xs transition-all"
                                style={show3DViewer && viewerMode === 'target' ? themedSelectedStyle('var(--success)') : themedMutedInsetStyle}
                            >
                                Target 3D
                            </button>
                        )}
                        {frameworkPdbUrl && (
                            <button
                                type="button"
                                onClick={() => {
                                    setViewerMode('framework');
                                    setShow3DViewer(show3DViewer && viewerMode === 'framework' ? false : true);
                                }}
                                className="flex items-center gap-2 rounded-lg border px-3 py-1.5 text-xs transition-all"
                                style={show3DViewer && viewerMode === 'framework' ? themedSelectedStyle('var(--accent-primary)') : themedMutedInsetStyle}
                            >
                                Framework 3D
                            </button>
                        )}
                    </div>
                </div>

                {/* 3D Molstar Viewer for visualization - toggled */}
                {(pdbBlobUrl || frameworkPdbUrl) && show3DViewer && (
                    <div className="animate-in fade-in slide-in-from-top-2 duration-300">
                        {/* Label showing current view */}
                        <div className="mb-2 text-xs text-[var(--text-secondary)]">
                            {viewerMode === 'framework' ? 'Framework Template Preview' : 'Target Antigen Preview'}
                            {viewerMode === 'framework' && detectedCDRs && (
                                <span className="ml-2 text-[var(--success)]">(CDRs highlighted)</span>
                            )}
                            {viewerMode === 'target' && activeTargetModel && availableTargetModels.length > 1 && (
                                <span className="ml-2 text-[var(--accent-primary)]">({activeTargetModel.label})</span>
                            )}
                        </div>
                        <EpitopeMolstarViewer
                            structureUrl={viewerMode === 'framework' && frameworkPdbUrl ? frameworkPdbUrl : pdbBlobUrl || ''}
                            format={viewerMode === 'target' ? targetFormat : 'pdb'}
                            documentId={viewerMode === 'target' ? `${targetSource?.document?.artifact_id || targetSource?.path || targetSource?.url || targetPdb?.name || 'target'}:model-${selectedTargetModel}` : frameworkPdbUrl || 'framework'}
                            sourceLabel={viewerMode === 'target' ? targetSource?.name || targetPdb?.name || 'Target' : 'Framework'}
                            defaultFullView
                            height={400}
                            selectedResidues={viewerMode === 'target' ? selectedResidues : (() => {
                                // When viewing framework, highlight detected CDR residues using raw array mapping
                                const cdrResidues = new Set<string>();
                                if (detectedCDRs) {
                                    const { heavyChain, lightChain } = resolveFrameworkChains(parsedFrameworkChains, sabdabFramework);

                                    if (heavyChain) {
                                        collectResiduesFromDetectedRange(heavyChain, detectedCDRs.cdr_h1_seq_range, detectedCDRs.cdr_h1_range).forEach((r) => cdrResidues.add(r));
                                        collectResiduesFromDetectedRange(heavyChain, detectedCDRs.cdr_h2_seq_range, detectedCDRs.cdr_h2_range).forEach((r) => cdrResidues.add(r));
                                        collectResiduesFromDetectedRange(heavyChain, detectedCDRs.cdr_h3_seq_range, detectedCDRs.cdr_h3_range).forEach((r) => cdrResidues.add(r));
                                    }
                                    if (lightChain) {
                                        collectResiduesFromDetectedRange(lightChain, detectedCDRs.cdr_l1_seq_range, detectedCDRs.cdr_l1_range).forEach((r) => cdrResidues.add(r));
                                        collectResiduesFromDetectedRange(lightChain, detectedCDRs.cdr_l2_seq_range, detectedCDRs.cdr_l2_range).forEach((r) => cdrResidues.add(r));
                                        collectResiduesFromDetectedRange(lightChain, detectedCDRs.cdr_l3_seq_range, detectedCDRs.cdr_l3_range).forEach((r) => cdrResidues.add(r));
                                    }
                                }
                                return cdrResidues;
                            })()}
                            onResidueClick={viewerMode === 'target' ? (residueKey) => {
                                setSelectedResidues((prev) => {
                                    const next = resolveTargetPanelResidueClick(
                                        residueKey,
                                        parsedChains,
                                        activeTargetResidues,
                                        selectedChain,
                                        prev,
                                    );
                                    return next ?? prev;
                                });
                            } : undefined}
                        />
                    </div>
                )}

                {/* 2D Sequence Grid */}
                <div>
                    <div className="mb-1 text-xs text-[var(--text-secondary)]">
                        2D Sequence View (shift+click for range)
                        {activeTargetModel && availableTargetModels.length > 1 && (
                            <span className="ml-2 text-[var(--accent-primary)]">Bound to {activeTargetModel.label}</span>
                        )}
                    </div>
                    <EpitopeSelector
                        chains={parsedChains}
                        selectedResidues={selectedResidues}
                        onSelectionChange={(next) => setSelectedResidues(normalizeTargetPanelSelection(next, parsedChains, activeTargetResidues))}
                        activeChain={selectedChain || undefined}
                    />
                </div>
            </div>
        )}

        {/* Fallback text input if no PDB */}
        {parsedChains.length === 0 && targetPdb && !isParsing && (
            <div className="p-4 bg-amber-500/10 border border-amber-500/30 rounded-lg text-amber-400 text-sm">
                Warning: Could not parse the structure file. Please ensure it is valid PDB or mmCIF.
            </div>
        )}

        </div>
    );
};
