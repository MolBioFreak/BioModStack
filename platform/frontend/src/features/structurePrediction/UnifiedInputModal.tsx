import MolstarViewer from '../../components/MolstarViewer';
import { SequenceManager } from '../../components/SequenceManager';
import { TargetAntigenSelector, type SelectedTarget } from '../../components/TargetAntigenSelector';
import type { buildTargetPreviewSelections } from '../../components/structurePredictionUiState.js';
import type { Chain, ParsedPDB } from '../../utils/pdbUtils';

interface UnifiedInputModalProps {
    inputModalTab: 'library' | 'pdb';
    setInputModalTab: (tab: 'library' | 'pdb') => void;
    onClose: () => void;
    sequenceToSave: { sequence: string; name: string } | null;
    onSelectLibrarySequence: (seq: { sequence: string; name: string }) => void;
    importError: string | null;
    parsedChains: Chain[];
    closePdbModalState: () => void;
    modalParsedStructure: ParsedPDB | null;
    modalSelectedModel: number;
    setModalSelectedModel: (model: number) => void;
    modalPreview: { structureUrl: string | null; format: 'pdb' | 'cif' };
    modalPreviewSelections: ReturnType<typeof buildTargetPreviewSelections>;
    selectedChainIndices: Set<number>;
    toggleChainSelection: (index: number) => void;
    onMultiChainImport: () => void;
    onPdbSelect: (target: SelectedTarget | null) => void;
    targetSource: SelectedTarget | null;
}

