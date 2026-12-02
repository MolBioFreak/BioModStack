import { useEffect, useState } from 'react';
import { useInputOwnership } from '../useInputOwnership';
import { calculatePrimerTm, type PrimerTmResult, type PrimerTmSettings } from '../../../../lib/api';
import { inferSequenceTypeFromSequence } from '../../utils/nucleotides';
import { formatTm } from './primerHelpers';

export function SliderField({
    label,
    value,
    min,
    max,
    step = 1,
    onChange,
    format = (current: number) => String(current),
}: {
    label: string;
    value: number;
    min: number;
    max: number;
    step?: number;
    onChange: (value: number) => void;
    format?: (value: number) => string;
}) {
    return (
        <label className="space-y-1.5">
            <div className="flex items-center justify-between gap-3 text-[11px] uppercase tracking-[0.12em] text-slate-500">
                <span>{label}</span>
                <span className="text-slate-300">{format(value)}</span>
            </div>
            <input
                type="range"
                min={min}
                max={max}
                step={step}
                value={value}
                onChange={(event) => onChange(Number(event.target.value))}
                className="w-full accent-violet-500"
            />
            <div className="flex items-center justify-between text-[10px] text-slate-600">
                <span>{format(min)}</span>
                <span>{format(max)}</span>
            </div>
        </label>
    );
}

/** Direct duplex calculation is independent of template-derived annealing Tm. */
export function PrimerDuplexTm({ sequence, settings }: { sequence: string; settings: PrimerTmSettings }) {
    const [complement, setComplement] = useState('');
    const [shift, setShift] = useState(0);
    const [sequenceType, setSequenceType] = useState<'dna' | 'rna'>(inferSequenceTypeFromSequence(sequence));
    const [state, setState] = useState<{ token: object; value: PrimerTmResult } | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [loading, setLoading] = useState(false);
    const owner = useInputOwnership([sequence, complement, shift, sequenceType, settings]);
    const result = state?.token === owner.token ? state.value : null;
    useEffect(() => { setError(null); setLoading(false); }, [owner.token]);

    const calculate = async () => {
        setLoading(true); setError(null); setState(null);
        try {
            const response = await calculatePrimerTm({
                primers: [{ sequence, sequence_type: sequenceType, complement_sequence: complement.trim() || undefined, shift }],
                settings,
            });
            if (owner.isCurrent() && response.data[0]) setState({ token: owner.token, value: response.data[0] });
        } catch (err) {
            if (owner.isCurrent()) setError(err instanceof Error ? err.message : 'Duplex Tm calculation failed');
        } finally { if (owner.isCurrent()) setLoading(false); }
    };

    return (
        <details className="rounded border border-slate-700 p-2 text-xs text-slate-300">
            <summary>Advanced duplex Tm</summary>
            <p className="my-2">Compare the full oligo above with an explicit strand. This separate result does not change its template binding or saved primer Tm. DNA nearest-neighbor models support available mismatch and dangling-end tables; RNA supports perfectly paired overlap at its reference condition.</p>
            <label className="block">Oligo molecule
                <select aria-label="Duplex oligo molecule" value={sequenceType} onChange={e => setSequenceType(e.target.value as 'dna' | 'rna')} className="ml-2 bg-slate-700">
                    <option value="dna">DNA</option>
                    <option value="rna">RNA</option>
                </select>
            </label>
            <label className="mt-2 block">Complementary strand (3′→5′)
                <input aria-label="Complementary strand (3′→5′)" value={complement} onChange={e => setComplement(e.target.value.toUpperCase())} placeholder="Blank: perfect complement" className="mt-1 w-full bg-slate-700 p-1 font-mono" />
            </label>
            <label className="mt-2 block">Strand shift (nt)
                <input aria-label="Duplex strand shift" type="number" step={1} value={shift} onChange={e => setShift(Number(e.target.value))} className="ml-2 w-20 bg-slate-700 p-1" />
            </label>
            <p className="my-1 text-slate-400">Positive shift places the oligo to the right: +1 aligns its first base with the second complementary-strand base. Use negative values for the opposite offset.</p>
            <button type="button" disabled={!sequence || !Number.isInteger(shift) || loading} onClick={() => void calculate()} className="my-2 rounded bg-violet-700 px-2 py-1 disabled:opacity-50">
                {loading ? 'Calculating duplex…' : 'Calculate duplex Tm'}
            </button>
            {error && <p role="alert">{error}</p>}
            {result && (
                <div role="status">
                    <p>Duplex Tm: {formatTm(result)}</p>
                    {result.warnings.map(warning => <p className="text-amber-300" key={warning}>{warning}</p>)}
                    {result.effective_input && <p className="break-all text-slate-400">Calculated {result.effective_input.sequence} ({result.effective_input.sequence_type}); complement {result.effective_input.complement_sequence || 'perfect complement'}; shift {result.effective_input.shift ?? 0} nt. Model {result.algorithm_label}; salt {result.salt_correction_label}.</p>}
                </div>
            )}
        </details>
    );
}
