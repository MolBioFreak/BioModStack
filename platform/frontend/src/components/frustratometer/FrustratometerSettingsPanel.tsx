import { useEffect, useMemo, useState } from 'react';
import {
    DEFAULT_ELECTROSTATICS_K,
    FRUSTRATOMETER_DECOY_DISTRIBUTIONS,
    FRUSTRATOMETER_MODES,
    MIN_FRUSTRATOMETER_CUTOFF,
    MIN_FRUSTRATOMETER_DECOYS,
    parseElectrostaticsValue,
    type FrustratometerDecoyDistribution,
    type FrustratometerMode,
    type FrustratometerSettings,
} from '../../lib/frustratometerApi';

export interface FrustratometerSettingsPanelProps {
    value: FrustratometerSettings;
    onChange: (next: FrustratometerSettings) => void;
    availableChains?: readonly string[];
    disabled?: boolean;
    compact?: boolean;
    lockSingleresidueScan?: boolean;
    title?: string;
}

const MODE_META: Record<FrustratometerMode, { label: string; hint: string }> = {
    singleresidue: {
        label: 'Single-residue',
        hint: 'Per-residue FrstIndex (<= -1.0 highly, > 0.55 minimally)',
    },
    mutational: {
        label: 'Mutational',
        hint: 'Pairwise contact + 5Å density (<= -1.0 highly, > 0.78 minimally)',
    },
    configurational: {
        label: 'Configurational',
        hint: 'Decoy contact + 5Å density (<= -1.0 highly, > 0.78 minimally)',
    },
    smooth: {
        label: 'Smooth',
        hint: 'Inverted scale (> 0.8 highly, <= -1.2 minimally; no 5Å density)',
    },
};

const DECOY_DIST_LABELS: Record<FrustratometerDecoyDistribution, string> = {
    sequence: 'sequence (default)',
    sequence_exclude_native: 'sequence_exclude_native',
    pseudocount: 'pseudocount',
    pseudocount_exclude_native: 'pseudocount_exclude_native',
};

function formatElectrostaticsInput(value: boolean | number | [number, number, number]): string {
    if (value === false) return '';
    if (Array.isArray(value)) return value.join(', ');
    if (typeof value === 'number') return String(value);
    return String(DEFAULT_ELECTROSTATICS_K);
}

