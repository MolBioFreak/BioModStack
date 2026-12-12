import { lazy, Suspense, useState } from 'react';
import { BMS_CONTROL, BMS_PANEL_SURFACE, BMS_VIEWER_WELL } from '../../components/ui/bmsStyle';
import { themedInsetStyle, themedMutedInsetStyle, themedSelectedStyle } from '../../components/ProteinDesignWorkflow';
import { useThemeColors } from '../../components/useThemeColors';
import { buildCandidateParentHref } from '../../lib/api/populations';
import { displayUnitSymbol, formatAtomBadge, type InspectedObservation } from './populationsTypes';

// Demand-mounted 3D viewer: only loaded if the operator explicitly toggles live 3D inspection.
const LazyMolstarViewer = lazy(() => import('../../components/MolstarViewer'));

interface PopulationsStructureInspectorProps {
    observation: InspectedObservation | null;
    returnTo?: string | null;
    launchContextId?: string | null;
    projectId?: string | null;
    setupContextId?: string | null;
    onSelectSiteForEditor?: (siteLabel: string) => void;
}

function formatCandidateRefSummary(ref: Record<string, unknown> | null | undefined): {
    kind: string;
    jobId: string | null;
    itemId: string | null;
    artifactId: string | null;
    targetState: string | null;
    modelNumber: number | null;
} | null {
    if (!ref || typeof ref !== 'object') return null;
    const kind = typeof ref.kind === 'string' ? ref.kind : 'candidate';
    const jobId = typeof ref.job_id === 'string' ? ref.job_id : null;
    const doc = ref.document && typeof ref.document === 'object' ? ref.document as Record<string, unknown> : null;
    const itemId =
        (typeof ref.design_id === 'string' && ref.design_id)
        || (typeof ref.native_output_id === 'string' && ref.native_output_id)
        || (typeof ref.native_record_id === 'string' && ref.native_record_id)
        || (typeof ref.artifact_id === 'string' && ref.artifact_id)
        || null;
    const artifactId =
        (typeof ref.artifact_id === 'string' && ref.artifact_id)
        || (doc && typeof doc.artifact_id === 'string' && doc.artifact_id)
        || null;
    const targetState =
        (typeof ref.target_state === 'string' && ref.target_state)
        || (doc && typeof doc.target_state === 'string' && doc.target_state)
        || null;
    const modelRaw = ref.model_number ?? ref.model ?? doc?.model;
    const modelNumber = typeof modelRaw === 'number' && Number.isFinite(modelRaw) && modelRaw >= 1
        ? Math.trunc(modelRaw)
        : null;
    return { kind, jobId, itemId, artifactId, targetState, modelNumber };
}

