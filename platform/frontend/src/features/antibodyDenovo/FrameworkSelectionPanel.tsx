import { annotateFrameworkCdrs } from '../../lib/api';
import { parsePDBFile, type Chain } from '../../utils/pdbUtils';
import { preparePdbStructureSource } from '../../lib/bindcraft2StructureInputs';
import { TargetAntigenSelector } from '../../components/TargetAntigenSelector';
import { FrameworkBrowser } from '../../components/FrameworkBrowser';
import type { CDRDefinition } from '../../components/CDRRangeSelector';
import { portableNativeSource } from '../../lib/nativeBinderAuthoring';
import { buildFilesApiUrl, collectResiduesFromDetectedRange, normalizeChainId, resolveFrameworkChains, themedInsetStyle, themedSelectedStyle } from './helpers';
import type { FrameworkType } from './types';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface FrameworkSelectionPanelProps {
    controller: AntibodyDenovoController;
}

export const FrameworkSelectionPanel = ({ controller }: FrameworkSelectionPanelProps) => {
    const { setDesignMode, setSelectedCDRLoops, setManualCDRDefinitions, setShowCDREditor } = controller;
    const { isRefinementMode } = controller.refinement;
    const {
        frameworkType, setFrameworkType, setCustomFrameworkFile, setCustomFrameworkPath, customFrameworkSource,
        setCustomFrameworkSource, sabdabFramework, setSabdabFramework, detectedCDRs, setDetectedCDRs,
        isDetectingCDRs, setIsDetectingCDRs, parsedFrameworkChains, setParsedFrameworkChains, setShow3DViewer,
        setViewerMode, frameworkLoadControllerRef, replaceFrameworkPdbUrl, loadSabdabFrameworkFile,
    } = controller.framework;
    return (
        <>
        {!isRefinementMode && (
            <div>
                <label className="mb-2 block text-sm font-medium text-[var(--text-secondary)]">Antibody Framework</label>
                <div className="grid grid-cols-2 gap-3 mb-3">
                    {[
                        { id: 'standard-fv', name: 'Standard Fv', desc: 'hu-4D5-8 (Herceptin)', color: 'blue' },
                        { id: 'nanobody', name: 'Nanobody', desc: 'VHH single-domain', color: 'purple' },
                        { id: 'sabdab', name: 'SAbDab', desc: 'Browse database', color: 'emerald' },
                        { id: 'custom', name: 'Custom', desc: 'Upload HLT PDB', color: 'amber' },
                    ].map((fw) => (
                        <button
                            key={fw.id}
                            onClick={() => {
                                frameworkLoadControllerRef.current.begin();
                                setFrameworkType(fw.id as FrameworkType);
                            }}
                            className="rounded-lg border p-3 text-left transition-all"
                            style={
                                frameworkType === fw.id
                                    ? themedSelectedStyle(
                                        fw.id === 'standard-fv'
                                            ? 'var(--link)'
                                            : fw.id === 'nanobody'
                                                ? 'var(--accent-primary)'
                                                : fw.id === 'sabdab'
                                                    ? 'var(--success)'
                                                    : 'var(--warning)'
                                    )
                                    : themedInsetStyle
                            }
                        >
                            <div className="text-sm font-medium text-[var(--text-primary)]">{fw.name}</div>
                            <div className="text-xs text-[var(--text-secondary)]">{fw.desc}</div>
                        </button>
                    ))}
                </div>

                {/* SAbDab Framework Browser */}
                {frameworkType === 'sabdab' && (
                    <div className="mt-3 p-3 bg-slate-900/50 rounded-lg border border-slate-700">
                        <FrameworkBrowser
                            onSelect={(fw) => {
                                const loadToken = frameworkLoadControllerRef.current.begin();
                                setSabdabFramework(fw);
                                setDetectedCDRs(null); // Clear previous detection
                                // Set framework PDB URL for 3D preview if pdbCode available
                                if (fw?.pdbContent) {
                                    const blob = new Blob([fw.pdbContent], { type: 'text/plain' });
                                    const url = URL.createObjectURL(blob);
                                    replaceFrameworkPdbUrl(url);
                                    setViewerMode('framework');
                                    setShow3DViewer(true);
                                    setParsedFrameworkChains([]);

                                    const fwFile = new File([blob], `${fw.pdbCode || 'framework'}.pdb`);
                                    parsePDBFile(fwFile)
                                        .then((parsed) => {
                                            if (frameworkLoadControllerRef.current.isCurrent(loadToken)) {
                                                setParsedFrameworkChains(parsed.chains);
                                            }
                                        })
                                        .catch((err) => {
                                            if (!frameworkLoadControllerRef.current.isCurrent(loadToken)) return;
                                            console.error('Failed to parse selected framework PDB:', err);
                                            setParsedFrameworkChains([]);
                                        });
                                } else if (fw?.filePath || fw?.pdbCode) {
                                    setViewerMode('framework');
                                    setShow3DViewer(true);
                                    setParsedFrameworkChains([]);

                                    loadSabdabFrameworkFile(fw.pdbCode || fw.id, `${fw.pdbCode || 'framework'}.pdb`)
                                        .then(async ({ file, url, filePath }) => {
                                            if (!frameworkLoadControllerRef.current.isCurrent(loadToken)) {
                                                URL.revokeObjectURL(url);
                                                return null;
                                            }
                                            if (filePath) {
                                                setSabdabFramework((prev) => prev ? { ...prev, filePath } : prev);
                                            }
                                            replaceFrameworkPdbUrl(url);
                                            const parsed = await parsePDBFile(file);
                                            return frameworkLoadControllerRef.current.isCurrent(loadToken) ? parsed : null;
                                        })
                                        .then((parsed) => {
                                            if (parsed && frameworkLoadControllerRef.current.isCurrent(loadToken)) {
                                                setParsedFrameworkChains(parsed.chains);
                                            }
                                        })
                                        .catch((err) => {
                                            if (!frameworkLoadControllerRef.current.isCurrent(loadToken)) return;
                                            console.error('Failed to parse cached framework PDB:', err);
                                            setParsedFrameworkChains([]);
                                        });
                                } else {
                                    replaceFrameworkPdbUrl(null);
                                    setParsedFrameworkChains([]);
                                }
                            }}
                            selectedFramework={sabdabFramework}
                            showCustomUpload={false}
                        />

                        {/* ANARCII CDR Detection */}
                        {sabdabFramework?.pdbCode && (
                            <div className="mt-3 pt-3 border-t border-slate-700">
                                <div className="flex items-center justify-between mb-2">
                                    <span className="text-sm font-medium text-slate-400">CDR Detection (ANARCII)</span>
                                    <button
                                        type="button"
                                        onClick={async () => {
                                            if (!sabdabFramework?.pdbCode) return;
                                            setIsDetectingCDRs(true);
                                            try {
                                                const result = await annotateFrameworkCdrs(sabdabFramework.pdbCode);
                                                setDetectedCDRs(result.data);
                                            } catch (err) {
                                                console.error('CDR detection failed:', err);
                                            } finally {
                                                setIsDetectingCDRs(false);
                                            }
                                        }}
                                        disabled={isDetectingCDRs}
                                        className="px-3 py-1.5 text-xs bg-cyan-600 hover:bg-cyan-500 disabled:bg-slate-600 text-white rounded-lg transition-all"
                                    >
                                        {isDetectingCDRs ? 'Detecting...' : detectedCDRs ? 'Re-Detect CDRs' : 'Detect CDRs'}
                                    </button>
                                </div>

                                {/* Detection Results */}
                                {detectedCDRs && (
                                    <div className="bg-slate-800/50 rounded-lg p-3 space-y-2">
                                        <div className="text-xs text-slate-500 mb-2">
                                            Detected {detectedCDRs.antibody_type} CDR regions:
                                        </div>
                                        <div className="grid grid-cols-3 gap-2 text-xs">
                                            {detectedCDRs.cdr_h1 && (
                                                <div className="bg-emerald-900/30 border border-emerald-800/50 rounded p-2">
                                                    <div className="text-emerald-400 font-medium">H1</div>
                                                    <div className="text-slate-300 font-mono text-xs truncate" title={detectedCDRs.cdr_h1}>{detectedCDRs.cdr_h1}</div>
                                                    {detectedCDRs.cdr_h1_range && <div className="text-slate-500">{detectedCDRs.cdr_h1_range[0]}-{detectedCDRs.cdr_h1_range[1]}</div>}
                                                </div>
                                            )}
                                            {detectedCDRs.cdr_h2 && (
                                                <div className="bg-emerald-900/30 border border-emerald-800/50 rounded p-2">
                                                    <div className="text-emerald-400 font-medium">H2</div>
                                                    <div className="text-slate-300 font-mono text-xs truncate" title={detectedCDRs.cdr_h2}>{detectedCDRs.cdr_h2}</div>
                                                    {detectedCDRs.cdr_h2_range && <div className="text-slate-500">{detectedCDRs.cdr_h2_range[0]}-{detectedCDRs.cdr_h2_range[1]}</div>}
                                                </div>
                                            )}
                                            {detectedCDRs.cdr_h3 && (
                                                <div className="bg-emerald-900/30 border border-emerald-800/50 rounded p-2">
                                                    <div className="text-emerald-400 font-medium">H3</div>
                                                    <div className="text-slate-300 font-mono text-xs truncate" title={detectedCDRs.cdr_h3}>{detectedCDRs.cdr_h3}</div>
                                                    {detectedCDRs.cdr_h3_range && <div className="text-slate-500">{detectedCDRs.cdr_h3_range[0]}-{detectedCDRs.cdr_h3_range[1]}</div>}
                                                </div>
                                            )}
                                        </div>
                                        {/* Light chain CDRs if present */}
                                        {(detectedCDRs.cdr_l1 || detectedCDRs.cdr_l2 || detectedCDRs.cdr_l3) && (
                                            <div className="grid grid-cols-3 gap-2 text-xs mt-2">
                                                {detectedCDRs.cdr_l1 && (
                                                    <div className="bg-accent/10 border border-accent/30 rounded p-2">
                                                        <div className="text-accent font-medium">L1</div>
                                                        <div className="text-slate-300 font-mono text-xs truncate" title={detectedCDRs.cdr_l1}>{detectedCDRs.cdr_l1}</div>
                                                        {detectedCDRs.cdr_l1_range && <div className="text-slate-500">{detectedCDRs.cdr_l1_range[0]}-{detectedCDRs.cdr_l1_range[1]}</div>}
                                                    </div>
                                                )}
                                                {detectedCDRs.cdr_l2 && (
                                                    <div className="bg-accent/10 border border-accent/30 rounded p-2">
                                                        <div className="text-accent font-medium">L2</div>
                                                        <div className="text-slate-300 font-mono text-xs truncate" title={detectedCDRs.cdr_l2}>{detectedCDRs.cdr_l2}</div>
                                                        {detectedCDRs.cdr_l2_range && <div className="text-slate-500">{detectedCDRs.cdr_l2_range[0]}-{detectedCDRs.cdr_l2_range[1]}</div>}
                                                    </div>
                                                )}
                                                {detectedCDRs.cdr_l3 && (
                                                    <div className="bg-accent/10 border border-accent/30 rounded p-2">
                                                        <div className="text-accent font-medium">L3</div>
                                                        <div className="text-slate-300 font-mono text-xs truncate" title={detectedCDRs.cdr_l3}>{detectedCDRs.cdr_l3}</div>
                                                        {detectedCDRs.cdr_l3_range && <div className="text-slate-500">{detectedCDRs.cdr_l3_range[0]}-{detectedCDRs.cdr_l3_range[1]}</div>}
                                                    </div>
                                                )}
                                            </div>
                                        )}
                                        {/* Confirmation Button */}
                                        <button
                                            type="button"
                                            onClick={() => {
                                                if (frameworkType === 'sabdab' && parsedFrameworkChains.length === 0) {
                                                    alert('Framework residues are not parsed yet. Re-select the framework and try CDR detection again.');
                                                    return;
                                                }

                                                // Toggle standard checkboxes
                                                const loops = new Set<string>();
                                                if (detectedCDRs.cdr_h1) loops.add('H1');
                                                if (detectedCDRs.cdr_h2) loops.add('H2');
                                                if (detectedCDRs.cdr_h3) loops.add('H3');
                                                if (detectedCDRs.cdr_l1) loops.add('L1');
                                                if (detectedCDRs.cdr_l2) loops.add('L2');
                                                if (detectedCDRs.cdr_l3) loops.add('L3');
                                                setSelectedCDRLoops(loops);

                                                // Explicitly define these as manual CDR zones for tracking.
                                                // Prefer raw sequence-index ranges; fall back to IMGT number ranges if needed.
                                                const { heavyChain, lightChain } = resolveFrameworkChains(parsedFrameworkChains, sabdabFramework);
                                                const heavyChainLabel =
                                                    normalizeChainId(sabdabFramework?.hChain) ||
                                                    normalizeChainId(heavyChain?.id) ||
                                                    'H';
                                                const lightChainLabel =
                                                    normalizeChainId(sabdabFramework?.lChain) ||
                                                    normalizeChainId(lightChain?.id) ||
                                                    'L';

                                                const newDefs: CDRDefinition[] = [];

                                                // Helper to build definition
                                                const buildDef = (
                                                    id: string,
                                                    name: string,
                                                    seqRange: [number, number] | null | undefined,
                                                    imgtRange: [number, number] | null | undefined,
                                                    chain: Chain | undefined,
                                                    chainLabel: string,
                                                    colorBase: string
                                                ) => {
                                                    const residues = collectResiduesFromDetectedRange(chain, seqRange, imgtRange, chainLabel);
                                                    if (residues.size > 0) {
                                                        newDefs.push({
                                                            id, name, residues, color: `bg-${colorBase}-500/30`
                                                        });
                                                    }
                                                };

                                                if (heavyChain) {
                                                    buildDef('H1', 'CDR-H1', detectedCDRs.cdr_h1_seq_range, detectedCDRs.cdr_h1_range, heavyChain, heavyChainLabel, 'blue');
                                                    buildDef('H2', 'CDR-H2', detectedCDRs.cdr_h2_seq_range, detectedCDRs.cdr_h2_range, heavyChain, heavyChainLabel, 'cyan');
                                                    buildDef('H3', 'CDR-H3', detectedCDRs.cdr_h3_seq_range, detectedCDRs.cdr_h3_range, heavyChain, heavyChainLabel, 'indigo');
                                                } else {
                                                    buildDef('H1', 'CDR-H1', detectedCDRs.cdr_h1_seq_range, detectedCDRs.cdr_h1_range, undefined, heavyChainLabel, 'blue');
                                                    buildDef('H2', 'CDR-H2', detectedCDRs.cdr_h2_seq_range, detectedCDRs.cdr_h2_range, undefined, heavyChainLabel, 'cyan');
                                                    buildDef('H3', 'CDR-H3', detectedCDRs.cdr_h3_seq_range, detectedCDRs.cdr_h3_range, undefined, heavyChainLabel, 'indigo');
                                                }
                                                if (lightChain) {
                                                    buildDef('L1', 'CDR-L1', detectedCDRs.cdr_l1_seq_range, detectedCDRs.cdr_l1_range, lightChain, lightChainLabel, 'emerald');
                                                    buildDef('L2', 'CDR-L2', detectedCDRs.cdr_l2_seq_range, detectedCDRs.cdr_l2_range, lightChain, lightChainLabel, 'teal');
                                                    buildDef('L3', 'CDR-L3', detectedCDRs.cdr_l3_seq_range, detectedCDRs.cdr_l3_range, lightChain, lightChainLabel, 'green');
                                                } else if (detectedCDRs.cdr_l1 || detectedCDRs.cdr_l2 || detectedCDRs.cdr_l3) {
                                                    buildDef('L1', 'CDR-L1', detectedCDRs.cdr_l1_seq_range, detectedCDRs.cdr_l1_range, undefined, lightChainLabel, 'emerald');
                                                    buildDef('L2', 'CDR-L2', detectedCDRs.cdr_l2_seq_range, detectedCDRs.cdr_l2_range, undefined, lightChainLabel, 'teal');
                                                    buildDef('L3', 'CDR-L3', detectedCDRs.cdr_l3_seq_range, detectedCDRs.cdr_l3_range, undefined, lightChainLabel, 'green');
                                                }

                                                if (newDefs.length > 0) {
                                                    setManualCDRDefinitions(newDefs);
                                                    // Force the accordion open to show user what happened
                                                    setDesignMode('cdr_only');
                                                    setShowCDREditor(true);
                                                } else {
                                                    alert('Could not map detected CDRs to framework residues yet. Try re-selecting the framework and re-running CDR detection.');
                                                }
                                            }}
                                            className="w-full mt-2 px-3 py-2 bg-emerald-600 hover:bg-emerald-500 text-white rounded-lg text-sm font-medium transition-all"
                                        >
                                            ✓ Use These CDRs
                                        </button>
                                    </div>
                                )}
                            </div>
                        )}
                    </div>
                )}

                {/* Custom framework upload */}
                {frameworkType === 'custom' && (
                    <div className="mt-3">
                        <TargetAntigenSelector label="RFantibody framework" requiredFormat="pdb" selectedTarget={customFrameworkSource}
                            onInspect={() => { setViewerMode('framework'); setShow3DViewer(true); }}
                            onSelect={async source => {
                                const token = frameworkLoadControllerRef.current.begin();
                                setCustomFrameworkSource(source ?? undefined); setDetectedCDRs(null);
                                if (!source) {
                                    setCustomFrameworkFile(null); setCustomFrameworkPath(null);
                                    replaceFrameworkPdbUrl(null); setParsedFrameworkChains([]); return;
                                }
                                try {
                                    const prepared = await preparePdbStructureSource(source);
                                    if (!frameworkLoadControllerRef.current.isCurrent(token)) return;
                                    const reference = { ...source, ...portableNativeSource(prepared.document.source || source), path: prepared.path };
                                    setCustomFrameworkSource(reference); setCustomFrameworkPath(prepared.path);
                                    const file = new File([prepared.document.content], 'framework.pdb', { type: 'chemical/x-pdb' });
                                    setCustomFrameworkFile(file); setParsedFrameworkChains(prepared.document.models[0]?.chains ?? []);
                                    replaceFrameworkPdbUrl(buildFilesApiUrl('download', prepared.path));
                                    setViewerMode('framework'); setShow3DViewer(true);
                                } catch (error) {
                                    if (frameworkLoadControllerRef.current.isCurrent(token)) window.alert(error instanceof Error ? error.message : String(error));
                                }
                            }} />
                        <p className="mt-1 text-xs text-slate-500">Upload HLT-formatted framework PDB with chain H (Heavy) and L (Light)</p>
                    </div>
                )}

                <p className="mt-1 text-xs text-slate-500">
                    {frameworkType === 'standard-fv' && 'Standard humanized Fv framework - good for most applications'}
                    {frameworkType === 'nanobody' && 'Single-domain VHH antibody - smaller, better tissue penetration'}
                    {frameworkType === 'sabdab' && 'Browse VHH structures from SAbDab database (CC-BY 4.0)'}
                    {frameworkType === 'custom' && 'Use your own HLT-formatted antibody framework'}
                </p>
            </div>
        )}

        </>
    );
};
