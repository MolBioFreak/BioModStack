import { useMemo, useState } from 'react';
import {
    CANONICAL_AMINO_ACIDS,
    formatFrustrationStateLabel,
    formatResidueIdentityLabel,
    type FrustratometerContactMutationCell,
    type FrustratometerContactMutationsResponse,
    type FrustratometerResidueRow,
    type FrustratometerSingleResidueMutationRow,
    type FrustratometerState,
} from '../../lib/frustratometerApi';

function cellBackground(state: FrustratometerState | null | undefined, value: number | null): string {
    if (value == null || !Number.isFinite(value) || !state || state === 'unavailable') {
        return 'bg-slate-800/80 text-slate-500';
    }
    if (state === 'highly') return 'bg-rose-600/80 text-white';
    if (state === 'minimally') return 'bg-cyan-600/80 text-white';
    return 'bg-amber-500/70 text-slate-950';
}

function energyBackground(value: number | null, minE: number, maxE: number): string {
    if (value == null || !Number.isFinite(value)) return 'bg-slate-800/80 text-slate-500';
    const span = maxE - minE;
    if (span <= 1e-8) return 'bg-slate-700/80 text-slate-100';
    const norm = (value - minE) / span;
    if (norm <= 0.33) return 'bg-cyan-700/80 text-white';
    if (norm >= 0.67) return 'bg-rose-700/80 text-white';
    return 'bg-amber-600/70 text-slate-950';
}

export interface FrustratometerLandscapeOverviewProps {
    residues: readonly FrustratometerResidueRow[];
    mutations: readonly FrustratometerSingleResidueMutationRow[];
    aminoAcids?: readonly string[];
    selectedResidueKey: string | null;
    selectedMutantAa: string | null;
    onSelectCell: (residueKey: string, mutantAa: string) => void;
}

