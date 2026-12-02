import type { OpenDDEMaskedChainDraft, OpenDDEPolymerType } from './OpenDDEBackboneDesignModel';

interface OpenDDEMaskedChainsEditorProps {
    chains: OpenDDEMaskedChainDraft[];
    defaultPolymer: OpenDDEPolymerType;
    onChange: (next: OpenDDEMaskedChainDraft[]) => void;
}

export function OpenDDEMaskedChainsEditor({
    chains,
    defaultPolymer,
    onChange,
}: OpenDDEMaskedChainsEditorProps) {
    const updateRow = (index: number, patch: Partial<OpenDDEMaskedChainDraft>) => {
        onChange(chains.map((row, i) => (i === index ? { ...row, ...patch } : row)));
    };
    const addRow = () => {
        onChange([
            ...chains,
            { sequence: '', polymer_type: defaultPolymer, count: 1, name: `chain_${chains.length + 1}` },
        ]);
    };
    const removeRow = (index: number) => {
        onChange(chains.filter((_, i) => i !== index));
    };

    return (
        <div className="rounded border p-3 text-xs space-y-2" data-testid="opendde-masked-chains-editor">
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <span className="font-medium">Multi-chain masked design ({chains.length})</span>
                    <p className="text-[11px] opacity-75">
                        Optional paired multi-chain redesign (e.g. VH CDR-H3 + VL CDR-L3). Overrides single masked sequence/lengths when populated.
                    </p>
                </div>
                <button
                    type="button"
                    className="rounded border px-2 py-1 text-xs font-medium hover:bg-slate-800"
                    onClick={addRow}
                >
                    Add masked chain
                </button>
            </div>
            {chains.map((row, idx) => (
                <div key={idx} className="grid grid-cols-1 md:grid-cols-6 gap-2 rounded border border-slate-700/60 p-2">
                    <label className="block md:col-span-3">
                        <span>Chain {idx + 1} masked sequence</span>
                        <input
                            aria-label={`Masked chain ${idx + 1} sequence`}
                            type="text"
                            placeholder="EVQL...XXXXXX...WGQG"
                            className="mt-1 w-full rounded border px-2 py-1 font-mono"
                            value={row.sequence}
                            onChange={(e) => updateRow(idx, { sequence: e.target.value })}
                        />
                    </label>
                    <label className="block">
                        <span>Polymer</span>
                        <select
                            aria-label={`Masked chain ${idx + 1} polymer`}
                            className="mt-1 w-full rounded border px-2 py-1"
                            value={row.polymer_type}
                            onChange={(e) => updateRow(idx, { polymer_type: e.target.value as OpenDDEPolymerType })}
                        >
                            <option value="protein">protein (X)</option>
                            <option value="rna">rna (N)</option>
                            <option value="dna">dna (N)</option>
                        </select>
                    </label>
                    <label className="block">
                        <span>Copies</span>
                        <input
                            aria-label={`Masked chain ${idx + 1} copies`}
                            type="number"
                            min={1}
                            max={8}
                            className="mt-1 w-full rounded border px-2 py-1"
                            value={row.count}
                            onChange={(e) => updateRow(idx, { count: Number(e.target.value) || 1 })}
                        />
                    </label>
                    <div className="flex flex-col justify-between gap-1">
                        <label className="block">
                            <span>Label</span>
                            <input
                                aria-label={`Masked chain ${idx + 1} name`}
                                type="text"
                                placeholder="VH"
                                className="mt-1 w-full rounded border px-2 py-1"
                                value={row.name ?? ''}
                                onChange={(e) => updateRow(idx, { name: e.target.value })}
                            />
                        </label>
                        <button
                            type="button"
                            className="rounded border border-red-500/40 px-2 py-0.5 text-[11px] text-red-300"
                            onClick={() => removeRow(idx)}
                        >
                            Remove chain {idx + 1}
                        </button>
                    </div>
                </div>
            ))}
        </div>
    );
}