export function UnifiedInputModal({
    inputModalTab,
    setInputModalTab,
    onClose,
    sequenceToSave,
    onSelectLibrarySequence,
    importError,
    parsedChains,
    closePdbModalState,
    modalParsedStructure,
    modalSelectedModel,
    setModalSelectedModel,
    modalPreview,
    modalPreviewSelections,
    selectedChainIndices,
    toggleChainSelection,
    onMultiChainImport,
    onPdbSelect,
    targetSource,
}: UnifiedInputModalProps) {
    return (
        <div className="fixed inset-0 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4 z-50">
            <div className="bg-slate-900 border border-slate-700 rounded-xl w-full max-w-4xl max-h-[85vh] h-[80vh] flex flex-col shadow-2xl">
                <div className="flex border-b border-slate-700 bg-slate-800/50 rounded-t-xl">
                    <button
                        onClick={() => setInputModalTab('library')}
                        className={`flex-1 py-4 text-sm font-medium transition-colors border-b-2 ${inputModalTab === 'library'
                            ? 'border-emerald-500 text-emerald-400 bg-slate-800'
                            : 'border-transparent text-slate-400 hover:text-slate-200 hover:bg-slate-800/50'
                        }`}
                    >
                        Sequence Library
                    </button>
                    <button
                        onClick={() => setInputModalTab('pdb')}
                        className={`flex-1 py-4 text-sm font-medium transition-colors border-b-2 ${inputModalTab === 'pdb'
                            ? 'border-blue-500 text-blue-400 bg-slate-800'
                            : 'border-transparent text-slate-400 hover:text-slate-200 hover:bg-slate-800/50'
                        }`}
                    >
                        Import from PDB / mmCIF
                    </button>
                    <button
                        type="button"
                        onClick={onClose}
                        className="px-5 text-slate-400 hover:text-white hover:bg-slate-800/50 rounded-tr-xl transition-colors"
                    >
                        ✕
                    </button>
                </div>

                <div className="flex-1 overflow-hidden relative">
                    {inputModalTab === 'library' && (
                        <div className="absolute inset-0 p-5 overflow-auto">
                            <SequenceManager
                                onSelect={onSelectLibrarySequence}
                                initialSequence={sequenceToSave?.sequence}
                                initialName={sequenceToSave?.name}
                                onClose={onClose}
                            />
                        </div>
                    )}

                    {inputModalTab === 'pdb' && (
                        <div className="absolute inset-0 p-5 overflow-auto">
                            {importError && (
                                <p role="alert" className="mb-3 rounded-lg border border-red-500/40 bg-red-950/40 px-3 py-2 text-xs text-red-200">
                                    {importError}
                                </p>
                            )}
                            {parsedChains.length > 0 ? (
                                <div className="space-y-4">
                                    <div className="flex items-center justify-between">
                                        <h3 className="text-lg font-medium text-slate-200">Select Chain</h3>
                                        <button onClick={closePdbModalState} className="text-sm text-slate-400 hover:text-white">
                                            ← Back to search
                                        </button>
                                    </div>
                                    {modalParsedStructure && modalParsedStructure.models.length > 1 && (
                                        <div className="max-w-xs">
                                            <label className="block text-sm font-medium text-slate-400 mb-2">Source Model</label>
                                            <select
                                                value={modalSelectedModel}
                                                onChange={(e) => setModalSelectedModel(Number(e.target.value) || 1)}
                                                className="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-white text-sm"
                                            >
                                                {modalParsedStructure.models.map((model) => (
                                                    <option key={model.modelNumber} value={model.modelNumber}>{model.label}</option>
                                                ))}
                                            </select>
                                        </div>
                                    )}
                                    <p className="text-sm text-slate-500">
                                        Multiple chains found in the selected structure. Choose the model and chain set you want to import.
                                    </p>
                                    {modalPreview.structureUrl && (
                                        <div className="rounded-xl border border-slate-700/60 bg-slate-950/50 overflow-hidden">
                                            <div className="flex items-center justify-between px-3 py-2 border-b border-slate-800 text-xs text-slate-400">
                                                <span>Source mini-viewer</span>
                                                <span>{modalPreview.format.toUpperCase()}</span>
                                            </div>
                                            <MolstarViewer
                                                structureUrl={modalPreview.structureUrl}
                                                format={modalPreview.format}
                                                height={260}
                                                hideControls={true}
                                                alphafoldView={false}
                                                selections={modalPreviewSelections}
                                                label={modalPreviewSelections[0]?.chain_id}
                                            />
                                            <div className="px-3 py-2 text-xs text-slate-500 border-t border-slate-800">
                                                Selected chains are highlighted in blue; the first selected chain becomes the imported primary target.
                                            </div>
                                        </div>
                                    )}
                                    <div className="grid gap-2">
                                        {parsedChains.map((chain, i) => {
                                            const isSelected = selectedChainIndices.has(i);
                                            return (
                                                <div
                                                    key={i}
                                                    onClick={() => toggleChainSelection(i)}
                                                    className={`flex items-center justify-between p-3 border rounded-lg cursor-pointer transition-colors ${isSelected
                                                        ? 'bg-blue-600/20 border-blue-500'
                                                        : 'bg-slate-800 border-slate-700 hover:border-slate-500'
                                                    }`}
                                                >
                                                    <div className="flex items-center gap-3">
                                                        <div className={`w-5 h-5 rounded border flex items-center justify-center ${isSelected
                                                            ? 'bg-blue-500 border-blue-500 text-white'
                                                            : 'border-slate-500 bg-transparent'
                                                        }`}>
                                                            {isSelected && <svg className="w-3.5 h-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path strokeLinecap="round" strokeLinejoin="round" strokeWidth={3} d="M5 13l4 4L19 7" /></svg>}
                                                        </div>
                                                        <div>
                                                            <div className={`font-medium ${isSelected ? 'text-blue-300' : 'text-slate-300'}`}>
                                                                Chain {chain.id}
                                                                {chain.name && (
                                                                    <span className="ml-2 text-xs font-normal text-slate-400">
                                                                        · {chain.name}
                                                                    </span>
                                                                )}
                                                            </div>
                                                        </div>
                                                    </div>
                                                    <div className="text-xs font-mono text-slate-400 bg-slate-900/50 px-2 py-1 rounded">
                                                        {chain.sequence.length} aa
                                                    </div>
                                                </div>
                                            );
                                        })}
                                    </div>

                                    {selectedChainIndices.size > 0 && (
                                        <div className="pt-4 flex justify-end">
                                            <button
                                                onClick={onMultiChainImport}
                                                className="px-4 py-2 bg-blue-600 hover:bg-blue-500 text-white rounded-lg font-medium transition-colors shadow-lg shadow-blue-900/20"
                                            >
                                                Import {selectedChainIndices.size} Chain{selectedChainIndices.size > 1 ? 's' : ''}
                                            </button>
                                        </div>
                                    )}
                                </div>
                            ) : (
                                <TargetAntigenSelector onSelect={onPdbSelect} selectedTarget={targetSource} />
                            )}
                        </div>
                    )}
                </div>
            </div>
        </div>
    );
}