export function FrustratometerLandscapeOverview({
    residues,
    mutations,
    aminoAcids = CANONICAL_AMINO_ACIDS,
    selectedResidueKey,
    selectedMutantAa,
    onSelectCell,
}: FrustratometerLandscapeOverviewProps) {
    const [displayMetric, setDisplayMetric] = useState<'frst_index' | 'mutant_energy'>('frst_index');

    const byKey = useMemo(() => {
        const map = new Map<string, Map<string, FrustratometerSingleResidueMutationRow>>();
        for (const row of mutations) {
            const rKey = `${row.chain}:${row.res_idx}`;
            let inner = map.get(rKey);
            if (!inner) {
                inner = new Map<string, FrustratometerSingleResidueMutationRow>();
                map.set(rKey, inner);
            }
            inner.set(row.aa_mutant, row);
        }
        return map;
    }, [mutations]);

    const energyRange = useMemo(() => {
        let minE = Number.POSITIVE_INFINITY;
        let maxE = Number.NEGATIVE_INFINITY;
        for (const row of mutations) {
            if (row.mutant_energy != null && Number.isFinite(row.mutant_energy)) {
                if (row.mutant_energy < minE) minE = row.mutant_energy;
                if (row.mutant_energy > maxE) maxE = row.mutant_energy;
            }
        }
        return Number.isFinite(minE) && Number.isFinite(maxE) ? { minE, maxE } : { minE: 0, maxE: 0 };
    }, [mutations]);

    const selectedCell = useMemo(() => {
        if (!selectedResidueKey || !selectedMutantAa) return null;
        return byKey.get(selectedResidueKey)?.get(selectedMutantAa) ?? null;
    }, [byKey, selectedMutantAa, selectedResidueKey]);

    if (residues.length === 0 || mutations.length === 0) {
        return (
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 text-xs text-slate-400">
                No single-residue 20-AA mutation scan rows are available for the current filter.
            </div>
        );
    }

    return (
        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-3" data-frustratometer-landscape>
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h3 className="text-sm font-semibold text-slate-100">Single-residue 20-AA substitution landscape</h3>
                    <p className="text-xs text-slate-400">
                        Native thresholds: &lt;= -1.0 highly frustrated (red), &gt; 0.55 minimally frustrated (cyan). Click any cell to sync residue, substitution, and 3D view.
                    </p>
                </div>
                <div className="flex items-center gap-1 text-xs">
                    <button
                        type="button"
                        aria-pressed={displayMetric === 'frst_index'}
                        onClick={() => setDisplayMetric('frst_index')}
                        className={`rounded-md border px-2.5 py-1 font-medium ${
                            displayMetric === 'frst_index'
                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                : 'border-slate-700 text-slate-400 hover:text-slate-200'
                        }`}
                    >
                        Calculated frustration index
                    </button>
                    <button
                        type="button"
                        aria-pressed={displayMetric === 'mutant_energy'}
                        onClick={() => setDisplayMetric('mutant_energy')}
                        className={`rounded-md border px-2.5 py-1 font-medium ${
                            displayMetric === 'mutant_energy'
                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                : 'border-slate-700 text-slate-400 hover:text-slate-200'
                        }`}
                    >
                        Mutant energy
                    </button>
                </div>
            </div>

            {selectedCell && (
                <div
                    className="flex flex-wrap items-center gap-4 rounded-lg border border-cyan-500/40 bg-cyan-950/30 px-3 py-2 text-xs text-slate-200"
                    data-frustratometer-selected-substitution
                >
                    <span className="font-mono font-semibold text-cyan-200">
                        {formatResidueIdentityLabel(selectedCell)} {selectedCell.aa_native}&rarr;{selectedCell.aa_mutant}
                    </span>
                    <span>
                        Calculated frustration index:{' '}
                        <strong className="font-mono text-white">
                            {selectedCell.frst_index != null ? selectedCell.frst_index.toFixed(3) : 'Unavailable'}
                        </strong>{' '}
                        ({formatFrustrationStateLabel(selectedCell.frst_state)})
                    </span>
                    <span>
                        Native energy:{' '}
                        <strong className="font-mono text-slate-100">
                            {selectedCell.native_energy != null ? selectedCell.native_energy.toFixed(3) : '—'}
                        </strong>
                    </span>
                    <span>
                        Mutant energy:{' '}
                        <strong className="font-mono text-slate-100">
                            {selectedCell.mutant_energy != null ? selectedCell.mutant_energy.toFixed(3) : '—'}
                        </strong>
                    </span>
                    {!selectedCell.is_observed && (
                        <span className="rounded bg-amber-500/20 px-1.5 py-0.5 text-amber-200">
                            {selectedCell.status} (rebuilt / unavailable)
                        </span>
                    )}
                </div>
            )}

            <div className="overflow-x-auto">
                <table className="border-collapse text-[11px]" aria-label="Single-residue 20-AA frustration heatmap">
                    <thead>
                        <tr>
                            <th className="sticky left-0 z-10 bg-slate-950 px-2 py-1 text-left font-medium text-slate-400">Residue</th>
                            {aminoAcids.map(aa => (
                                <th key={aa} className="px-1 py-1 text-center font-mono font-semibold text-slate-300">
                                    {aa}
                                </th>
                            ))}
                        </tr>
                    </thead>
                    <tbody>
                        {residues.map(res => {
                            const rKey = `${res.chain}:${res.res_idx}`;
                            const rowCells = byKey.get(rKey);
                            const isRowSelected = selectedResidueKey === rKey;
                            const label = formatResidueIdentityLabel(res);
                            return (
                                <tr key={rKey} className={isRowSelected ? 'ring-1 ring-cyan-400/70' : undefined}>
                                    <th
                                        scope="row"
                                        className={`sticky left-0 z-10 whitespace-nowrap px-2 py-0.5 text-left font-mono ${
                                            isRowSelected ? 'bg-cyan-950 text-cyan-200' : 'bg-slate-950 text-slate-300'
                                        }`}
                                    >
                                        {label} {res.aa ?? ''}
                                        {!res.is_observed && (
                                            <span className="ml-1 text-[10px] text-amber-300">({res.status})</span>
                                        )}
                                    </th>
                                    {aminoAcids.map(aa => {
                                        const cell = rowCells?.get(aa);
                                        const isNative = cell?.aa_native === aa;
                                        const isSelected = isRowSelected && selectedMutantAa === aa;
                                        const metricVal = displayMetric === 'frst_index'
                                            ? (cell?.frst_index ?? null)
                                            : (cell?.mutant_energy ?? null);
                                        const bgClass = displayMetric === 'frst_index'
                                            ? cellBackground(cell?.frst_state, cell?.frst_index ?? null)
                                            : energyBackground(cell?.mutant_energy ?? null, energyRange.minE, energyRange.maxE);
                                        const title = cell
                                            ? `${label} ${cell.aa_native}->${aa} | Calculated frustration index: ${
                                                cell.frst_index != null ? cell.frst_index.toFixed(3) : 'unavailable'
                                            } | Native energy: ${
                                                cell.native_energy != null ? cell.native_energy.toFixed(3) : '—'
                                            } | Mutant energy: ${
                                                cell.mutant_energy != null ? cell.mutant_energy.toFixed(3) : '—'
                                            }`
                                            : `${label} -> ${aa}: unavailable`;
                                        return (
                                            <td key={aa} className="p-0.5">
                                                <button
                                                    type="button"
                                                    title={title}
                                                    aria-label={`${label} ${cell?.aa_native ?? res.aa ?? ''} to ${aa}`}
                                                    aria-pressed={isSelected}
                                                    onClick={() => onSelectCell(rKey, aa)}
                                                    className={`h-6 w-9 rounded font-mono text-[10px] transition-transform hover:scale-105 ${bgClass} ${
                                                        isSelected ? 'ring-2 ring-white font-bold' : ''
                                                    } ${isNative ? 'outline outline-1 outline-white/60' : ''}`}
                                                >
                                                    {metricVal != null ? metricVal.toFixed(2) : '—'}
                                                </button>
                                            </td>
                                        );
                                    })}
                                </tr>
                            );
                        })}
                    </tbody>
                </table>
            </div>
        </section>
    );
}

