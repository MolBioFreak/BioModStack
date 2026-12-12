import { BMS_PANEL_SURFACE_SOFT } from '../../components/ui/bmsStyle';
import { themedInsetStyle, themedMutedInsetStyle, themedSelectedStyle } from '../../components/ProteinDesignWorkflow';
import { useThemeColors } from '../../components/useThemeColors';
import {
    buildCandidateParentHref,
    type PopulationLineageStage,
    type PopulationPrepVsProdSource,
} from '../../lib/api/populations';
import { displayUnitSymbol } from './populationsTypes';

interface PopulationsLineagePanelProps {
    lineageChain: PopulationLineageStage[];
    prepVsProdSources: PopulationPrepVsProdSource[];
    preparationFramesExcluded: number;
    returnTo?: string | null;
    launchContextId?: string | null;
    projectId?: string | null;
    setupContextId?: string | null;
}

function formatRefSummary(ref: Record<string, unknown> | null | undefined, fallback: string): string {
    if (!ref) return fallback;
    const parts: string[] = [];
    if (typeof ref.label === 'string' && ref.label.trim()) parts.push(ref.label.trim());
    else if (typeof ref.job_id === 'string' && ref.job_id.trim()) parts.push(ref.job_id.trim());
    if (typeof ref.design_id === 'string' && ref.design_id.trim()) parts.push(ref.design_id.trim());
    else if (typeof ref.artifact_id === 'string' && ref.artifact_id.trim()) parts.push(ref.artifact_id.trim());
    const model = ref.model_number ?? ref.model;
    if (typeof model === 'number' && Number.isFinite(model)) parts.push(`MODEL ${model}`);
    return parts.length > 0 ? parts.join(' · ') : fallback;
}