export function PopulationsStructureInspector({
    observation,
    returnTo,
    launchContextId,
    projectId,
    setupContextId,
    onSelectSiteForEditor,
}: PopulationsStructureInspectorProps) {
    const colors = useThemeColors();
    const [showLive3D, setShowLive3D] = useState(false);

    if (!observation) {
        return (
            <aside
                aria-label="Linked Structure Inspector"
                data-testid="populations-structure-inspector"
                className={`p-3 ${BMS_PANEL_SURFACE}`}
            >
                <div className="mb-2 flex items-center justify-between gap-2">
                    <h2 className="text-sm font-bold text-[var(--text-primary)]">Structure Inspector</h2>
                    <span className="rounded-full border px-2 py-0.5 text-[10px] font-semibold" style={themedMutedInsetStyle}>
                        Idle
                    </span>
                </div>
                <div className="rounded-lg border px-3 py-6 text-center text-xs text-[var(--text-muted)]" style={themedMutedInsetStyle}>
                    Select a state row, timepoint, or member observation to inspect mapped atoms and exact parent provenance.
                </div>
            </aside>
        );
    }

    const unitSym = displayUnitSymbol(observation.unit);
    const valueLabel = observation.value !== null && Number.isFinite(observation.value)
        ? `${observation.value.toFixed(2)}${unitSym ? ` ${unitSym}` : ''}`
        : 'Not evaluable';
    const lineColor = !observation.eligible || observation.value === null
        ? colors.error
        : observation.state.toLowerCase().includes('open') || observation.state.toLowerCase().includes('active')
            ? colors.success
            : colors.warning;
    const gapPx = observation.value === null
        ? 96
        : Math.min(132, Math.max(76, Math.round(observation.value * 20)));
    const x1 = 148 - Math.round(gapPx / 2);
    const x2 = 148 + Math.round(gapPx / 2);
    const y1 = 114;
    const y2 = 122;

    const atomBadges = observation.resolvedAtoms.map(formatAtomBadge);
    const siteA = atomBadges[0] ?? 'Site 1';
    const siteB = atomBadges[1] ?? 'Site 2';

    const candSummary = formatCandidateRefSummary(observation.candidateRef as Record<string, unknown> | null);
    const parentHref = buildCandidateParentHref(observation.candidateRef, {
        returnTo,
        launchContextId,
        projectId,
        setupContextId,
    });
    const effectiveModel = candSummary?.modelNumber ?? observation.modelNumber;

    return (
        <aside
            aria-label="Linked Structure Inspector"
            data-testid="populations-structure-inspector"
            className={`p-3 ${BMS_PANEL_SURFACE}`}
        >
            <div className="mb-2 flex items-center justify-between gap-2">
                <h2 className="text-sm font-bold text-[var(--text-primary)]">Structure Inspector</h2>
                <span
                    data-testid="inspector-role-badge"
                    className="rounded-full border px-2 py-0.5 text-[10px] font-semibold"
                    style={observation.isRepresentative ? {
                        borderColor: 'color-mix(in srgb, var(--success) 48%, var(--border-primary))',
                        backgroundColor: 'color-mix(in srgb, var(--success) 12%, transparent)',
                        color: 'var(--success)',
                    } : {
                        borderColor: 'color-mix(in srgb, var(--accent-primary) 48%, var(--border-primary))',
                        backgroundColor: 'color-mix(in srgb, var(--accent-primary) 12%, transparent)',
                        color: 'var(--accent-primary)',
                    }}
                >
                    {observation.isRepresentative ? 'Representative' : 'Inspected Frame'}
                </span>
            </div>

            {/* Synchronized Measurement / Structure Viewport */}
            <div
                className={`relative overflow-hidden border border-[var(--border-primary)] ${BMS_VIEWER_WELL}`}
                style={{ height: '216px' }}
                aria-label="Synchronized structure inspection stage"
            >
                {showLive3D && observation.structureUrl ? (
                    <Suspense fallback={<div className="flex h-full items-center justify-center text-xs text-[var(--text-muted)]">Loading 3D structure…</div>}>
                        <LazyMolstarViewer
                            structureUrl={observation.structureUrl}
                            format={observation.structureFormat}
                            height={214}
                        />
                    </Suspense>
                ) : (
                    <>
                        <div className="pointer-events-none absolute left-2 right-2 top-2 z-10 flex items-center justify-between gap-1">
                            <span
                                className="truncate rounded-full border px-2 py-0.5 text-[10px] font-semibold text-[var(--text-primary)]"
                                style={{ borderColor: 'var(--border-primary)', backgroundColor: 'color-mix(in srgb, var(--bg-primary) 86%, transparent)' }}
                            >
                                {observation.sourceLabel}
                            </span>
                            <span
                                data-testid="inspector-value-badge"
                                className="rounded-full border px-2 py-0.5 text-[10px] font-bold tabular-nums"
                                style={{
                                    borderColor: 'var(--border-primary)',
                                    backgroundColor: 'color-mix(in srgb, var(--bg-primary) 86%, transparent)',
                                    color: lineColor,
                                }}
                            >
                                {valueLabel}
                            </span>
                        </div>

                        <svg
                            viewBox="0 0 296 214"
                            className="block h-full w-full"
                            aria-label="Mapped geometry site schematic"
                        >
                            {/* Ghost intended reference backbone */}
                            <path
                                d="M 26 156 C 58 62, 114 54, 146 112 C 178 168, 226 164, 268 78"
                                fill="none"
                                stroke={colors.textSecondary}
                                strokeOpacity={0.28}
                                strokeWidth={5.5}
                                strokeDasharray="5 4"
                                strokeLinecap="round"
                            />
                            {/* Inspected observation backbone */}
                            <path
                                d="M 22 162 C 54 66, 110 60, 142 118 C 174 174, 230 158, 272 72"
                                fill="none"
                                stroke={colors.accentPrimary}
                                strokeOpacity={0.78}
                                strokeWidth={7.5}
                                strokeLinecap="round"
                            />
                            <path
                                d="M 58 176 C 98 148, 154 150, 236 142"
                                fill="none"
                                stroke={colors.accentSecondary}
                                strokeOpacity={0.68}
                                strokeWidth={5.5}
                                strokeLinecap="round"
                            />
                            {/* Measurement vector & value badge */}
                            <line x1={x1} y1={y1} x2={x2} y2={y2} stroke={lineColor} strokeWidth={2.4} strokeDasharray="4 3" />
                            <line x1={148} y1={Math.round((y1 + y2) / 2)} x2={148} y2={74} stroke={lineColor} strokeWidth={1.2} strokeOpacity={0.75} />
                            <rect
                                x={106}
                                y={54}
                                width={84}
                                height={20}
                                rx={5}
                                fill={colors.bgPrimary}
                                fillOpacity={0.92}
                                stroke={lineColor}
                                strokeWidth={1.2}
                            />
                            <text x={148} y={67.5} textAnchor="middle" fill={lineColor} fontSize="10" fontWeight="700">
                                {valueLabel}
                            </text>
                            {/* Mapped atom markers */}
                            <circle cx={x1} cy={y1} r={7} fill={colors.warning} stroke={colors.bgPrimary} strokeWidth={2} />
                            <circle cx={x2} cy={y2} r={7} fill={colors.accentPrimary} stroke={colors.bgPrimary} strokeWidth={2} />
                            <rect
                                x={Math.max(4, x1 - 40)}
                                y={y1 + 14}
                                width={80}
                                height={16}
                                rx={4}
                                fill={colors.bgPrimary}
                                fillOpacity={0.9}
                                stroke={colors.warning}
                                strokeOpacity={0.55}
                            />
                            <text x={Math.max(44, x1)} y={y1 + 25} textAnchor="middle" fill={colors.textPrimary} fontSize="8.5" fontWeight="700">
                                {siteA.slice(0, 14)}
                            </text>
                            <rect
                                x={Math.min(212, x2 - 40)}
                                y={y2 + 14}
                                width={80}
                                height={16}
                                rx={4}
                                fill={colors.bgPrimary}
                                fillOpacity={0.9}
                                stroke={colors.accentPrimary}
                                strokeOpacity={0.55}
                            />
                            <text x={Math.min(252, x2)} y={y2 + 25} textAnchor="middle" fill={colors.textPrimary} fontSize="8.5" fontWeight="700">
                                {siteB.slice(0, 14)}
                            </text>
                        </svg>

                        <div
                            className="absolute bottom-1.5 left-2 right-2 flex items-center justify-between gap-2 rounded-md border px-2 py-0.5 text-[10px] text-[var(--text-secondary)]"
                            style={{ borderColor: 'var(--border-primary)', backgroundColor: 'color-mix(in srgb, var(--bg-primary) 84%, transparent)' }}
                        >
                            <span>Dashed: Parent ref{effectiveModel ? ` (MODEL ${effectiveModel})` : ''}</span>
                            <span>Camera locked</span>
                        </div>
                    </>
                )}
            </div>

            {observation.structureUrl && (
                <div className="mt-2 flex justify-end">
                    <button
                        type="button"
                        data-testid="btn-toggle-live-3d"
                        onClick={() => setShowLive3D((cur) => !cur)}
                        className={`px-2 py-1 text-[11px] font-medium text-[var(--text-primary)] ${BMS_CONTROL}`}
                    >
                        {showLive3D ? 'Show mapped schematic' : 'Load 3D Mol* viewport'}
                    </button>
                </div>
            )}

            {/* Synchronized Observation Details */}
            <div className="mt-2.5 space-y-1.5 text-[11px]" data-testid="inspector-observation-meta">
                <div className="flex items-baseline justify-between gap-2">
                    <span className="text-[var(--text-muted)]">Observation</span>
                    <span className="truncate font-mono text-[var(--text-primary)]" data-testid="inspector-observation-id">
                        {observation.observationId} ({observation.coordLabel})
                    </span>
                </div>
                <div className="flex items-baseline justify-between gap-2">
                    <span className="text-[var(--text-muted)]">Assigned state</span>
                    <span
                        data-testid="inspector-assigned-state"
                        className="rounded-full border px-2 py-0.5 text-[10px] font-semibold"
                        style={{
                            borderColor: `color-mix(in srgb, ${lineColor} 48%, var(--border-primary))`,
                            backgroundColor: `color-mix(in srgb, ${lineColor} 14%, transparent)`,
                            color: lineColor,
                        }}
                    >
                        {observation.state}
                    </span>
                </div>
                {observation.exclusionReason && (
                    <div className="flex items-baseline justify-between gap-2">
                        <span className="text-[var(--text-muted)]">Exclusion reason</span>
                        <span className="font-mono text-[var(--error)]">{observation.exclusionReason}</span>
                    </div>
                )}
                <div className="flex items-baseline justify-between gap-2">
                    <span className="text-[var(--text-muted)]">Fit scope</span>
                    <span className="text-right text-[var(--text-primary)]">{observation.fitScope ?? 'Explicit / no fit'}</span>
                </div>
                <div className="flex items-baseline justify-between gap-2">
                    <span className="text-[var(--text-muted)]">Prep displacement</span>
                    <span className="tabular-nums text-[var(--text-primary)]">
                        {observation.prepDisplacement !== null
                            ? `${observation.prepDisplacement.toFixed(2)} ${unitSym || 'Å'} (separate)`
                            : 'N/A (direct draw)'}
                    </span>
                </div>
                {observation.representativeId && (
                    <div className="flex items-baseline justify-between gap-2">
                        <span className="text-[var(--text-muted)]">Representative</span>
                        <span className="font-mono text-[var(--text-secondary)]">
                            {observation.representativeId} (kept distinct)
                        </span>
                    </div>
                )}
            </div>

            {/* Mapped Atom / Site Badges */}
            <div className="mt-2.5 rounded-lg border p-2" style={themedInsetStyle} data-testid="inspector-atom-badges">
                <div className="mb-1 text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                    Mapped Atom / Site Identities
                </div>
                <div className="flex flex-wrap gap-1.5">
                    {atomBadges.length > 0 ? atomBadges.map((badge, idx) => (
                        <button
                            key={`${badge}-${idx}`}
                            type="button"
                            onClick={() => onSelectSiteForEditor?.(badge)}
                            className="rounded-full border px-2 py-0.5 font-mono text-[10px] font-semibold transition-colors"
                            style={themedSelectedStyle('var(--accent-primary)')}
                            title={onSelectSiteForEditor ? 'Click to adopt site into definition draft' : badge}
                        >
                            {badge}
                        </button>
                    )) : (
                        <span className="text-[10.5px] text-[var(--text-muted)]">Stored scalar/category observation (no atom pairs)</span>
                    )}
                </div>
                {observation.fitAtoms.length > 0 && (
                    <div className="mt-1.5 flex flex-wrap items-center gap-1 text-[10px] text-[var(--text-muted)]">
                        <span>Fit atoms:</span>
                        {observation.fitAtoms.slice(0, 6).map((a, idx) => (
                            <span key={idx} className="rounded border px-1.5 py-0.5 font-mono text-[9.5px]" style={themedMutedInsetStyle}>
                                {formatAtomBadge(a)}
                            </span>
                        ))}
                    </div>
                )}
            </div>

            {/* Exact CandidateRef Parent Provenance & Mount-safe Jump Link */}
            <div
                className="mt-2.5 rounded-lg border p-2.5 text-[11px]"
                style={themedInsetStyle}
                data-testid="inspector-candidate-provenance"
            >
                <div className="mb-1 flex items-center justify-between gap-2">
                    <span className="text-[10px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                        Exact CandidateRef Provenance
                    </span>
                    {effectiveModel !== null && (
                        <span
                            data-testid="inspector-model-badge"
                            className="rounded-full border px-1.5 py-0.5 font-mono text-[9.5px] font-semibold"
                            style={{
                                borderColor: 'color-mix(in srgb, var(--accent-primary) 50%, var(--border-primary))',
                                backgroundColor: 'color-mix(in srgb, var(--accent-primary) 14%, transparent)',
                                color: 'var(--accent-primary)',
                            }}
                        >
                            MODEL {effectiveModel}
                        </span>
                    )}
                </div>
                {candSummary ? (
                    <div className="space-y-0.5 font-mono text-[10.5px] text-[var(--text-secondary)]">
                        <div>kind: <span className="text-[var(--text-primary)]">{candSummary.kind}</span></div>
                        {candSummary.jobId && <div>job_id: <span className="text-[var(--text-primary)]">{candSummary.jobId}</span></div>}
                        {candSummary.itemId && <div>item: <span className="text-[var(--text-primary)]">{candSummary.itemId}</span></div>}
                        {candSummary.artifactId && <div>artifact_id: <span className="text-[var(--text-primary)]">{candSummary.artifactId}</span></div>}
                        {candSummary.targetState && <div>target_state: <span className="text-[var(--text-primary)]">{candSummary.targetState}</span></div>}
                    </div>
                ) : (
                    <div className="text-[10.5px] text-[var(--text-muted)]">
                        Source ID: <span className="font-mono text-[var(--text-primary)]">{observation.sourceId}</span>
                    </div>
                )}
                {parentHref && (
                    <a
                        href={parentHref}
                        data-testid="inspector-jump-parent-link"
                        className="mt-2 inline-flex w-full items-center justify-center rounded-lg border px-2.5 py-1.5 text-xs font-semibold transition-colors hover:underline"
                        style={themedSelectedStyle('var(--accent-primary)')}
                    >
                        Jump to exact parent{effectiveModel !== null ? ` (MODEL ${effectiveModel})` : ''} ↗
                    </a>
                )}
            </div>
        </aside>
    );
}
