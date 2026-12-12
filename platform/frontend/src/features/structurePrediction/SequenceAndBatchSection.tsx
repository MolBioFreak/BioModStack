import { useRef, useState } from 'react';
import {
    AUTO_CHUNK_THRESHOLD,
    DEFAULT_APO_CHUNK_SIZE,
    formatBatchJobChunkPreview,
    parseBulkSequenceInput,
    type BulkBatchFormat,
} from '../../lib/bulkBatchParser';
import { predictionSequences } from '../../lib/predictionSequences';
import { StructureMutagenesisPanel } from '../../components/StructureMutagenesisPanel';
import type { Chain } from '../../utils/pdbUtils';
import type { VariantSequence } from '../../utils/mutationUtils';
import type { ChainDisplayNameItem, FocusedResidueState, ProteinBatchTarget } from './types';

interface SequenceAndBatchSectionProps {
    primaryInput: string;
    sequence: string;
    sequenceName: string;
    setSequenceName: (name: string) => void;
    primaryChainId?: string;
    chainDisplayItems?: ChainDisplayNameItem[];
    onChainLabelChange?: (chainId: string, value: string) => void;
    sequenceError?: string;
    geometryResetNotice: string | null;
    onPrimarySequenceEdit: (raw: string, normalized: string) => void;
    onOpenImportModal: () => void;
    onOpenSaveModal: () => void;
    showParallelJobs: boolean;
    numParallelJobs: number;
    setNumParallelJobs: (n: number) => void;
    hasBatchEntries: boolean;
    showSequenceBatch: boolean;
    activeBatchTargetSequence: string;
    activeBatchTargetChainId: string;
    activeBatchTargetChain: Chain | null;
    selectedSeqPositions: Set<number>;
    setSelectedSeqPositions: (positions: Set<number>) => void;
    focusedResidue: FocusedResidueState | null;
    onApplyVariantsToBatch: (variants: VariantSequence[], mode: 'replace' | 'append') => void;
    initialMutagenesisVariants: VariantSequence[];
    defaultMutagenesisOpen: boolean;
    sequenceBatchPrefix: string;
    setSequenceBatchPrefix: (prefix: string) => void;
    complexMode: boolean;
    proteinBatchTargets: ProteinBatchTarget[];
    replacementError?: string;
    resolvedSequenceBatchComponentId: string;
    setSequenceBatchComponentId: (id: string) => void;
    batchEntriesPreview: Array<{ name: string; sequence: string }>;
    sequenceBatchInput: string;
    setSequenceBatchInput: (input: string) => void;
    batchFormat?: BulkBatchFormat;
    batchChainCount?: number;
    batchUniqueMonomerCount?: number;
    showBatchChunkingControls?: boolean;
    sequenceBatchAutoSplit?: boolean;
    setSequenceBatchAutoSplit?: (enabled: boolean) => void;
    sequenceBatchChunkSize?: number;
    setSequenceBatchChunkSize?: (size: number) => void;
}

