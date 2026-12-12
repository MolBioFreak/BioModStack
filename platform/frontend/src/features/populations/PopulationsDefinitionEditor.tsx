import { BMS_CONTROL, BMS_PANEL_SURFACE_SOFT, BMS_SMALL_CONTROL } from '../../components/ui/bmsStyle';
import { themedInputStyle, themedInsetStyle, themedMutedInsetStyle, themedSelectedStyle } from '../../components/ProteinDesignWorkflow';
import type {
    PopulationDefinitionPreviewResponse,
    PopulationDefinitionValidateResponse,
    PopulationEventMode,
    PopulationFitMode,
    PopulationGeometryMetric,
    PopulationMappingDiagnostics,
    PopulationObservableKind,
    PopulationOverlapPolicy,
    PopulationPbcPolicy,
    PopulationWrapInterval,
} from '../../lib/api/populations';
import type { DraftRuleRow, PopulationDraftState } from './populationsTypes';

interface PopulationsDefinitionEditorProps {
    savedRunId: string | null;
    draft: PopulationDraftState;
    onChangeDraft: (updater: (prev: PopulationDraftState) => PopulationDraftState) => void;
    onRevertDraft: () => void;
    onValidateDraft: () => void;
    onPreviewDraft: () => void;
    onComputeNewRun: () => void;
    validating: boolean;
    previewing: boolean;
    submitting: boolean;
    toolkitOffline: boolean;
    validationResult: PopulationDefinitionValidateResponse | null;
    validationError: string | null;
    previewResult: PopulationDefinitionPreviewResponse | null;
    savedMappingDiagnostics?: PopulationMappingDiagnostics | null;
    savedMeasurementDigest?: string | null;
    onSyncSiteFromInspector?: (siteIndex: number) => void;
}

