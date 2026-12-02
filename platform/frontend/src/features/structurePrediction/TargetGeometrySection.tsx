import EpitopeMolstarViewer from '../../components/EpitopeMolstarViewer';
import { StructureResidueStrip } from '../../components/StructureResidueStrip';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import type { ResidueRef } from '../../structureViewer/contracts/structureIdentity.js';
import type { Chain, ParsedPDB } from '../../utils/pdbUtils';
import type { FocusedResidueState, TargetGeometryMode } from './types';

interface TargetGeometrySectionProps {
    targetSource: SelectedTarget;
    targetSourceChainId: string | null;
    primaryChainId: string;
    targetSourcePath: string | null;
    targetStructure: ParsedPDB | null;
    selectedTargetModel: number | null;
    setSelectedTargetModel: (model: number) => void;
    targetPreview: { structureUrl: string | null; format: 'pdb' | 'cif' };
    selectedResidueRefs: ResidueRef[];
    on3DResidueClick: (ref: ResidueRef) => void;
    activeTargetChain: Chain | null;
    sequence: string;
    selectedSeqPositions: Set<number>;
    setSelectedSeqPositions: (positions: Set<number>) => void;
    setFocusedResidue: (residue: FocusedResidueState | null) => void;
    complexMode: boolean;
    usesBoltz: boolean;
    isBoltzApi: boolean;
    usesProtenix: boolean;
    boltzTargetGeometryMode: TargetGeometryMode;
    setBoltzTargetGeometryMode: (mode: TargetGeometryMode) => void;
    protenixTargetGeometryMode: TargetGeometryMode;
    setProtenixTargetGeometryMode: (mode: TargetGeometryMode) => void;
    onClearSource: () => void;
}

export function TargetGeometrySection({
    targetSource,
    targetSourceChainId,
    primaryChainId,
    targetSourcePath,
    targetStructure,
    selectedTargetModel,
    setSelectedTargetModel,
    targetPreview,
    selectedResidueRefs,
    on3DResidueClick,
    activeTargetChain,
    sequence,
    selectedSeqPositions,
    setSelectedSeqPositions,
    setFocusedResidue,
    complexMode,
    usesBoltz,
    isBoltzApi,
    usesProtenix,
    boltzTargetGeometryMode,
    setBoltzTargetGeometryMode,
    protenixTargetGeometryMode,
    setProtenixTargetGeometryMode,
    onClearSource,
}: TargetGeometrySectionProps) {
    return (
        <div className="border border-slate-700/50 rounded-lg p-4 space-y-4">
            <div className="flex items-start justify-between gap-4">
                <div>
                    <h3 className="text-sm font-semibold text-slate-200">Target Geometry Source</h3>
                    <p className="text-xs text-slate-500">Supplies sequence, 2D/3D residue picking, and optional complex target geometry.</p>
                </div>
                <button type="button" onClick={onClearSource} className="text-xs text-slate-400 hover:text-white">
                    Clear Source
                </button>
            </div>

            <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-sm">
                <div className="bg-slate-900/60 border border-slate-700/60 rounded-lg px-3 py-2">
                    <div className="text-xs text-slate-500 mb-1">Source</div>
                    <div className="text-slate-200 break-all">{targetSource.name}</div>
                </div>
                <div className="bg-slate-900/60 border border-slate-700/60 rounded-lg px-3 py-2">
                    <div className="text-xs text-slate-500 mb-1">Primary Chain</div>
                    <div className="text-slate-200">{targetSourceChainId || primaryChainId}</div>
                </div>
                <div className="bg-slate-900/60 border border-slate-700/60 rounded-lg px-3 py-2">
                    <div className="text-xs text-slate-500 mb-1">Staged Path</div>
                    <div className="text-slate-200 break-all">{targetSourcePath || 'Will stage at submit'}</div>
                </div>
            </div>

            {targetStructure && targetStructure.models.length > 1 && (
                <div className="max-w-xs">
                    <label className="text-xs text-slate-400 block mb-1">Target Model</label>
                    <select
                        value={selectedTargetModel ?? targetStructure.models[0]?.modelNumber ?? 1}
                        onChange={(e) => setSelectedTargetModel(Number(e.target.value) || 1)}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    >
                        {targetStructure.models.map((model) => (
                            <option key={model.modelNumber} value={model.modelNumber}>{model.label}</option>
                        ))}
                    </select>
                </div>
            )}

            {targetPreview.structureUrl && (
                <div className="rounded-xl border border-slate-700/60 bg-slate-950/50 overflow-hidden">
                    <div className="flex items-center justify-between px-3 py-2 border-b border-slate-800 text-xs text-slate-400">
                        <span>Interactive 3D structure viewer</span>
                        <span>{targetPreview.format.toUpperCase()}</span>
                    </div>
                    <EpitopeMolstarViewer
                        structureUrl={targetPreview.structureUrl}
                        format={targetPreview.format}
                        height={300}
                        sourceLabel={targetSource.name}
                        selectedResidueRefs={selectedResidueRefs}
                        onResidueRefClick={on3DResidueClick}
                    />
                    <div className="px-3 py-2 text-xs text-slate-500 border-t border-slate-800">
                        Click 3D or 2D residues to select positions on chain {targetSourceChainId || primaryChainId || 'A'}.
                    </div>
                </div>
            )}
            {(activeTargetChain || sequence) && (
                <StructureResidueStrip
                    chain={activeTargetChain}
                    sequence={sequence}
                    chainId={targetSourceChainId || primaryChainId || 'A'}
                    selectedPositions={selectedSeqPositions}
                    onSelectionChange={setSelectedSeqPositions}
                    onResidueFocus={setFocusedResidue}
                />
            )}

            {complexMode ? (
                <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
                    {usesBoltz && !isBoltzApi && (
                        <div className="p-3 bg-blue-500/10 border border-blue-500/30 rounded-lg">
                            <label className="text-xs text-blue-100/80 block mb-1">Boltz target geometry</label>
                            <select
                                value={boltzTargetGeometryMode}
                                onChange={(e) => setBoltzTargetGeometryMode(e.target.value as TargetGeometryMode)}
                                className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                            >
                                <option value="flexible">Flexible</option>
                                <option value="conditioned">Conditioned</option>
                                <option value="frozen">Hard Frozen</option>
                            </select>
                            <p className="mt-2 text-xs text-blue-100/70">Conditioned steers target; Hard Frozen restores exact coordinates.</p>
                        </div>
                    )}
                    {usesProtenix && (
                        <div className="p-3 bg-violet-500/10 border border-violet-500/30 rounded-lg">
                            <label className="text-xs text-violet-100/80 block mb-1">Protenix target geometry</label>
                            <select
                                value={protenixTargetGeometryMode}
                                onChange={(e) => setProtenixTargetGeometryMode(e.target.value as TargetGeometryMode)}
                                className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                            >
                                <option value="flexible">Flexible</option>
                                <option value="conditioned">Conditioned</option>
                                <option value="frozen">Hard Frozen</option>
                            </select>
                            <p className="mt-2 text-xs text-violet-100/70">Conditioned guides target; Hard Frozen restores exact coordinates.</p>
                        </div>
                    )}
                </div>
            ) : (
                <p className="text-xs text-amber-200">Add a complex component or shared target to enable conditioning.</p>
            )}
        </div>
    );
}