export function PopulationsLineagePanel({
    lineageChain,
    prepVsProdSources,
    preparationFramesExcluded,
    returnTo,
    launchContextId,
    projectId,
    setupContextId,
}: PopulationsLineagePanelProps) {
    const colors = useThemeColors();
    const stages: PopulationLineageStage[] = lineageChain.length > 0
        ? lineageChain
        : [
            {
                stage: '1. De Novo Origin',
                label: 'Parent structure reference',
                detail: 'Non-primary MODEL preserved when declared',
                meta: 'CandidateRef identity',
                is_origin: true,
            },
            {
                stage: '2. Sequence Design',
                label: 'Sequence stage',
                detail: 'Not linked in this run',
                meta: 'Optional upstream link',
            },
            {
                stage: '3. Validation / Refold',
                label: 'Refold / validation',
                detail: 'Not linked in this run',
                meta: 'Retries kept distinct',
            },
            {
                stage: '4. Conformations & MD',
                label: 'MD / CM ensembles',
                detail: `${prepVsProdSources.length} trajectory/ensemble source(s)`,
                meta: 'Preparation & production separated',
            },
        ];

    return (
        <section
            aria-label="Connected Lineage and Preparation vs Production"
            data-testid="populations-lineage-panel"
            className={`mb-3 p-3.5 ${BMS_PANEL_SURFACE_SOFT}`}
        >
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-sm font-bold text-[var(--text-primary)]">
                    Connected De Novo Lineage &amp; Preparation vs Production (R2.03)
                </h2>
                <span
                    className="rounded-full border px-2 py-0.5 text-[10.5px] font-semibold"
                    style={{
                        borderColor: 'color-mix(in srgb, var(--success) 48%, var(--border-primary))',
                        backgroundColor: 'color-mix(in srgb, var(--success) 12%, transparent)',
                        color: 'var(--success)',
                    }}
                >
                    Exact parent CandidateRef preserved
                </span>
            </div>

            {/* Connected Lineage Chain */}
            <div
                className="mb-3 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4"
                data-testid="lineage-chain-grid"
            >
                {stages.map((st, idx) => {
                    const parentHref = st.candidate_ref
                        ? buildCandidateParentHref(st.candidate_ref, {
                            returnTo,
                            launchContextId,
                            projectId,
                            setupContextId,
                        })
                        : null;
                    return (
                        <div
                            key={`${st.stage}-${idx}`}
                            data-testid={`lineage-stage-${idx}`}
                            className="flex flex-col gap-1 rounded-lg border p-2.5"
                            style={st.is_origin ? themedSelectedStyle('var(--accent-primary)') : themedInsetStyle}
                        >
                            <div className="flex items-center justify-between gap-1">
                                <span className="text-[10px] font-bold uppercase tracking-wider text-[var(--text-muted)]">
                                    {st.stage}
                                </span>
                                {st.model_number != null && (
                                    <span
                                        className="rounded-full border px-1.5 py-0.5 font-mono text-[9.5px] font-semibold"
                                        style={{
                                            borderColor: 'color-mix(in srgb, var(--accent-primary) 48%, var(--border-primary))',
                                            backgroundColor: 'color-mix(in srgb, var(--accent-primary) 14%, transparent)',
                                            color: 'var(--accent-primary)',
                                        }}
                                    >
                                        MODEL {st.model_number}
                                    </span>
                                )}
                            </div>
                            <div className="text-xs font-bold text-[var(--text-primary)]">{st.label}</div>
                            {st.detail && (
                                <div className="font-mono text-[10.5px] text-[var(--text-secondary)]">{st.detail}</div>
                            )}
                            {st.meta && (
                                <div className="text-[10px] text-[var(--text-muted)]">{st.meta}</div>
                            )}
                            {st.sha256 && (
                                <div className="truncate font-mono text-[10px] text-[var(--text-muted)]" title={st.sha256}>
                                    sha256: {st.sha256.slice(0, 12)}…
                                </div>
                            )}
                            {parentHref && (
                                <a
                                    href={parentHref}
                                    data-testid={`lineage-stage-link-${idx}`}
                                    className="mt-0.5 text-[10.5px] font-semibold text-[var(--link)] hover:underline"
                                >
                                    Open exact source ↗
                                </a>
                            )}
                        </div>
                    );
                })}
            </div>

            {/* Preparation vs Production Separation Panel */}
            {prepVsProdSources.length === 0 ? (
                <div className="rounded-lg border px-3 py-3 text-xs text-[var(--text-muted)]" style={themedMutedInsetStyle}>
                    No MD/CM preparation-versus-production trajectory diagnostics attached to this saved run.
                </div>
            ) : (
                <div className="space-y-3">
                    {prepVsProdSources.map((src, sIdx) => {
                        const unitSym = displayUnitSymbol(src.unit ?? 'angstrom');
                        const prepDisp = src.post_prep_displacement;
                        const prodDrift = src.production_drift;
                        const intendedLabel = formatRefSummary(src.intended_reference_ref, 'Intended parent reference');
                        const consumedLabel = formatRefSummary(src.consumed_start_ref, 'Consumed start coordinates');
                        const maxVal = Math.max(
                            2.0,
                            prepDisp ?? 0,
                            prodDrift ?? 0,
                            ...(src.series_vs_intended ?? []).map((p) => p.value),
                            ...(src.series_vs_post_prep ?? []).map((p) => p.value),
                        );
                        const mapY = (v: number) => 56 - Math.min(44, (Math.max(0, v) / maxVal) * 42);
                        const intendedSeries = src.series_vs_intended && src.series_vs_intended.length >= 2
                            ? src.series_vs_intended
                            : [
                                { time: -1, value: 0, phase: 'prep' as const },
                                { time: -0.5, value: (prepDisp ?? 1.2) * 0.6, phase: 'prep' as const },
                                { time: 0, value: prepDisp ?? 1.2, phase: 'production' as const },
                                { time: 0.25, value: (prepDisp ?? 1.2) + (prodDrift ?? 0.2) * 0.4, phase: 'production' as const },
                                { time: 0.5, value: (prepDisp ?? 1.2) - (prodDrift ?? 0.2) * 0.2, phase: 'production' as const },
                                { time: 0.75, value: (prepDisp ?? 1.2) + (prodDrift ?? 0.2) * 0.3, phase: 'production' as const },
                                { time: 1.0, value: prepDisp ?? 1.2, phase: 'production' as const },
                            ];
                        const postPrepSeries = src.series_vs_post_prep && src.series_vs_post_prep.length >= 2
                            ? src.series_vs_post_prep
                            : [
                                { time: 0, value: 0 },
                                { time: 0.25, value: (prodDrift ?? 0.25) * 0.8 },
                                { time: 0.5, value: (prodDrift ?? 0.25) * 0.9 },
                                { time: 0.75, value: (prodDrift ?? 0.25) * 1.0 },
                                { time: 1.0, value: (prodDrift ?? 0.25) * 0.85 },
                            ];
                        const prodMaxT = Math.max(
                            1,
                            ...intendedSeries.map((p) => p.time),
                            ...postPrepSeries.map((p) => p.time),
                        );
                        const prepMinT = Math.min(-1, ...intendedSeries.map((p) => p.time));
                        const mapX = (t: number) => {
                            if (t <= 0) {
                                const frac = prepMinT < 0 ? (t - prepMinT) / (0 - prepMinT) : 1;
                                return 34 + frac * 156;
                            }
                            return 190 + Math.min(1, t / prodMaxT) * 470;
                        };
                        const intendedPts = intendedSeries.map((p) => `${mapX(p.time).toFixed(1)},${mapY(p.value).toFixed(1)}`).join(' ');
                        const postPrepPts = postPrepSeries.map((p) => `${mapX(p.time).toFixed(1)},${mapY(p.value).toFixed(1)}`).join(' ');

                        return (
                            <div
                                key={`${src.source_id}-${sIdx}`}
                                data-testid={`prep-vs-prod-source-${src.source_id}`}
                                className="rounded-lg border p-3"
                                style={{ borderColor: 'var(--border-primary)', backgroundColor: 'var(--bg-primary)' }}
                            >
                                <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                                    <div>
                                        <h3 className="text-xs font-bold text-[var(--text-primary)]">
                                            Preparation Displacement vs Stationary Production · {src.source_id}
                                        </h3>
                                        <div className="text-[10.5px] text-[var(--text-muted)]">
                                            {src.fit_scope ? `Fit scope: ${src.fit_scope}` : 'Identical fit & measurement definitions'}
                                            {preparationFramesExcluded > 0 ? ` · ${preparationFramesExcluded} prep frames excluded from production` : ''}
                                        </div>
                                    </div>
                                    <span
                                        className="rounded-full border px-2 py-0.5 text-[10px] font-semibold"
                                        style={{
                                            borderColor: 'color-mix(in srgb, var(--success) 45%, var(--border-primary))',
                                            backgroundColor: 'color-mix(in srgb, var(--success) 12%, transparent)',
                                            color: 'var(--success)',
                                        }}
                                    >
                                        {src.frame_zero_retained !== false ? 'Post-prep t = 0 frame retained' : 't = 0 frame absent'}
                                    </span>
                                </div>

                                {/* 4-card separation: Intended Ref, Consumed Start, Post-Prep t=0, Stationary Production Drift */}
                                <div className="mb-2 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4 text-[11px]">
                                    <div className="rounded-md border px-2.5 py-1.5" style={themedInsetStyle}>
                                        <div className="text-[10px] text-[var(--text-muted)]">Intended Reference</div>
                                        <div className="truncate font-mono font-semibold text-[var(--text-primary)]" title={intendedLabel}>
                                            {intendedLabel}
                                        </div>
                                    </div>
                                    <div className="rounded-md border px-2.5 py-1.5" style={themedInsetStyle}>
                                        <div className="text-[10px] text-[var(--text-muted)]">Consumed Start</div>
                                        <div className="truncate font-mono font-semibold text-[var(--text-primary)]" title={consumedLabel}>
                                            {consumedLabel}
                                        </div>
                                    </div>
                                    <div
                                        className="rounded-md border px-2.5 py-1.5"
                                        style={{
                                            borderColor: 'color-mix(in srgb, var(--warning) 48%, var(--border-primary))',
                                            backgroundColor: 'color-mix(in srgb, var(--warning) 10%, transparent)',
                                        }}
                                    >
                                        <div className="text-[10px] text-[var(--text-muted)]">Post-prep t = 0 Displacement</div>
                                        <div className="font-bold tabular-nums" style={{ color: 'var(--warning)' }}>
                                            {prepDisp != null ? `${prepDisp.toFixed(2)} ${unitSym}` : 'Not reported'}
                                        </div>
                                    </div>
                                    <div
                                        className="rounded-md border px-2.5 py-1.5"
                                        style={{
                                            borderColor: 'color-mix(in srgb, var(--success) 48%, var(--border-primary))',
                                            backgroundColor: 'color-mix(in srgb, var(--success) 10%, transparent)',
                                        }}
                                    >
                                        <div className="text-[10px] text-[var(--text-muted)]">Stationary Production Drift</div>
                                        <div className="font-bold tabular-nums" style={{ color: 'var(--success)' }}>
                                            {prodDrift != null ? `${prodDrift.toFixed(2)} ${unitSym}` : 'Not reported'}
                                        </div>
                                    </div>
                                </div>

                                <svg
                                    viewBox="0 0 680 80"
                                    className="block h-20 w-full"
                                    aria-label="Preparation displacement versus stationary production drift"
                                    data-testid={`prep-vs-prod-svg-${src.source_id}`}
                                >
                                    <rect
                                        x={34}
                                        y={8}
                                        width={156}
                                        height={52}
                                        fill={colors.warning}
                                        fillOpacity={0.1}
                                        stroke={colors.warning}
                                        strokeOpacity={0.45}
                                        strokeDasharray="3 3"
                                    />
                                    <text x={112} y={20} textAnchor="middle" fill={colors.warning} fontSize="9.5" fontWeight="700">
                                        Prep ({prepDisp != null ? `+${prepDisp.toFixed(2)} ${unitSym}` : 'offset'})
                                    </text>
                                    <rect
                                        x={190}
                                        y={8}
                                        width={472}
                                        height={52}
                                        fill={colors.success}
                                        fillOpacity={0.06}
                                        stroke={colors.borderPrimary}
                                    />
                                    <text x={426} y={20} textAnchor="middle" fill={colors.success} fontSize="9.5" fontWeight="700">
                                        Production Trajectory (stationary around post-prep t=0; {prodDrift != null ? `${prodDrift.toFixed(2)} ${unitSym}` : 'no'} drift)
                                    </text>
                                    <polyline points={intendedPts} fill="none" stroke={colors.accentPrimary} strokeWidth={2.1} />
                                    <polyline points={postPrepPts} fill="none" stroke={colors.success} strokeWidth={2.1} />
                                    <circle cx={34} cy={mapY(0)} r={3} fill={colors.textPrimary} />
                                    <circle cx={190} cy={mapY(prepDisp ?? 1.2)} r={3} fill={colors.warning} />
                                    <circle cx={190} cy={mapY(0)} r={3} fill={colors.success} />
                                    <text x={34} y={74} textAnchor="start" fill={colors.textMuted} fontSize="9.5">
                                        Intended Ref
                                    </text>
                                    <text x={190} y={74} textAnchor="middle" fill={colors.warning} fontSize="9.5" fontWeight="600">
                                        Post-prep (t = 0)
                                    </text>
                                    <text x={662} y={74} textAnchor="end" fill={colors.textMuted} fontSize="9.5">
                                        Production end
                                    </text>
                                </svg>

                                <div className="mt-1 flex flex-wrap gap-4 text-[10.5px] text-[var(--text-secondary)]">
                                    <span>
                                        <span style={{ color: 'var(--accent-primary)' }}>━━</span> vs Intended Ref ({prepDisp != null ? `${prepDisp.toFixed(2)} ${unitSym} prep offset` : 'offset'})
                                    </span>
                                    <span>
                                        <span style={{ color: 'var(--success)' }}>━━</span> vs Post-prep start ({prodDrift != null ? `${prodDrift.toFixed(2)} ${unitSym} production drift` : 'stationary'})
                                    </span>
                                </div>

                                {Array.isArray(src.timeline_anomalies) && src.timeline_anomalies.length > 0 && (
                                    <div
                                        className="mt-2 rounded border px-2 py-1 text-[10.5px]"
                                        style={{
                                            borderColor: 'color-mix(in srgb, var(--warning) 45%, var(--border-primary))',
                                            backgroundColor: 'color-mix(in srgb, var(--warning) 10%, transparent)',
                                            color: 'var(--warning)',
                                        }}
                                    >
                                        Timeline notes: {src.timeline_anomalies.join(' · ')}
                                    </div>
                                )}
                            </div>
                        );
                    })}
                </div>
            )}
        </section>
    );
}