export function FrustratometerSettingsPanel({
    value,
    onChange,
    availableChains,
    disabled = false,
    compact = false,
    lockSingleresidueScan = false,
    title = 'PyTorch Frustratometer settings',
}: FrustratometerSettingsPanelProps) {
    const [showParameters, setShowParameters] = useState(!compact);
    const [showAdvanced, setShowAdvanced] = useState(false);
    const [electroDraft, setElectroDraft] = useState<string>(() =>
        value.electrostatics === false ? String(DEFAULT_ELECTROSTATICS_K) : formatElectrostaticsInput(value.electrostatics),
    );
    const [chainsDraft, setChainsDraft] = useState<string>(() => (value.chains ? value.chains.join(', ') : ''));

    useEffect(() => {
        if (value.electrostatics !== false) {
            setElectroDraft(formatElectrostaticsInput(value.electrostatics));
        }
    }, [value.electrostatics]);

    useEffect(() => {
        setChainsDraft(value.chains ? value.chains.join(', ') : '');
    }, [value.chains]);

    const hasSingleResidue = value.modes.includes('singleresidue');
    const hasMutational = value.modes.includes('mutational');
    const hasConfigurational = value.modes.includes('configurational');
    const electroEnabled = value.electrostatics !== false;

    const electroError = useMemo(() => {
        if (!electroEnabled) return null;
        const parsed = parseElectrostaticsValue(electroDraft);
        return parsed === null || parsed === false
            ? 'Enter one non-negative constant k (e.g. 4.15) or three comma-separated constants k_pp, k_mm, k_pm.'
            : null;
    }, [electroDraft, electroEnabled]);

    const toggleMode = (mode: FrustratometerMode) => {
        const exists = value.modes.includes(mode);
        if (exists && value.modes.length === 1) return;
        if (exists && lockSingleresidueScan && mode === 'singleresidue') return;
        const nextModes = exists
            ? value.modes.filter((m) => m !== mode)
            : FRUSTRATOMETER_MODES.filter((m) => m === mode || value.modes.includes(m));
        onChange({
            ...value,
            modes: nextModes,
            singleresidue_scan: lockSingleresidueScan
                ? true
                : nextModes.includes('singleresidue')
                    ? value.singleresidue_scan
                    : false,
            mutational_contact_scan: nextModes.includes('mutational') ? value.mutational_contact_scan : false,
        });
    };

    const toggleChainPill = (chain: string) => {
        const current = value.chains ?? [];
        const next = current.includes(chain)
            ? current.filter((c) => c !== chain)
            : [...current, chain];
        onChange({
            ...value,
            chains: next.length > 0 ? next : null,
        });
    };

    return (
        <div className="rounded-xl border border-slate-700/70 bg-slate-900/60 p-4 space-y-4" data-frustratometer-settings-panel>
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h3 className="text-sm font-semibold text-slate-100">{title}</h3>
                    <p className="text-xs text-slate-400">
                        Native AWSEM defaults: singleresidue + mutational, electrostatics k = 4.15, cutoff 9.5 Å, min seq sep 3.
                    </p>
                </div>
                {compact && (
                    <button
                        type="button"
                        onClick={() => setShowParameters((prev) => !prev)}
                        className="rounded-md border border-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:border-cyan-500/60 hover:text-cyan-200"
                    >
                        {showParameters ? 'Hide parameters' : 'Show parameters'}
                    </button>
                )}
            </div>

            <div>
                <div className="mb-2 text-xs font-medium text-slate-300">Frustration modes</div>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4">
                    {FRUSTRATOMETER_MODES.map((mode) => {
                        const active = value.modes.includes(mode);
                        const meta = MODE_META[mode];
                        const lockedOn = (active && value.modes.length === 1) || (lockSingleresidueScan && mode === 'singleresidue');
                        return (
                            <label
                                key={mode}
                                className={`flex cursor-pointer items-start gap-2 rounded-lg border px-3 py-2 text-xs transition-colors ${
                                    active
                                        ? 'border-cyan-500/60 bg-cyan-500/10 text-cyan-100'
                                        : 'border-slate-800 bg-slate-950/60 text-slate-400 hover:border-slate-700'
                                }`}
                            >
                                <input
                                    type="checkbox"
                                    checked={active}
                                    disabled={disabled || lockedOn}
                                    onChange={() => toggleMode(mode)}
                                    className="mt-0.5 accent-cyan-400"
                                />
                                <span>
                                    <span className="block font-semibold">{meta.label}</span>
                                    <span className="block text-[11px] text-slate-400">{meta.hint}</span>
                                </span>
                            </label>
                        );
                    })}
                </div>
            </div>

            <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                <label className={`flex items-start gap-2 rounded-lg border px-3 py-2 text-xs ${
                    value.singleresidue_scan
                        ? 'border-emerald-500/50 bg-emerald-500/10 text-emerald-100'
                        : 'border-slate-800 bg-slate-950/60 text-slate-400'
                }`}>
                    <input
                        type="checkbox"
                        aria-label="Single-residue 20-AA mutation scan"
                        checked={value.singleresidue_scan}
                        disabled={disabled || !hasSingleResidue || lockSingleresidueScan}
                        onChange={(e) => onChange({ ...value, singleresidue_scan: e.target.checked })}
                        className="mt-0.5 accent-emerald-400"
                    />
                    <span>
                        <span className="block font-semibold">Single-residue 20-AA scan (DMFS)</span>
                        <span className="block text-[11px] text-slate-400">
                            {lockSingleresidueScan
                                ? 'Required for Conformational Mapping state comparison.'
                                : hasSingleResidue
                                    ? 'Default ON. Computes all 20 amino-acid substitutions per residue.'
                                    : 'Enable Single-residue mode to run 20-AA substitution scans.'}
                        </span>
                    </span>
                </label>

                <label className={`flex items-start gap-2 rounded-lg border px-3 py-2 text-xs ${
                    value.mutational_contact_scan
                        ? 'border-amber-500/60 bg-amber-500/10 text-amber-100'
                        : 'border-slate-800 bg-slate-950/60 text-slate-400'
                }`}>
                    <input
                        type="checkbox"
                        aria-label="Per-contact 20x20 mutational scan"
                        checked={value.mutational_contact_scan}
                        disabled={disabled || !hasMutational}
                        onChange={(e) => onChange({ ...value, mutational_contact_scan: e.target.checked })}
                        className="mt-0.5 accent-amber-400"
                    />
                    <span>
                        <span className="block font-semibold">Per-contact 20x20 mutational scan (opt-in)</span>
                        <span className="block text-[11px] text-slate-400">
                            {hasMutational
                                ? 'Default OFF. Writes _mutational_mutations (400 pairs per contact); mutational mode only.'
                                : 'Enable Mutational mode to opt into per-contact 20x20 scans.'}
                        </span>
                    </span>
                </label>
            </div>

            <div>
                <div className="mb-1.5 flex items-center justify-between text-xs">
                    <div>
                        <span className="font-medium text-slate-300">Calculation chains</span>
                        <span className="ml-2 text-[11px] text-slate-500">Passed via --chain A,B; changes calculation context, not just display.</span>
                    </div>
                    {value.chains && value.chains.length > 0 && (
                        <button
                            type="button"
                            disabled={disabled}
                            onClick={() => {
                                setChainsDraft('');
                                onChange({ ...value, chains: null });
                            }}
                            className="text-[11px] text-cyan-300 hover:text-cyan-200"
                        >
                            Reset to all chains
                        </button>
                    )}
                </div>
                {availableChains && availableChains.length > 0 ? (
                    <div className="flex flex-wrap gap-1.5">
                        <button
                            type="button"
                            disabled={disabled}
                            onClick={() => onChange({ ...value, chains: null })}
                            className={`rounded-md border px-2.5 py-1 text-xs font-medium ${
                                !value.chains || value.chains.length === 0
                                    ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                    : 'border-slate-700 bg-slate-950/60 text-slate-400 hover:border-slate-600'
                            }`}
                        >
                            All ({availableChains.join(', ')})
                        </button>
                        {availableChains.map((ch) => {
                            const selected = Boolean(value.chains?.includes(ch));
                            return (
                                <button
                                    key={ch}
                                    type="button"
                                    disabled={disabled}
                                    onClick={() => toggleChainPill(ch)}
                                    className={`rounded-md border px-2.5 py-1 font-mono text-xs ${
                                        selected
                                            ? 'border-cyan-500/60 bg-cyan-500/20 text-cyan-100'
                                            : 'border-slate-700 bg-slate-950/60 text-slate-300 hover:border-slate-600'
                                    }`}
                                >
                                    Chain {ch}
                                </button>
                            );
                        })}
                    </div>
                ) : (
                    <input
                        type="text"
                        aria-label="Calculation chains"
                        disabled={disabled}
                        value={chainsDraft}
                        placeholder="All chains (or comma-separated e.g. A, B)"
                        onChange={(e) => {
                            const raw = e.target.value;
                            setChainsDraft(raw);
                            const parsed = Array.from(new Set(raw.split(',').map((s) => s.trim()).filter(Boolean)));
                            onChange({ ...value, chains: parsed.length > 0 ? parsed : null });
                        }}
                        className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100 placeholder:text-slate-500"
                    />
                )}
            </div>

            {showParameters && (
                <div className="space-y-3 border-t border-slate-800 pt-3">
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
                        <div className="space-y-1.5">
                            <label className="flex items-center gap-2 text-xs font-medium text-slate-300">
                                <input
                                    type="checkbox"
                                    aria-label="Enable electrostatics"
                                    checked={electroEnabled}
                                    disabled={disabled}
                                    onChange={(e) => {
                                        if (!e.target.checked) {
                                            onChange({ ...value, electrostatics: false });
                                        } else {
                                            const parsed = parseElectrostaticsValue(electroDraft);
                                            onChange({
                                                ...value,
                                                electrostatics: parsed !== null && parsed !== false ? parsed : DEFAULT_ELECTROSTATICS_K,
                                            });
                                        }
                                    }}
                                    className="accent-cyan-400"
                                />
                                Electrostatics (k)
                            </label>
                            <input
                                type="text"
                                aria-label="Electrostatics constant k"
                                disabled={disabled || !electroEnabled}
                                value={electroEnabled ? electroDraft : 'Off'}
                                placeholder="4.15 or k_pp, k_mm, k_pm"
                                onChange={(e) => {
                                    const raw = e.target.value;
                                    setElectroDraft(raw);
                                    const parsed = parseElectrostaticsValue(raw);
                                    if (parsed !== null && parsed !== false) {
                                        onChange({ ...value, electrostatics: parsed });
                                    }
                                }}
                                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 disabled:opacity-50"
                            />
                            {electroError && <p role="alert" className="text-[11px] text-rose-400">{electroError}</p>}
                        </div>

                        <label className="block space-y-1.5 text-xs text-slate-300">
                            <span className="font-medium">Min sequence separation</span>
                            <input
                                type="number"
                                aria-label="Minimum sequence separation"
                                step={1}
                                min={1}
                                disabled={disabled}
                                value={value.min_seq_sep}
                                onChange={(e) => {
                                    const parsed = Math.trunc(Number(e.target.value));
                                    if (Number.isInteger(parsed) && parsed >= 1) {
                                        onChange({ ...value, min_seq_sep: parsed });
                                    }
                                }}
                                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
                            />
                            <span className="block text-[11px] text-slate-500">Default 3 (preprint recommendation; 12 no longer recommended).</span>
                        </label>

                        <div className="space-y-1.5">
                            <label className="block text-xs font-medium text-slate-300">
                                Configurational decoys
                                <input
                                    type="number"
                                    aria-label="Configurational decoys"
                                    step={1000}
                                    min={MIN_FRUSTRATOMETER_DECOYS}
                                    disabled={disabled || !hasConfigurational}
                                    value={value.decoys}
                                    onChange={(e) => {
                                        const parsed = Math.trunc(Number(e.target.value));
                                        if (Number.isInteger(parsed) && parsed >= MIN_FRUSTRATOMETER_DECOYS) {
                                            onChange({ ...value, decoys: parsed });
                                        }
                                    }}
                                    className="mt-1.5 w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100 disabled:opacity-50"
                                />
                            </label>
                            <label className="block text-[11px] text-slate-400">
                                Decoy distribution
                                <select
                                    aria-label="Decoy distribution"
                                    disabled={disabled}
                                    value={value.decoy_distribution}
                                    onChange={(e) => onChange({
                                        ...value,
                                        decoy_distribution: e.target.value as FrustratometerDecoyDistribution,
                                    })}
                                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100 disabled:opacity-50"
                                >
                                    {FRUSTRATOMETER_DECOY_DISTRIBUTIONS.map((dist) => (
                                        <option key={dist} value={dist}>{DECOY_DIST_LABELS[dist]}</option>
                                    ))}
                                </select>
                            </label>
                        </div>
                    </div>

                    <details
                        open={showAdvanced}
                        onToggle={(e) => setShowAdvanced((e.currentTarget as HTMLDetailsElement).open)}
                        className="rounded-lg border border-slate-800 bg-slate-950/50 px-3 py-2"
                    >
                        <summary className="cursor-pointer text-xs font-medium text-slate-300">
                            Advanced (contact cutoff: {value.cutoff} Å)
                        </summary>
                        <div className="mt-2 max-w-xs space-y-1.5">
                            <label className="block space-y-1 text-xs text-slate-300">
                                <span className="font-medium">Contact cutoff (Å)</span>
                                <input
                                    type="number"
                                    aria-label="Contact cutoff (Å)"
                                    step="0.5"
                                    min={MIN_FRUSTRATOMETER_CUTOFF}
                                    disabled={disabled}
                                    value={value.cutoff}
                                    onChange={(e) => {
                                        const parsed = Number(e.target.value);
                                        if (Number.isFinite(parsed) && parsed >= MIN_FRUSTRATOMETER_CUTOFF) {
                                            onChange({ ...value, cutoff: parsed });
                                        }
                                    }}
                                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 font-mono text-xs text-slate-100"
                                />
                                <span className="block text-[11px] text-slate-500">
                                    Default 9.5 Å (minimum 7.5 Å). Package authors discourage changing this unless specifically required.
                                </span>
                            </label>
                        </div>
                    </details>
                </div>
            )}
        </div>
    );
}

export default FrustratometerSettingsPanel;