export function SequenceAndBatchSection({
    primaryInput,
    sequence,
    sequenceName,
    setSequenceName,
    primaryChainId = 'A',
    chainDisplayItems = [],
    onChainLabelChange,
    sequenceError,
    geometryResetNotice,
    onPrimarySequenceEdit,
    onOpenImportModal,
    onOpenSaveModal,
    showParallelJobs,
    numParallelJobs,
    setNumParallelJobs,
    hasBatchEntries,
    showSequenceBatch,
    activeBatchTargetSequence,
    activeBatchTargetChainId,
    activeBatchTargetChain,
    selectedSeqPositions,
    setSelectedSeqPositions,
    focusedResidue,
    onApplyVariantsToBatch,
    initialMutagenesisVariants,
    defaultMutagenesisOpen,
    sequenceBatchPrefix,
    setSequenceBatchPrefix,
    complexMode,
    proteinBatchTargets,
    replacementError,
    resolvedSequenceBatchComponentId,
    setSequenceBatchComponentId,
    batchEntriesPreview,
    sequenceBatchInput,
    setSequenceBatchInput,
    batchChainCount = 0,
    batchUniqueMonomerCount = 0,
    showBatchChunkingControls,
    sequenceBatchAutoSplit = true,
    setSequenceBatchAutoSplit,
    sequenceBatchChunkSize = DEFAULT_APO_CHUNK_SIZE,
    setSequenceBatchChunkSize,
}: SequenceAndBatchSectionProps) {
    const batchFileInputRef = useRef<HTMLInputElement | null>(null);
    const [batchImportStatus, setBatchImportStatus] = useState<string | null>(null);
    const [batchImportError, setBatchImportError] = useState<string | null>(null);
    const shouldShowChunkControls = showBatchChunkingControls ?? batchEntriesPreview.length > AUTO_CHUNK_THRESHOLD;

    const handleBatchFileChange = async (file: File | null) => {
        if (!file) return;
        setBatchImportError(null);
        setBatchImportStatus(null);
        try {
            const text = await file.text();
            const parsed = parseBulkSequenceInput(text, { prefix: sequenceBatchPrefix, filename: file.name });
            setSequenceBatchInput(text);
            if (parsed.error) {
                setBatchImportError(parsed.error);
            } else {
                const count = parsed.entries.length;
                const multiNote = parsed.chainCount > 1
                    ? ` (${parsed.chainCount} chains/row, ${parsed.uniqueSequences.length} unique monomers)`
                    : '';
                setBatchImportStatus(
                    `Loaded ${count} ${count === 1 ? 'sequence' : 'sequences'} from ${file.name}${multiNote}`,
                );
            }
        } catch (error: unknown) {
            setBatchImportError(error instanceof Error ? error.message : 'Failed to read uploaded sequence file.');
        }
    };

    return (
        <>
            <div>
                <div className="flex justify-between items-center mb-2">
                    <label className="block text-sm font-medium text-slate-400">
                        Amino Acid Sequence
                        <span className="text-red-400 ml-1">*</span>
                    </label>
                    <div className="flex gap-2 items-center">
                        <button
                            onClick={onOpenImportModal}
                            className="px-3 py-1.5 bg-slate-800 hover:bg-slate-700 border border-slate-600 text-slate-300 text-xs rounded-lg transition-colors flex items-center gap-1.5"
                        >
                            <span>📂</span> Select Input / Import
                        </button>
                        {sequence.length > 0 && (
                            <button
                                onClick={onOpenSaveModal}
                                className="px-3 py-1.5 bg-emerald-600/20 hover:bg-emerald-600/30 text-emerald-400 text-xs rounded-lg transition-colors border border-emerald-600/30"
                            >
                                Save to Library
                            </button>
                        )}
                    </div>
                </div>
                <textarea
                    value={primaryInput}
                    onChange={(e) => {
                        const raw = e.target.value;
                        const record = predictionSequences(raw, 'primary').entries[0];
                        const nextSeq = record?.sequence ?? raw;
                        onPrimarySequenceEdit(nextSeq, nextSeq);
                        if (record?.name) {
                            setSequenceName(record.name);
                            onChainLabelChange?.(primaryChainId || 'A', record.name);
                        }
                    }}
                    placeholder="Enter amino acid sequence (A-Z)..."
                    rows={5}
                    className="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2.5 text-white text-sm font-mono resize-y focus:ring-2 focus:ring-blue-500 outline-none"
                />
                {sequenceError && (
                    <p role="alert" className="mt-2 rounded-lg border border-red-500/40 bg-red-950/40 px-3 py-2 text-xs text-red-200">
                        {sequenceError}
                    </p>
                )}
                {geometryResetNotice && (
                    <p role="status" className="mt-2 rounded-lg border border-amber-500/40 bg-amber-950/40 px-3 py-2 text-xs text-amber-200">
                        {geometryResetNotice}
                    </p>
                )}
                {primaryInput && (
                    <div className="mt-2 flex justify-between items-center text-xs text-slate-500">
                        <span>{sequence.length} aa</span>
                        <button type="button" onClick={() => onPrimarySequenceEdit('', '')} className="text-red-400 hover:text-red-300">Clear</button>
                    </div>
                )}
            </div>

            <div className={`grid ${showParallelJobs ? 'grid-cols-2' : 'grid-cols-1'} gap-4`}>
                <div>
                    <label className="block text-sm font-medium text-slate-400 mb-2">Sequence Name</label>
                    <input
                        type="text"
                        value={sequenceName}
                        onChange={(e) => setSequenceName(e.target.value)}
                        className="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2 text-white text-sm"
                        placeholder="predicted"
                    />
                </div>
                {showParallelJobs && (
                    <div>
                        <label className="block text-sm font-medium text-slate-400 mb-2">Parallel Jobs</label>
                        <input
                            type="number"
                            value={numParallelJobs}
                            onChange={(e) => setNumParallelJobs(Math.max(1, Math.min(500, parseInt(e.target.value) || 1)))}
                            min={1}
                            max={500}
                            disabled={hasBatchEntries}
                            className={`w-full border border-slate-700 rounded-lg px-3 py-2 text-white text-sm ${hasBatchEntries ? 'bg-slate-800/70 cursor-not-allowed text-slate-500' : 'bg-slate-900'}`}
                        />
                        {hasBatchEntries && (
                            <p className="mt-1 text-xs text-slate-500">Ignored while sequence batch entries are present.</p>
                        )}
                    </div>
                )}
            </div>

            {chainDisplayItems.length > 0 && (sequence.length > 0 || complexMode || chainDisplayItems.some((item) => item.value.trim().length > 0)) && (
                <div className="rounded-lg border border-slate-700/60 bg-slate-900/40 p-3 space-y-2" aria-label="Chain display names">
                    <div className="flex flex-wrap items-baseline justify-between gap-2">
                        <span className="text-xs font-semibold text-slate-200">Chain Display Names</span>
                        <span className="text-[11px] text-slate-500">Presentation labels only; model inference inputs stay unchanged.</span>
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                        {chainDisplayItems.map((item) => (
                            <div key={item.chainId}>
                                <label
                                    htmlFor={`chain-display-name-${item.chainId}`}
                                    className="block text-xs text-slate-400 mb-1"
                                >
                                    Chain {item.chainId} <span className="text-slate-500">({item.role})</span>
                                </label>
                                <input
                                    id={`chain-display-name-${item.chainId}`}
                                    aria-label={`Chain ${item.chainId} display name`}
                                    type="text"
                                    maxLength={120}
                                    value={item.value}
                                    onChange={(e) => onChainLabelChange?.(item.chainId, e.target.value)}
                                    placeholder={item.placeholder}
                                    className="w-full bg-slate-900 border border-slate-700 rounded-lg px-2.5 py-1.5 text-white text-xs focus:border-blue-500 outline-none"
                                />
                            </div>
                        ))}
                    </div>
                </div>
            )}

            {showSequenceBatch && (
                <>
                    <StructureMutagenesisPanel
                        baseSequence={activeBatchTargetSequence}
                        chainId={activeBatchTargetChainId}
                        activeChain={activeBatchTargetChain}
                        selectedPositions={selectedSeqPositions}
                        onSelectedPositionsChange={setSelectedSeqPositions}
                        focusedResidue={focusedResidue}
                        onApplyVariantsToBatch={onApplyVariantsToBatch}
                        initialVariants={initialMutagenesisVariants}
                        defaultOpen={defaultMutagenesisOpen}
                    />
                    <div className="border border-slate-700/50 rounded-lg p-4 space-y-4">
                        <div className="flex flex-wrap items-start justify-between gap-2">
                            <div>
                                <h3 className="text-sm font-semibold text-slate-200">Sequence Matrix Batch</h3>
                                <p className="text-xs text-slate-500">FASTA, CSV/TSV, or one sequence per line.</p>
                            </div>
                            <div className="flex items-center gap-2">
                                <input
                                    ref={batchFileInputRef}
                                    type="file"
                                    accept=".fasta,.fa,.faa,.fna,.csv,.tsv,.tab,.txt"
                                    aria-label="Import FASTA or CSV batch file"
                                    className="hidden"
                                    onChange={(e) => {
                                        const file = e.target.files?.[0] ?? null;
                                        void handleBatchFileChange(file);
                                        e.target.value = '';
                                    }}
                                />
                                <button
                                    type="button"
                                    onClick={() => batchFileInputRef.current?.click()}
                                    className="px-2.5 py-1 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] hover:bg-[var(--bg-secondary)] text-[var(--text-primary)] text-xs transition-colors"
                                >
                                    Import FASTA / CSV
                                </button>
                            </div>
                        </div>
                        {batchImportStatus && (
                            <p role="status" className="text-xs text-[var(--text-secondary)]">
                                {batchImportStatus}
                            </p>
                        )}
                        {batchImportError && (
                            <p role="alert" className="text-xs text-[var(--error)]">
                                {batchImportError}
                            </p>
                        )}
                        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                            <div>
                                <label className="text-xs text-slate-400 block mb-1">Default Name Prefix</label>
                                <input
                                    type="text"
                                    value={sequenceBatchPrefix}
                                    onChange={(e) => setSequenceBatchPrefix(e.target.value)}
                                    className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-white text-sm"
                                    placeholder="variant"
                                />
                            </div>
                            {complexMode && (proteinBatchTargets.length > 1 || replacementError) && (
                                <div>
                                    <label className="text-xs text-slate-400 block mb-1">Replace Protein Component</label>
                                    <select
                                        value={resolvedSequenceBatchComponentId}
                                        onChange={(e) => setSequenceBatchComponentId(e.target.value)}
                                        className="w-full bg-slate-900 border border-slate-700 rounded px-3 py-2 text-white text-sm"
                                    >
                                        {proteinBatchTargets.map((entry) => (
                                            <option key={entry.id} value={entry.id}>
                                                {entry.role}: {entry.name}
                                            </option>
                                        ))}
                                    </select>
                                </div>
                            )}
                            <div className="bg-slate-900/60 border border-slate-700/60 rounded-lg px-3 py-2">
                                <div className="text-xs text-slate-500 mb-1">Parsed Variants</div>
                                <div className="text-white text-sm">{batchEntriesPreview.length}</div>
                                <div className="text-xs text-slate-500 mt-1">
                                    {batchEntriesPreview[0]?.name ? `First: ${batchEntriesPreview[0].name}` : 'Paste FASTA or lines to enable'}
                                </div>
                            </div>
                        </div>
                        <textarea
                            value={sequenceBatchInput}
                            onChange={(e) => setSequenceBatchInput(e.target.value)}
                            placeholder={'>sample_001\nQVQLVESGGGLVQ...\n>sample_002\nQVQLVESGGGLVQ...\n\nor CSV / TSV:\nname,sequence\nsample_003,QVQLVESGGGLVQ...'}
                            rows={7}
                            className="w-full bg-slate-900 border border-slate-700 rounded-lg px-3 py-2.5 text-white text-sm font-mono resize-y focus:ring-2 focus:ring-blue-500 outline-none"
                        />
                        {shouldShowChunkControls && setSequenceBatchChunkSize && (
                            <div className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-3 py-2 flex flex-wrap items-center justify-between gap-3 text-xs">
                                <div className="flex flex-wrap items-center gap-3">
                                    <label className="flex items-center gap-1.5 text-[var(--text-primary)] cursor-pointer">
                                        <input
                                            type="checkbox"
                                            checked={sequenceBatchAutoSplit}
                                            onChange={(e) => setSequenceBatchAutoSplit?.(e.target.checked)}
                                            className="w-3.5 h-3.5 rounded border-[var(--border-primary)] bg-[var(--bg-primary)]"
                                        />
                                        <span>Auto-split into batches</span>
                                    </label>
                                    <label className="flex items-center gap-1.5 text-[var(--text-secondary)]">
                                        <span>Chunk size</span>
                                        <input
                                            type="number"
                                            aria-label="Chunk size"
                                            min={1}
                                            max={500}
                                            step={1}
                                            disabled={!sequenceBatchAutoSplit}
                                            value={sequenceBatchChunkSize}
                                            onChange={(e) => setSequenceBatchChunkSize(Math.max(1, Math.min(500, Number.parseInt(e.target.value, 10) || 1)))}
                                            className="w-16 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)] disabled:opacity-50"
                                        />
                                    </label>
                                </div>
                                <span className="text-[var(--text-secondary)] font-medium">
                                    {formatBatchJobChunkPreview(batchEntriesPreview.length, sequenceBatchChunkSize, sequenceBatchAutoSplit)}
                                </span>
                            </div>
                        )}
                        {batchEntriesPreview.length > 0 && (
                            <div className="text-xs text-slate-400 bg-slate-900/50 border border-slate-800 rounded-lg px-3 py-2">
                                Batch varies chain {activeBatchTargetChainId}; single-sequence fanout ignored.
                                {batchChainCount > 1 && (
                                    <span className="ml-2 text-[var(--text-muted)]">
                                        Multi-chain input: {batchChainCount} chains/row ({batchUniqueMonomerCount} unique monomers).
                                    </span>
                                )}
                            </div>
                        )}
                    </div>
                </>
            )}
        </>
    );
}