export function PopulationsDefinitionEditor({
    savedRunId,
    draft,
    onChangeDraft,
    onRevertDraft,
    onValidateDraft,
    onPreviewDraft,
    onComputeNewRun,
    validating,
    previewing,
    submitting,
    toolkitOffline,
    validationResult,
    validationError,
    previewResult,
    savedMappingDiagnostics,
    savedMeasurementDigest,
    onSyncSiteFromInspector,
}: PopulationsDefinitionEditorProps) {
    const diag = previewResult?.mapping_diagnostics ?? savedMappingDiagnostics ?? null;
    const eligibleCount = diag?.eligible_count ?? 0;
    const excludedCount = diag?.excluded_count ?? 0;
    const totalCount = eligibleCount + excludedCount;
    const mappedPct = totalCount > 0 ? (eligibleCount / totalCount) * 100 : 0;
    const excludedPct = totalCount > 0 ? 100 - mappedPct : 0;
    const excludedReasons = Object.entries(diag?.excluded_by_reason ?? {})
        .map(([reason, count]) => `${count} ${reason}`)
        .join(' · ');
    const canReuseGeometry = Boolean(
        savedMeasurementDigest
        && validationResult?.measurement_digest
        && savedMeasurementDigest === validationResult.measurement_digest,
    );

    const updateRule = (ruleId: string, patch: Partial<DraftRuleRow>) => {
        onChangeDraft((prev) => ({
            ...prev,
            dirty: true,
            rules: prev.rules.map((r) => (r.id === ruleId ? { ...r, ...patch } : r)),
        }));
    };

    const addRule = () => {
        onChangeDraft((prev) => ({
            ...prev,
            dirty: true,
            rules: [
                ...prev.rules,
                {
                    id: `rule_${prev.rules.length + 1}_${Date.now()}`,
                    label: `State ${prev.rules.length + 1}`,
                    lower: '',
                    upper: '',
                    lowerInclusive: true,
                    upperInclusive: true,
                    equalsValue: '',
                    priority: prev.rules.length + 1,
                },
            ],
        }));
    };

    const removeRule = (ruleId: string) => {
        onChangeDraft((prev) => ({
            ...prev,
            dirty: true,
            rules: prev.rules.length > 1 ? prev.rules.filter((r) => r.id !== ruleId) : prev.rules,
        }));
    };

    const isGeometry = draft.observableKind === 'geometry';
    const isCategorical = draft.observableKind === 'categorical' || draft.observableKind === 'cluster_assignment';
    const isDihedral = isGeometry && draft.geometryMetric === 'dihedral';
    const isRmsd = isGeometry && draft.geometryMetric === 'rmsd';
    const isContact = isGeometry && (
        draft.geometryMetric === 'contact_count'
        || draft.geometryMetric === 'contact_fraction'
        || draft.geometryMetric === 'contact_event'
    );
    const siteTargetCount = draft.geometryMetric === 'distance' ? 2 : draft.geometryMetric === 'angle' ? 3 : 4;

    return (
        <section
            aria-label="Definition Editor"
            data-testid="populations-definition-editor"
            className={`mb-3 p-3.5 ${BMS_PANEL_SURFACE_SOFT}`}
            style={{
                borderColor: draft.dirty
                    ? 'color-mix(in srgb, var(--warning) 55%, var(--border-primary))'
                    : 'var(--border-primary)',
            }}
        >
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-sm font-bold text-[var(--text-primary)]">
                        Definition Editor
                        {savedRunId ? ` · Saved Run ${savedRunId} Preserved` : ''}
                    </h2>
                    <span
                        className="rounded-full border px-2 py-0.5 text-[10.5px] font-semibold"
                        style={draft.dirty ? {
                            borderColor: 'color-mix(in srgb, var(--warning) 50%, var(--border-primary))',
                            backgroundColor: 'color-mix(in srgb, var(--warning) 14%, transparent)',
                            color: 'var(--warning)',
                        } : themedInsetStyle}
                    >
                        {draft.dirty ? 'Unsaved Draft' : 'Matches Saved Definition'}
                    </span>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                    <button
                        type="button"
                        data-testid="btn-validate-draft"
                        onClick={onValidateDraft}
                        disabled={validating}
                        className={`px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] ${BMS_CONTROL}`}
                    >
                        {validating ? 'Validating…' : 'Validate'}
                    </button>
                    <button
                        type="button"
                        data-testid="btn-preview-coverage"
                        onClick={onPreviewDraft}
                        disabled={previewing}
                        className={`px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] ${BMS_CONTROL}`}
                    >
                        {previewing ? 'Previewing…' : 'Preview coverage'}
                    </button>
                    {draft.dirty && (
                        <button
                            type="button"
                            data-testid="btn-revert-draft-inline"
                            onClick={onRevertDraft}
                            className={`px-2.5 py-1 text-xs font-medium text-[var(--text-secondary)] ${BMS_CONTROL}`}
                        >
                            Revert
                        </button>
                    )}
                    <button
                        type="button"
                        data-testid="btn-compute-new-run"
                        onClick={onComputeNewRun}
                        disabled={submitting || toolkitOffline}
                        className="rounded-lg border px-3 py-1 text-xs font-semibold transition-colors disabled:opacity-50"
                        style={themedSelectedStyle('var(--accent-primary)')}
                        title={toolkitOffline ? 'Stats Toolkit is offline; recompute paused' : 'Submit POST /api/analyses/populations'}
                    >
                        {submitting ? 'Submitting…' : 'Compute new run'}
                    </button>
                </div>
            </div>

            {/* Observable & Measurement Geometry Controls */}
            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                    Observable Source
                    <select
                        aria-label="Observable Source"
                        data-testid="editor-observable-kind"
                        value={isGeometry ? `geometry:${draft.geometryMetric}` : draft.observableKind}
                        onChange={(e) => {
                            const raw = e.target.value;
                            onChangeDraft((prev) => {
                                if (raw.startsWith('geometry:')) {
                                    const metric = raw.slice('geometry:'.length) as PopulationGeometryMetric;
                                    const nextUnit = metric === 'dihedral' || metric === 'angle'
                                        ? 'deg'
                                        : metric === 'contact_count'
                                            ? 'count'
                                            : metric === 'contact_fraction'
                                                ? 'fraction'
                                                : metric === 'contact_event'
                                                    ? 'binary'
                                                    : 'angstrom';
                                    return {
                                        ...prev,
                                        observableKind: 'geometry',
                                        geometryMetric: metric,
                                        unit: nextUnit,
                                        dirty: true,
                                    };
                                }
                                return {
                                    ...prev,
                                    observableKind: raw as PopulationObservableKind,
                                    dirty: true,
                                };
                            });
                        }}
                        className="rounded-lg border px-2.5 py-1.5 text-xs"
                        style={themedInputStyle}
                    >
                        <option value="geometry:distance">Coordinate Geometry: Atom Distance</option>
                        <option value="geometry:angle">Coordinate Geometry: 3-Site Angle (unsigned)</option>
                        <option value="geometry:dihedral">Coordinate Geometry: Signed Dihedral (periodic wrap)</option>
                        <option value="geometry:rmsd">Coordinate Geometry: Reference RMSD (Fit ≠ Measure Kabsch)</option>
                        <option value="geometry:contact_count">Coordinate Geometry: Contact Count</option>
                        <option value="geometry:contact_fraction">Coordinate Geometry: Contact Fraction</option>
                        <option value="geometry:contact_event">Coordinate Geometry: Contact Event</option>
                        <option value="stored_field">Stored Scalar Field (precomputed)</option>
                        <option value="categorical">Stored Categorical Field</option>
                        <option value="cluster_assignment">Stored Cluster Assignment</option>
                    </select>
                </label>

                <div className="grid grid-cols-2 gap-2">
                    <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                        Unit
                        <select
                            aria-label="Observable Unit"
                            value={draft.unit}
                            onChange={(e) => onChangeDraft((prev) => ({ ...prev, unit: e.target.value, dirty: true }))}
                            className="rounded-lg border px-2 py-1.5 text-xs"
                            style={themedInputStyle}
                        >
                            <option value="angstrom">Angstrom (Å)</option>
                            <option value="nm">Nanometer (nm)</option>
                            <option value="deg">Degrees (°)</option>
                            <option value="rad">Radians (rad)</option>
                            <option value="count">Count</option>
                            <option value="fraction">Fraction</option>
                            <option value="binary">Binary</option>
                        </select>
                    </label>

                    <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                        Periodic Boundary Rule
                        <select
                            aria-label="Periodic Boundary Rule"
                            value={draft.pbcPolicy}
                            onChange={(e) => onChangeDraft((prev) => ({
                                ...prev,
                                pbcPolicy: e.target.value as PopulationPbcPolicy,
                                dirty: true,
                            }))}
                            className="rounded-lg border px-2 py-1.5 text-xs"
                            style={themedInputStyle}
                        >
                            <option value="none">No PBC (explicit)</option>
                            <option value="min_image">Min-image (PBC)</option>
                            <option value="orthorhombic">Orthorhombic box</option>
                            <option value="triclinic">Triclinic cell</option>
                            <option value="required">PBC required (fail if missing)</option>
                        </select>
                    </label>
                </div>

                {!isGeometry && (
                    <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                        Stored Field Name
                        <input
                            type="text"
                            aria-label="Stored Field Name"
                            value={draft.fieldName}
                            onChange={(e) => onChangeDraft((prev) => ({ ...prev, fieldName: e.target.value, dirty: true }))}
                            className="rounded-lg border px-2.5 py-1.5 font-mono text-xs"
                            style={themedInputStyle}
                        />
                    </label>
                )}

                {draft.observableKind === 'cluster_assignment' && (
                    <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                        Cluster Fit Provenance ID
                        <input
                            type="text"
                            aria-label="Cluster Fit Provenance ID"
                            value={draft.clusterFitId}
                            onChange={(e) => onChangeDraft((prev) => ({ ...prev, clusterFitId: e.target.value, dirty: true }))}
                            placeholder="e.g. mds_fit_v1"
                            className="rounded-lg border px-2.5 py-1.5 font-mono text-xs"
                            style={themedInputStyle}
                        />
                    </label>
                )}

                {isDihedral && (
                    <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                        Periodic Torsion Wrap Interval
                        <select
                            aria-label="Periodic Torsion Wrap Interval"
                            data-testid="editor-wrap-interval"
                            value={draft.wrapInterval}
                            onChange={(e) => onChangeDraft((prev) => ({
                                ...prev,
                                wrapInterval: e.target.value as PopulationWrapInterval,
                                dirty: true,
                            }))}
                            className="rounded-lg border px-2.5 py-1.5 font-mono text-xs"
                            style={themedInputStyle}
                        >
                            <option value="(-180,180]">(−180°, 180°]</option>
                            <option value="[0,360)">[0°, 360°)</option>
                        </select>
                    </label>
                )}

                {isGeometry && (draft.geometryMetric === 'distance' || draft.geometryMetric === 'angle' || draft.geometryMetric === 'dihedral') && (
                    <div className="flex flex-col gap-1 md:col-span-2">
                        <span className="text-[11px] font-semibold text-[var(--text-secondary)]">
                            Mapped Geometry Sites ({siteTargetCount} required · synced with inspector)
                        </span>
                        <div className="flex flex-wrap items-center gap-2">
                            {Array.from({ length: siteTargetCount }).map((_, idx) => {
                                const site = draft.sites[idx] ?? { chain: 'A', resseq: idx + 1, atom_name: 'CA' };
                                const siteLabel = site.label || `${site.chain ?? 'A'}:${site.resname ?? ''}${site.resseq ?? ''}:${site.atom_name ?? site.atom ?? 'CA'}`;
                                return (
                                    <div key={idx} className="flex items-center gap-1 rounded-lg border px-2 py-1" style={themedInsetStyle}>
                                        <span className="text-[10px] font-semibold text-[var(--text-muted)]">S{idx + 1}</span>
                                        <input
                                            type="text"
                                            aria-label={`Site ${idx + 1}`}
                                            value={siteLabel}
                                            onChange={(e) => {
                                                const val = e.target.value;
                                                onChangeDraft((prev) => {
                                                    const nextSites = [...prev.sites];
                                                    while (nextSites.length <= idx) nextSites.push({ chain: 'A', resseq: idx + 1, atom_name: 'CA' });
                                                    nextSites[idx] = { ...nextSites[idx], label: val };
                                                    return { ...prev, sites: nextSites, dirty: true };
                                                });
                                            }}
                                            className="w-28 bg-transparent font-mono text-[11px] text-[var(--text-primary)] outline-none"
                                        />
                                        {onSyncSiteFromInspector && (
                                            <button
                                                type="button"
                                                onClick={() => onSyncSiteFromInspector(idx)}
                                                className={`px-1.5 py-0.5 text-[10px] text-[var(--text-secondary)] ${BMS_SMALL_CONTROL}`}
                                            >
                                                Sync
                                            </button>
                                        )}
                                    </div>
                                );
                            })}
                        </div>
                    </div>
                )}

                {isRmsd && (
                    <>
                        <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                            Superposition Fit Selection (Kabsch proper rotation)
                            <input
                                type="text"
                                aria-label="Fit Selection"
                                value={draft.fitSelection}
                                onChange={(e) => onChangeDraft((prev) => ({ ...prev, fitSelection: e.target.value, dirty: true }))}
                                className="rounded-lg border px-2.5 py-1.5 font-mono text-xs"
                                style={themedInputStyle}
                            />
                        </label>
                        <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                            Measured Selection (distinct from Fit)
                            <input
                                type="text"
                                aria-label="Measure Selection"
                                value={draft.measureSelection}
                                onChange={(e) => onChangeDraft((prev) => ({ ...prev, measureSelection: e.target.value, dirty: true }))}
                                className="rounded-lg border px-2.5 py-1.5 font-mono text-xs"
                                style={themedInputStyle}
                            />
                        </label>
                        <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                            Fit Mode
                            <select
                                aria-label="Fit Mode"
                                value={draft.fitMode}
                                onChange={(e) => onChangeDraft((prev) => ({ ...prev, fitMode: e.target.value as PopulationFitMode, dirty: true }))}
                                className="rounded-lg border px-2.5 py-1.5 text-xs"
                                style={themedInputStyle}
                            >
                                <option value="kabsch">Kabsch proper rotation (det = +1)</option>
                                <option value="none">Explicit no-fit</option>
                            </select>
                        </label>
                    </>
                )}

                {isContact && (
                    <>
                        <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                            Contact Distance Cutoff (Å)
                            <input
                                type="number"
                                step="0.1"
                                aria-label="Contact Cutoff"
                                value={draft.cutoffAngstrom}
                                onChange={(e) => onChangeDraft((prev) => ({ ...prev, cutoffAngstrom: e.target.value, dirty: true }))}
                                className="rounded-lg border px-2.5 py-1.5 text-xs tabular-nums"
                                style={themedInputStyle}
                            />
                        </label>
                        <label className="flex flex-col gap-1 text-[11px] font-semibold text-[var(--text-secondary)]">
                            Min Sequence Separation
                            <input
                                type="number"
                                min="0"
                                aria-label="Minimum Sequence Separation"
                                value={draft.minSeqSep}
                                onChange={(e) => onChangeDraft((prev) => ({ ...prev, minSeqSep: e.target.value, dirty: true }))}
                                className="rounded-lg border px-2.5 py-1.5 text-xs tabular-nums"
                                style={themedInputStyle}
                            />
                        </label>
                    </>
                )}
            </div>

            {/* Event mode & explicit Other / Unknown partition rules */}
            <div className="mt-3 space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                        <span className="text-xs font-bold text-[var(--text-primary)]">State Partition Rules</span>
                        <select
                            aria-label="Event Mode"
                            value={draft.eventMode}
                            onChange={(e) => onChangeDraft((prev) => ({ ...prev, eventMode: e.target.value as PopulationEventMode, dirty: true }))}
                            className="rounded-md border px-2 py-0.5 text-[11px]"
                            style={themedInputStyle}
                        >
                            <option value="exclusive">Exclusive partition</option>
                            <option value="binary">Binary question</option>
                            <option value="overlapping">Overlapping binary events</option>
                        </select>
                        <select
                            aria-label="Overlap Policy"
                            value={draft.overlapPolicy}
                            onChange={(e) => onChangeDraft((prev) => ({ ...prev, overlapPolicy: e.target.value as PopulationOverlapPolicy, dirty: true }))}
                            className="rounded-md border px-2 py-0.5 text-[11px]"
                            style={themedInputStyle}
                        >
                            <option value="explicit_precedence">Explicit precedence</option>
                            <option value="ambiguous">Flag ambiguity</option>
                            <option value="reject">Reject overlaps</option>
                        </select>
                    </div>
                    <div className="flex items-center gap-2">
                        <span className="text-[10.5px] text-[var(--text-muted)]">No implicit cutoff · Unknown ≠ Other</span>
                        <button
                            type="button"
                            onClick={addRule}
                            className={`px-2 py-0.5 text-[11px] font-medium text-[var(--text-primary)] ${BMS_SMALL_CONTROL}`}
                        >
                            + Add rule
                        </button>
                    </div>
                </div>

                <div className="space-y-1.5">
                    {draft.rules.map((rule, idx) => (
                        <div
                            key={rule.id}
                            data-testid={`editor-rule-row-${idx}`}
                            className="grid grid-cols-1 items-center gap-2 rounded-lg border px-2.5 py-2 sm:grid-cols-[minmax(90px,130px)_minmax(0,1fr)_auto]"
                            style={themedInsetStyle}
                        >
                            <input
                                type="text"
                                aria-label={`Rule ${idx + 1} label`}
                                value={rule.label}
                                onChange={(e) => updateRule(rule.id, { label: e.target.value })}
                                className="rounded border px-2 py-1 text-xs font-semibold"
                                style={themedInputStyle}
                            />
                            {isCategorical ? (
                                <input
                                    type="text"
                                    aria-label={`Rule ${idx + 1} category values`}
                                    value={rule.equalsValue}
                                    onChange={(e) => updateRule(rule.id, { equalsValue: e.target.value })}
                                    placeholder="Category or comma-separated values"
                                    className="rounded border px-2 py-1 font-mono text-xs"
                                    style={themedInputStyle}
                                />
                            ) : (
                                <div className="flex flex-wrap items-center gap-1.5 text-xs tabular-nums">
                                    <span className="text-[11px] text-[var(--text-muted)]">Lower</span>
                                    <button
                                        type="button"
                                        aria-label={`Rule ${idx + 1} lower bound inclusion`}
                                        data-testid={`rule-${idx}-lower-inc`}
                                        onClick={() => updateRule(rule.id, { lowerInclusive: !rule.lowerInclusive })}
                                        className={`px-1.5 py-0.5 font-mono text-[11px] ${BMS_SMALL_CONTROL}`}
                                        title="Toggle inclusive ≥ vs exclusive >"
                                    >
                                        {rule.lowerInclusive ? '≥' : '>'}
                                    </button>
                                    <input
                                        type="number"
                                        step="0.1"
                                        aria-label={`Rule ${idx + 1} lower bound`}
                                        data-testid={`rule-${idx}-lower`}
                                        value={rule.lower}
                                        onChange={(e) => updateRule(rule.id, { lower: e.target.value })}
                                        placeholder="−∞"
                                        className="w-20 rounded border px-2 py-0.5 text-xs"
                                        style={themedInputStyle}
                                    />
                                    <span className="text-[11px] text-[var(--text-muted)]">Upper</span>
                                    <button
                                        type="button"
                                        aria-label={`Rule ${idx + 1} upper bound inclusion`}
                                        data-testid={`rule-${idx}-upper-inc`}
                                        onClick={() => updateRule(rule.id, { upperInclusive: !rule.upperInclusive })}
                                        className={`px-1.5 py-0.5 font-mono text-[11px] ${BMS_SMALL_CONTROL}`}
                                        title="Toggle inclusive ≤ vs exclusive <"
                                    >
                                        {rule.upperInclusive ? '≤' : '<'}
                                    </button>
                                    <input
                                        type="number"
                                        step="0.1"
                                        aria-label={`Rule ${idx + 1} upper bound`}
                                        data-testid={`rule-${idx}-upper`}
                                        value={rule.upper}
                                        onChange={(e) => updateRule(rule.id, { upper: e.target.value })}
                                        placeholder="+∞"
                                        className="w-20 rounded border px-2 py-0.5 text-xs"
                                        style={themedInputStyle}
                                    />
                                </div>
                            )}
                            <div className="flex items-center justify-end gap-1.5">
                                <span className="text-[10px] text-[var(--text-muted)]">P{rule.priority}</span>
                                {draft.rules.length > 1 && (
                                    <button
                                        type="button"
                                        onClick={() => removeRule(rule.id)}
                                        className={`px-1.5 py-0.5 text-[10px] text-[var(--error)] ${BMS_SMALL_CONTROL}`}
                                    >
                                        Remove
                                    </button>
                                )}
                            </div>
                        </div>
                    ))}

                    {/* Explicit Other vs Unknown partition rows */}
                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                        <div className="flex items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-[11px]" style={themedMutedInsetStyle}>
                            <label className="flex items-center gap-1.5 font-semibold text-[var(--text-primary)]">
                                Residual (measured):
                                <input
                                    type="text"
                                    aria-label="Other label"
                                    value={draft.otherLabel}
                                    onChange={(e) => onChangeDraft((prev) => ({ ...prev, otherLabel: e.target.value, dirty: true }))}
                                    className="w-24 rounded border px-1.5 py-0.5 text-[11px]"
                                    style={themedInputStyle}
                                />
                            </label>
                            <span className="text-[10px] text-[var(--text-muted)]">Eligible, outside rules</span>
                        </div>
                        <div
                            className="flex items-center justify-between gap-2 rounded-lg border px-2.5 py-1.5 text-[11px]"
                            style={{
                                borderColor: 'color-mix(in srgb, var(--error) 40%, var(--border-primary))',
                                backgroundColor: 'color-mix(in srgb, var(--error) 8%, transparent)',
                            }}
                        >
                            <label className="flex items-center gap-1.5 font-semibold text-[var(--text-primary)]">
                                Not evaluable:
                                <input
                                    type="text"
                                    aria-label="Unknown label"
                                    value={draft.unknownLabel}
                                    onChange={(e) => onChangeDraft((prev) => ({ ...prev, unknownLabel: e.target.value, dirty: true }))}
                                    className="w-24 rounded border px-1.5 py-0.5 text-[11px]"
                                    style={themedInputStyle}
                                />
                            </label>
                            <span className="text-[10px] text-[var(--error)]">Excluded (Unknown ≠ Other)</span>
                        </div>
                    </div>
                </div>
            </div>

            {/* Validation feedback */}
            {validationError && (
                <div
                    role="alert"
                    className="mt-2 rounded-lg border px-2.5 py-1.5 text-xs"
                    style={{
                        borderColor: 'color-mix(in srgb, var(--error) 50%, var(--border-primary))',
                        backgroundColor: 'color-mix(in srgb, var(--error) 12%, transparent)',
                        color: 'var(--error)',
                    }}
                >
                    {validationError}
                </div>
            )}
            {validationResult && validationResult.has_ambiguity && (
                <div
                    role="status"
                    className="mt-2 rounded-lg border px-2.5 py-1.5 text-xs"
                    style={{
                        borderColor: 'color-mix(in srgb, var(--warning) 50%, var(--border-primary))',
                        backgroundColor: 'color-mix(in srgb, var(--warning) 12%, transparent)',
                        color: 'var(--warning)',
                    }}
                >
                    Rule overlap ambiguity detected ({validationResult.rule_conflicts.length} conflict(s)). Declare explicit precedence or non-overlapping bounds.
                </div>
            )}

            {/* Mapping Coverage Diagnostics Bar */}
            <div
                className="mt-3 rounded-lg border px-3 py-2"
                style={themedInsetStyle}
                data-testid="editor-mapping-coverage"
            >
                <div className="mb-1.5 flex flex-wrap items-center justify-between gap-2 text-[11px] tabular-nums">
                    <span className="text-[var(--text-primary)]">
                        <strong>Mapping Coverage:</strong>{' '}
                        {totalCount > 0
                            ? `${eligibleCount.toLocaleString()} / ${totalCount.toLocaleString()} mapped (${mappedPct.toFixed(1)}%)`
                            : 'Run Preview coverage to inspect source mapping'}
                        {excludedReasons ? ` · ${excludedReasons} → ${draft.unknownLabel}` : ''}
                    </span>
                    <span className="text-[10.5px]" style={{ color: 'var(--warning)' }}>
                        {canReuseGeometry
                            ? 'Reuses cached geometry · Compute runs Toolkit'
                            : 'Apply edits draft only · Compute runs Stats Toolkit'}
                    </span>
                </div>
                <div
                    className="flex h-1.5 w-full overflow-hidden rounded-full"
                    style={{ backgroundColor: 'var(--bg-tertiary)' }}
                >
                    <div style={{ width: `${mappedPct}%`, backgroundColor: 'var(--success)' }} />
                    <div style={{ width: `${excludedPct}%`, backgroundColor: 'var(--error)' }} />
                </div>
            </div>
        </section>
    );
}