export interface FrustratometerContactHeatmapProps {
    data: FrustratometerContactMutationsResponse;
    selectedPair?: { aa1: string; aa2: string } | null;
    onSelectPair?: (cell: FrustratometerContactMutationCell) => void;
}

export function FrustratometerContactHeatmap({
    data,
    selectedPair,
    onSelectPair,
}: FrustratometerContactHeatmapProps) {
    const [metric, setMetric] = useState<'frst_index' | 'mutant_energy'>('frst_index');
    const aminoAcids = data.amino_acids.length > 0 ? data.amino_acids : CANONICAL_AMINO_ACIDS;

    const { grid, minE, maxE } = useMemo(() => {
        const map = new Map<string, FrustratometerContactMutationCell>();
        let lo = Number.POSITIVE_INFINITY;
        let hi = Number.NEGATIVE_INFINITY;
        for (const cell of data.cells) {
            map.set(`${cell.aa1_mutant}:${cell.aa2_mutant}`, cell);
            if (cell.mutant_energy != null && Number.isFinite(cell.mutant_energy)) {
                if (cell.mutant_energy < lo) lo = cell.mutant_energy;
                if (cell.mutant_energy > hi) hi = cell.mutant_energy;
            }
        }
        return {
            grid: map,
            minE: Number.isFinite(lo) ? lo : 0,
            maxE: Number.isFinite(hi) ? hi : 0,
        };
    }, [data.cells]);

    const activeCell = useMemo(() => {
        if (selectedPair) {
            return grid.get(`${selectedPair.aa1}:${selectedPair.aa2}`) ?? null;
        }
        return grid.get(`${data.contact.aa1}:${data.contact.aa2}`) ?? data.cells[0] ?? null;
    }, [data.cells, data.contact.aa1, data.contact.aa2, grid, selectedPair]);

    const label1 = formatResidueIdentityLabel(data.contact.residue1);
    const label2 = formatResidueIdentityLabel(data.contact.residue2);

    return (
        <section className="rounded-xl border border-slate-700 bg-slate-900/70 p-4 space-y-3" data-frustratometer-contact-heatmap>
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h4 className="text-sm font-semibold text-slate-100">
                        Per-contact 20x20 mutational matrix: {label1} ({data.contact.aa1}) &times; {label2} ({data.contact.aa2})
                    </h4>
                    <p className="text-xs text-slate-400">
                        Computed FrstIndex = (DecoyEnergy - MutantEnergy) / SDEnergy using mutational thresholds (&lt;= -1.0 highly, &gt; 0.78 minimally).
                    </p>
                </div>
                <div className="flex items-center gap-1 text-xs">
                    <button
                        type="button"
                        aria-pressed={metric === 'frst_index'}
                        onClick={() => setMetric('frst_index')}
                        className={`rounded-md border px-2.5 py-1 font-medium ${
                            metric === 'frst_index'
                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                : 'border-slate-700 text-slate-400 hover:text-slate-200'
                        }`}
                    >
                        Calculated frustration index
                    </button>
                    <button
                        type="button"
                        aria-pressed={metric === 'mutant_energy'}
                        onClick={() => setMetric('mutant_energy')}
                        className={`rounded-md border px-2.5 py-1 font-medium ${
                            metric === 'mutant_energy'
                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                : 'border-slate-700 text-slate-400 hover:text-slate-200'
                        }`}
                    >
                        Mutant energy
                    </button>
                </div>
            </div>

            {!data.fi_available && (
                <p role="status" className="rounded-lg border border-amber-500/40 bg-amber-950/30 px-3 py-2 text-xs text-amber-200">
                    Calculated frustration index is unavailable for this contact (zero/non-finite SDEnergy or rebuilt endpoint). Mutant and native energies remain inspectable.
                </p>
            )}

            {activeCell && (
                <div
                    className="flex flex-wrap items-center gap-4 rounded-lg border border-cyan-500/40 bg-cyan-950/30 px-3 py-2 text-xs text-slate-200"
                    data-frustratometer-selected-contact-cell
                >
                    <span className="font-mono font-semibold text-cyan-200">
                        {label1} {activeCell.aa1_native}&rarr;{activeCell.aa1_mutant} / {label2} {activeCell.aa2_native}&rarr;{activeCell.aa2_mutant}
                    </span>
                    <span>
                        Calculated frustration index:{' '}
                        <strong className="font-mono text-white">
                            {activeCell.frst_index != null ? activeCell.frst_index.toFixed(3) : 'Unavailable'}
                        </strong>{' '}
                        ({formatFrustrationStateLabel(activeCell.frst_state)})
                    </span>
                    <span>
                        Native energy:{' '}
                        <strong className="font-mono text-slate-100">
                            {activeCell.native_energy != null ? activeCell.native_energy.toFixed(3) : '—'}
                        </strong>
                    </span>
                    <span>
                        Mutant energy:{' '}
                        <strong className="font-mono text-slate-100">
                            {activeCell.mutant_energy != null ? activeCell.mutant_energy.toFixed(3) : '—'}
                        </strong>
                    </span>
                </div>
            )}

            <div className="overflow-x-auto">
                <table className="border-collapse text-[10px]" aria-label="Per-contact 20x20 mutational heatmap">
                    <thead>
                        <tr>
                            <th className="sticky left-0 z-10 bg-slate-950 px-1.5 py-1 text-left font-mono text-slate-400">
                                {label1} \ {label2}
                            </th>
                            {aminoAcids.map(aa2 => (
                                <th key={aa2} className="px-1 py-1 text-center font-mono font-semibold text-slate-300">
                                    {aa2}
                                </th>
                            ))}
                        </tr>
                    </thead>
                    <tbody>
                        {aminoAcids.map(aa1 => (
                            <tr key={aa1}>
                                <th scope="row" className="sticky left-0 z-10 bg-slate-950 px-1.5 py-0.5 font-mono font-semibold text-slate-300">
                                    {aa1}
                                </th>
                                {aminoAcids.map(aa2 => {
                                    const cell = grid.get(`${aa1}:${aa2}`);
                                    const isNativePair = aa1 === data.contact.aa1 && aa2 === data.contact.aa2;
                                    const isSelected = selectedPair?.aa1 === aa1 && selectedPair?.aa2 === aa2;
                                    const val = metric === 'frst_index'
                                        ? (cell?.frst_index ?? null)
                                        : (cell?.mutant_energy ?? null);
                                    const bg = metric === 'frst_index'
                                        ? cellBackground(cell?.frst_state, cell?.frst_index ?? null)
                                        : energyBackground(cell?.mutant_energy ?? null, minE, maxE);
                                    const title = cell
                                        ? `${label1} ${cell.aa1_native}->${aa1} / ${label2} ${cell.aa2_native}->${aa2} | Calculated frustration index: ${
                                            cell.frst_index != null ? cell.frst_index.toFixed(3) : 'unavailable'
                                        } | Native energy: ${
                                            cell.native_energy != null ? cell.native_energy.toFixed(3) : '—'
                                        } | Mutant energy: ${
                                            cell.mutant_energy != null ? cell.mutant_energy.toFixed(3) : '—'
                                        }`
                                        : `${aa1}/${aa2}: unavailable`;
                                    return (
                                        <td key={aa2} className="p-0.5">
                                            <button
                                                type="button"
                                                title={title}
                                                aria-label={`Contact mutation ${aa1} by ${aa2}`}
                                                aria-pressed={isSelected}
                                                onClick={() => cell && onSelectPair?.(cell)}
                                                className={`h-6 w-9 rounded font-mono text-[10px] ${bg} ${
                                                    isSelected ? 'ring-2 ring-white font-bold' : ''
                                                } ${isNativePair ? 'outline outline-1 outline-white/70' : ''}`}
                                            >
                                                {val != null ? val.toFixed(2) : '—'}
                                            </button>
                                        </td>
                                    );
                                })}
                            </tr>
                        ))}
                    </tbody>
                </table>
            </div>
        </section>
    );
}

export default FrustratometerLandscapeOverview;
