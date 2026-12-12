import { BMS_CONTROL, BMS_PANEL_SURFACE_SOFT } from '../../components/ui/bmsStyle';
import { themedInsetStyle, themedMutedInsetStyle } from '../../components/ProteinDesignWorkflow';
import type { PopulationSensitivityComparison } from '../../lib/api/populations';

interface PopulationsSensitivityPanelProps {
    savedRunId: string | null;
    comparisons: PopulationSensitivityComparison[];
    onRunAlternatePreview?: () => void;
    previewingAlternate: boolean;
    hasDraftAlternate: boolean;
    previewError?: string | null;
}

export function PopulationsSensitivityPanel({
    savedRunId,
    comparisons,
    onRunAlternatePreview,
    previewingAlternate,
    hasDraftAlternate,
    previewError,
}: PopulationsSensitivityPanelProps) {
    return (
        <section
            aria-label="Definition Sensitivity Comparison"
            data-testid="populations-sensitivity-panel"
            className="mb-3 space-y-3"
        >
            <div className={`p-3 ${BMS_PANEL_SURFACE_SOFT}`}>
                <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                        <h2 className="text-sm font-bold text-[var(--text-primary)]">
                            Original vs Alternate Definition Sensitivity
                        </h2>
                        <span
                            className="rounded-full border px-2 py-0.5 text-[10px] font-semibold"
                            style={{
                                borderColor: 'color-mix(in srgb, var(--accent-secondary) 50%, var(--border-primary))',
                                backgroundColor: 'color-mix(in srgb, var(--accent-secondary) 14%, transparent)',
                                color: 'var(--accent-secondary)',
                            }}
                        >
                            Exploratory
                        </span>
                    </div>
                    {onRunAlternatePreview && (
                        <button
                            type="button"
                            data-testid="btn-run-sensitivity-preview"
                            onClick={onRunAlternatePreview}
                            disabled={previewingAlternate || !hasDraftAlternate}
                            className={`px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] disabled:opacity-50 ${BMS_CONTROL}`}
                        >
                            {previewingAlternate ? 'Comparing…' : 'Compare current draft vs saved'}
                        </button>
                    )}
                </div>
                <p className="mb-2 text-[11px] text-[var(--text-secondary)]">
                    Saved run <code className="font-mono text-[var(--text-primary)]">{savedRunId ?? 'none'}</code> stays intact.
                    True label reclassification is strictly separated from denominator/eligibility loss.
                    Conditions are never silently pooled and no best state is automatically recommended.
                </p>
                {previewError && (
                    <div
                        role="alert"
                        className="mb-2 rounded-lg border px-2.5 py-1.5 text-xs"
                        style={{
                            borderColor: 'color-mix(in srgb, var(--error) 48%, var(--border-primary))',
                            backgroundColor: 'color-mix(in srgb, var(--error) 12%, transparent)',
                            color: 'var(--error)',
                        }}
                    >
                        {previewError}
                    </div>
                )}

                {comparisons.length === 0 ? (
                    <div className="rounded-lg border px-3 py-4 text-xs text-[var(--text-muted)]" style={themedMutedInsetStyle}>
                        Edit a cutoff, reference, or rule label in the Definition Editor, then click
                        {' '}<strong>Compare current draft vs saved</strong> to inspect reclassification vs denominator loss.
                    </div>
                ) : (
                    <div className="space-y-3">
                        {comparisons.map((cmp, idx) => {
                            const baseLabel = cmp.base_definition_label || 'Saved definition';
                            const altLabel = cmp.alternate_definition_label || `Alternate ${idx + 1}`;
                            const common = cmp.common_evaluable_subset;
                            const fullBase = cmp.full_denominators?.base;
                            const fullAlt = cmp.full_denominators?.alternate;
                            const transitions: Array<{ from: string; to: string; count: number }> = [];
                            for (const [fromState, destMap] of Object.entries(cmp.transition_matrix ?? {})) {
                                for (const [toState, count] of Object.entries(destMap ?? {})) {
                                    if (fromState !== toState && count > 0) {
                                        transitions.push({ from: fromState, to: toState, count });
                                    }
                                }
                            }
                            const lostReasons = Object.entries(cmp.lost_by_reason ?? {})
                                .map(([reason, n]) => `${reason}: ${n}`)
                                .join(', ');
                            const replicaEntries = Object.entries(cmp.by_replica ?? {});
                            const sourceEntries = Object.entries(cmp.by_source ?? {});

                            return (
                                <div
                                    key={`${cmp.base_definition_digest ?? 'base'}:${cmp.alternate_definition_digest ?? idx}`}
                                    data-testid={`sensitivity-card-${idx}`}
                                    className="grid grid-cols-1 gap-3 lg:grid-cols-2"
                                >
                                    {/* Left: Side-by-side Saved vs Alternate Denominators & Common Subset */}
                                    <div className="rounded-lg border p-3" style={themedInsetStyle}>
                                        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                                            <h3 className="text-xs font-bold text-[var(--text-primary)]">
                                                {baseLabel} vs {altLabel}
                                            </h3>
                                            <div className="flex flex-wrap gap-1.5">
                                                {cmp.reused_measured_column && (
                                                    <span
                                                        className="rounded-full border px-2 py-0.5 text-[10px] font-semibold"
                                                        style={{
                                                            borderColor: 'color-mix(in srgb, var(--success) 45%, var(--border-primary))',
                                                            backgroundColor: 'color-mix(in srgb, var(--success) 12%, transparent)',
                                                            color: 'var(--success)',
                                                        }}
                                                    >
                                                        Measured column reused
                                                    </span>
                                                )}
                                                {cmp.is_rename_only && (
                                                    <span
                                                        data-testid={`sensitivity-rename-only-${idx}`}
                                                        className="rounded-full border px-2 py-0.5 text-[10px] font-semibold"
                                                        style={themedMutedInsetStyle}
                                                    >
                                                        Rename invariant (0 moved)
                                                    </span>
                                                )}
                                            </div>
                                        </div>

                                        <div className="overflow-x-auto">
                                            <table className="w-full border-collapse text-left text-[11px] tabular-nums">
                                                <thead>
                                                    <tr className="border-b border-[var(--border-primary)] text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                                                        <th className="py-1 pr-2 font-semibold">Definition</th>
                                                        <th className="py-1 pr-2 text-right font-semibold">Eligible Denom.</th>
                                                        <th className="py-1 pr-2 text-right font-semibold">Excluded</th>
                                                        <th className="py-1 text-right font-semibold">Common Subset</th>
                                                    </tr>
                                                </thead>
                                                <tbody>
                                                    <tr className="border-b border-[var(--border-primary)]/60">
                                                        <td className="py-1.5 pr-2 font-semibold text-[var(--text-primary)]">{baseLabel}</td>
                                                        <td className="py-1.5 pr-2 text-right text-[var(--text-primary)]">
                                                            {fullBase?.eligible_count ?? cmp.base_eligible_count}
                                                        </td>
                                                        <td className="py-1.5 pr-2 text-right text-[var(--text-muted)]">
                                                            {fullBase?.excluded_count ?? '—'}
                                                        </td>
                                                        <td className="py-1.5 text-right text-[var(--text-secondary)]">
                                                            {common?.count ?? '—'}
                                                        </td>
                                                    </tr>
                                                    <tr className="border-b border-[var(--border-primary)]/60">
                                                        <td className="py-1.5 pr-2 text-[var(--text-primary)]">{altLabel}</td>
                                                        <td className="py-1.5 pr-2 text-right text-[var(--text-primary)]">
                                                            {fullAlt?.eligible_count ?? cmp.alternate_eligible_count}
                                                        </td>
                                                        <td className="py-1.5 pr-2 text-right text-[var(--text-muted)]">
                                                            {fullAlt?.excluded_count ?? '—'}
                                                        </td>
                                                        <td className="py-1.5 text-right text-[var(--text-secondary)]">
                                                            {common?.count ?? '—'}
                                                        </td>
                                                    </tr>
                                                </tbody>
                                            </table>
                                        </div>

                                        {common && (
                                            <div className="mt-2 grid grid-cols-2 gap-2 text-[10.5px]">
                                                <div className="rounded border px-2 py-1" style={themedMutedInsetStyle}>
                                                    <div className="font-semibold text-[var(--text-primary)]">Common subset (Saved)</div>
                                                    <div className="text-[var(--text-secondary)]">
                                                        {Object.entries(common.base_counts_by_state)
                                                            .map(([k, v]) => `${k}: ${v}`)
                                                            .join(' · ') || 'None'}
                                                    </div>
                                                </div>
                                                <div className="rounded border px-2 py-1" style={themedMutedInsetStyle}>
                                                    <div className="font-semibold text-[var(--text-primary)]">Common subset (Alternate)</div>
                                                    <div className="text-[var(--text-secondary)]">
                                                        {Object.entries(common.alternate_counts_by_state)
                                                            .map(([k, v]) => `${k}: ${v}`)
                                                            .join(' · ') || 'None'}
                                                    </div>
                                                </div>
                                            </div>
                                        )}

                                        <div className="mt-2 flex flex-wrap gap-2 text-[10px] text-[var(--text-muted)]">
                                            <span>Pooled across conditions: {cmp.pooled_across_conditions ? 'Yes' : 'No (kept separate)'}</span>
                                            <span>·</span>
                                            <span>Automatic best-state recommendation: None</span>
                                        </div>
                                    </div>

                                    {/* Right: Reclassification vs Eligibility Loss (strictly separated) */}
                                    <div className="rounded-lg border p-3" style={themedInsetStyle}>
                                        <div className="mb-2 flex items-center justify-between gap-2">
                                            <h3 className="text-xs font-bold text-[var(--text-primary)]">
                                                Reclassification vs Eligibility Loss
                                            </h3>
                                            <span className="text-[10.5px] text-[var(--text-muted)]">Strictly separated</span>
                                        </div>
                                        <div className="space-y-2">
                                            <div
                                                data-testid={`sensitivity-reclassified-${idx}`}
                                                className="rounded-lg border px-2.5 py-2"
                                                style={themedMutedInsetStyle}
                                            >
                                                <div className="flex items-center justify-between gap-2">
                                                    <span className="text-xs font-semibold text-[var(--text-primary)]">
                                                        True label reclassification (common evaluable subset)
                                                    </span>
                                                    <span
                                                        className="rounded-full border px-2 py-0.5 text-[10.5px] font-semibold tabular-nums"
                                                        style={{
                                                            borderColor: 'color-mix(in srgb, var(--accent-primary) 45%, var(--border-primary))',
                                                            backgroundColor: 'color-mix(in srgb, var(--accent-primary) 13%, transparent)',
                                                            color: 'var(--accent-primary)',
                                                        }}
                                                    >
                                                        {cmp.reclassified_count} reclassified
                                                    </span>
                                                </div>
                                                <div className="mt-1 text-[10.5px] text-[var(--text-secondary)]">
                                                    {transitions.length > 0
                                                        ? transitions.map((t) => `${t.from} → ${t.to}: ${t.count}`).join(' · ')
                                                        : cmp.is_rename_only
                                                            ? 'Label rename only — 0 observations moved across states.'
                                                            : '0 observations changed state within the common evaluable subset.'}
                                                </div>
                                                {replicaEntries.length > 0 && (
                                                    <div className="mt-1 text-[10px] text-[var(--text-muted)]">
                                                        Per-replica shift:{' '}
                                                        {replicaEntries.map(([rep, b]) => `${rep}: ${b.reclassified_count} reclass / Δelig ${b.eligibility_delta}`).join(' · ')}
                                                    </div>
                                                )}
                                            </div>

                                            <div
                                                data-testid={`sensitivity-eligibility-${idx}`}
                                                className="rounded-lg border px-2.5 py-2"
                                                style={{
                                                    borderColor: cmp.lost_eligibility_count > 0 || cmp.gained_eligibility_count > 0
                                                        ? 'color-mix(in srgb, var(--warning) 48%, var(--border-primary))'
                                                        : 'var(--border-primary)',
                                                    backgroundColor: cmp.lost_eligibility_count > 0 || cmp.gained_eligibility_count > 0
                                                        ? 'color-mix(in srgb, var(--warning) 10%, transparent)'
                                                        : 'color-mix(in srgb, var(--bg-tertiary) 42%, transparent)',
                                                }}
                                            >
                                                <div className="flex items-center justify-between gap-2">
                                                    <span className="text-xs font-semibold text-[var(--text-primary)]">
                                                        Denominator / eligibility change
                                                    </span>
                                                    <span
                                                        className="rounded-full border px-2 py-0.5 text-[10.5px] font-semibold tabular-nums"
                                                        style={{
                                                            borderColor: 'color-mix(in srgb, var(--warning) 48%, var(--border-primary))',
                                                            backgroundColor: 'color-mix(in srgb, var(--warning) 14%, transparent)',
                                                            color: 'var(--warning)',
                                                        }}
                                                    >
                                                        {cmp.eligibility_delta > 0 ? `+${cmp.eligibility_delta}` : cmp.eligibility_delta} obs (lost {cmp.lost_eligibility_count}, gained {cmp.gained_eligibility_count})
                                                    </span>
                                                </div>
                                                <div className="mt-1 text-[10.5px] text-[var(--text-secondary)]">
                                                    {lostReasons
                                                        ? `Lost eligibility reasons: ${lostReasons}. Separated from label moves.`
                                                        : cmp.eligibility_delta === 0
                                                            ? 'Same eligible denominator across both definitions.'
                                                            : 'Eligibility changed due to reference or site mapping coverage.'}
                                                </div>
                                                {sourceEntries.length > 0 && (
                                                    <div className="mt-1 text-[10px] text-[var(--text-muted)]">
                                                        By source:{' '}
                                                        {sourceEntries.map(([src, b]) => `${src}: Δelig ${b.eligibility_delta}, reclass ${b.reclassified_count}`).join(' · ')}
                                                    </div>
                                                )}
                                            </div>
                                        </div>
                                    </div>
                                </div>
                            );
                        })}
                    </div>
                )}
            </div>
        </section>
    );
}
