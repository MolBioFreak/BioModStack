import type {
    PopulationAtomMapping,
    PopulationContrastResult,
    PopulationDefinitionSpec,
    PopulationEventMode,
    PopulationFitMode,
    PopulationGeometryMetric,
    PopulationGroupResult,
    PopulationObservableKind,
    PopulationObservationRow,
    PopulationOverlapPolicy,
    PopulationPbcPolicy,
    PopulationReferenceSource,
    PopulationRunResponse,
    PopulationSiteSpec,
    PopulationStateRule,
    PopulationWrapInterval,
} from '../../lib/api/populations';
import type { CandidateRef } from '../../lib/binderSelectedRound';

export type PopulationsSubView = 'comparison' | 'editor' | 'sensitivity' | 'lineage';

export interface NormalizedGroupStatePoint {
    group: string;
    fraction: number | null;
    low: number | null;
    high: number | null;
    positiveCount: number | null;
    negativeCount: number | null;
    eligibleCount: number | null;
    excludedCount: number | null;
    method: string | null;
    independentUnit: string | null;
    unitCount: number | null;
    unavailableReason: string | null;
    frameFraction: number | null;
    timeFraction: number | null;
    equalReplicaFraction: number | null;
    pooledTimeFraction: number | null;
    coveredTime: number | null;
    excludedDuration: number | null;
    timeUnit: string | null;
    replicaCount: number | null;
}

export interface NormalizedContrastPoint {
    label: string;
    leftGroup: string;
    rightGroup: string;
    difference: number | null;
    low: number | null;
    high: number | null;
    method: string | null;
    independentUnit: string | null;
    unitCount: number | null;
    unavailableReason: string | null;
}

export interface NormalizedOccupancyRow {
    key: string;
    label: string;
    ruleSummary: string;
    isOther: boolean;
    isUnknown: boolean;
    groups: NormalizedGroupStatePoint[];
    contrast: NormalizedContrastPoint | null;
}

export interface NormalizedTraceSegment {
    start: number;
    end: number;
    state: string;
    isGap: boolean;
    gapLabel?: string;
    observationId?: string;
}

export interface NormalizedReplicaTrace {
    replicaId: string;
    group: string;
    timeUnit: string;
    tMin: number;
    tMax: number;
    hasFrameZero: boolean;
    segments: NormalizedTraceSegment[];
    endMarkers: Array<{ time: number; state: string; observationId?: string }>;
    frameCount: number;
}

export interface InspectedObservation {
    observationId: string;
    sourceId: string;
    sourceLabel: string;
    group: string;
    basis: string;
    coordLabel: string;
    value: number | null;
    unit: string | null;
    state: string;
    eligible: boolean;
    exclusionReason: string | null;
    replicaId: string | null;
    segmentId: string | null;
    time: number | null;
    timeUnit: string | null;
    modelNumber: number | null;
    candidateRef: CandidateRef | Record<string, unknown> | null;
    isRepresentative: boolean;
    representativeId: string | null;
    prepDisplacement: number | null;
    fitScope: string | null;
    resolvedAtoms: PopulationAtomMapping[];
    fitAtoms: PopulationAtomMapping[];
    structureUrl: string | null;
    structureFormat: 'pdb' | 'cif';
}

export interface DraftRuleRow {
    id: string;
    label: string;
    lower: string;
    upper: string;
    lowerInclusive: boolean;
    upperInclusive: boolean;
    equalsValue: string;
    priority: number;
}

export interface PopulationDraftState {
    observableKind: PopulationObservableKind;
    geometryMetric: PopulationGeometryMetric;
    fieldName: string;
    unit: string;
    wrapInterval: PopulationWrapInterval;
    pbcPolicy: PopulationPbcPolicy;
    fitMode: PopulationFitMode;
    fitSelection: string;
    measureSelection: string;
    cutoffAngstrom: string;
    minSeqSep: string;
    sites: PopulationSiteSpec[];
    referenceSource: PopulationReferenceSource | null;
    eventMode: PopulationEventMode;
    overlapPolicy: PopulationOverlapPolicy;
    otherLabel: string;
    unknownLabel: string;
    clusterFitId: string;
    rules: DraftRuleRow[];
    dirty: boolean;
}

/** Convert [0, 1] fraction to display percentage once at the presentation boundary. */
export function formatFractionPct(fraction: number | null | undefined, digits = 1): string {
    if (fraction === null || fraction === undefined || !Number.isFinite(fraction)) return 'Unavailable';
    return `${(fraction * 100).toFixed(digits)}%`;
}

/** Convert [-1, 1] signed contrast to display percentage points once at the presentation boundary. */
export function formatContrastPp(difference: number | null | undefined, digits = 1): string {
    if (difference === null || difference === undefined || !Number.isFinite(difference)) return 'Unavailable';
    const pp = difference * 100;
    const sign = pp > 0 ? '+' : pp < 0 ? '−' : '';
    return `${sign}${Math.abs(pp).toFixed(digits)} pp`;
}

/** Exact contrast role-swap symmetry (C2.10): [L, U] -> [-U, -L] and sign flips. */
export function orientContrast(
    contrast: NormalizedContrastPoint,
    swapped: boolean,
): NormalizedContrastPoint {
    if (!swapped) return contrast;
    const flippedDiff = contrast.difference === null ? null : -contrast.difference;
    const flippedLow = contrast.high === null ? null : -contrast.high;
    const flippedHigh = contrast.low === null ? null : -contrast.low;
    return {
        ...contrast,
        leftGroup: contrast.rightGroup,
        rightGroup: contrast.leftGroup,
        label: `${contrast.leftGroup} − ${contrast.rightGroup}`,
        difference: flippedDiff,
        low: flippedLow,
        high: flippedHigh,
    };
}

export function formatRuleExpression(rule: PopulationStateRule, unit?: string | null): string {
    const u = unit ? ` ${displayUnitSymbol(unit)}` : '';
    if (rule.kind === 'equals' && rule.equals !== undefined) {
        return `= ${String(rule.equals)}`;
    }
    if (rule.kind === 'in_set' && Array.isArray(rule.values) && rule.values.length > 0) {
        return `∈ {${rule.values.map(String).join(', ')}}`;
    }
    const hasLo = rule.lower !== undefined && rule.lower !== null;
    const hasHi = rule.upper !== undefined && rule.upper !== null;
    const loOp = rule.lower_inclusive === false ? '>' : '≥';
    const hiOp = rule.upper_inclusive === false ? '<' : '≤';
    if (hasLo && hasHi) {
        const loLeft = rule.lower_inclusive === false ? '<' : '≤';
        return `${rule.lower} ${loLeft} x ${hiOp} ${rule.upper}${u}`;
    }
    if (hasHi) return `x ${hiOp} ${rule.upper}${u}`;
    if (hasLo) return `x ${loOp} ${rule.lower}${u}`;
    return 'Declared rule';
}

export function displayUnitSymbol(unit: string | null | undefined): string {
    if (!unit) return '';
    const norm = unit.toLowerCase().trim();
    if (norm === 'angstrom' || norm === 'a' || norm === 'å') return 'Å';
    if (norm === 'deg' || norm === 'degree' || norm === 'degrees') return '°';
    if (norm === 'rad' || norm === 'radian' || norm === 'radians') return 'rad';
    return unit;
}

export function formatAtomBadge(atom: PopulationAtomMapping): string {
    if (atom.label && atom.label.trim()) return atom.label.trim();
    const chain = atom.chain ? `${atom.chain}:` : '';
    const res = `${atom.resname ?? ''}${atom.resseq ?? ''}${atom.insertion_code ?? ''}`;
    const atomName = atom.atom_name ?? atom.atom ?? '';
    const joined = [chain + res, atomName].filter(Boolean).join(':');
    return joined || 'Mapped atom';
}

export function buildNormalizedOccupancyRows(run: PopulationRunResponse | null | undefined): NormalizedOccupancyRow[] {
    const result = run?.result;
    if (!result || !Array.isArray(result.groups) || result.groups.length === 0) return [];

    const def = (result.definition_snapshot?.definition ?? run?.params?.definition) as Partial<PopulationDefinitionSpec> | undefined;
    const otherLabel = (typeof def?.other_label === 'string' && def.other_label.trim()) ? def.other_label.trim() : 'Other';
    const unknownLabel = (typeof def?.unknown_label === 'string' && def.unknown_label.trim()) ? def.unknown_label.trim() : 'Unknown';
    const unknownSet = new Set([
        unknownLabel,
        ...(Array.isArray(result.unknown_labels) ? result.unknown_labels : []),
        ...(Array.isArray(def?.unknown_labels) ? def.unknown_labels : []),
    ]);

    const rulesByState = new Map<string, PopulationStateRule>();
    if (Array.isArray(def?.state_rules)) {
        for (const r of def.state_rules) {
            if (r && typeof r.label === 'string') rulesByState.set(r.label, r);
        }
    }

    const stateOrder: string[] = [];
    const addState = (name: string) => {
        if (name && !stateOrder.includes(name)) stateOrder.push(name);
    };
    if (Array.isArray(result.categories)) {
        for (const c of result.categories) addState(String(c));
    }
    for (const grp of result.groups) {
        for (const st of grp.states ?? []) addState(st.state);
    }
    // Ensure explicit Unknown row appears whenever excluded/unknown observations exist.
    const totalExcluded = result.reconciliation?.excluded_count ?? result.excluded_count ?? 0;
    const hasExplicitUnknown = stateOrder.some((s) => unknownSet.has(s));
    if (totalExcluded > 0 && !hasExplicitUnknown) {
        addState(unknownLabel);
    }

    const contrastsByState = new Map<string, PopulationContrastResult>();
    for (const ct of result.contrasts ?? []) {
        const key = ct.state || result.target_state || stateOrder[0] || '';
        if (key && !contrastsByState.has(key)) contrastsByState.set(key, ct);
    }

    const obsUnit = def?.observable && typeof def.observable === 'object' ? def.observable.unit : null;
    const groups: PopulationGroupResult[] = result.groups;

    return stateOrder.map((stateName) => {
        const isUnknown = unknownSet.has(stateName);
        const isOther = !isUnknown && stateName === otherLabel;
        const rule = rulesByState.get(stateName);
        const ruleSummary = isUnknown
            ? 'Not evaluable · excluded from eligible denominator'
            : isOther
                ? 'Measured residual outside named rules'
                : rule
                    ? formatRuleExpression(rule, obsUnit)
                    : 'Declared state';

        const groupPoints: NormalizedGroupStatePoint[] = groups.map((grp) => {
            const st = (grp.states ?? []).find((s) => s.state === stateName);
            if (!st && isUnknown) {
                const excl = grp.reconciliation?.excluded_count ?? 0;
                const sel = grp.reconciliation?.selected_unique_count ?? ((grp.reconciliation?.eligible_count ?? 0) + excl);
                return {
                    group: grp.group,
                    fraction: null,
                    low: null,
                    high: null,
                    positiveCount: excl,
                    negativeCount: null,
                    eligibleCount: sel,
                    excludedCount: excl,
                    method: null,
                    independentUnit: grp.support?.independent_unit ?? result.unit_of_independence ?? null,
                    unitCount: grp.support?.independent_unit_count ?? null,
                    unavailableReason: 'Excluded from eligible denominator (Unknown ≠ Other)',
                    frameFraction: null,
                    timeFraction: null,
                    equalReplicaFraction: null,
                    pooledTimeFraction: null,
                    coveredTime: grp.support?.covered_time ?? grp.reconciliation?.covered_time ?? null,
                    excludedDuration: grp.support?.excluded_duration ?? grp.reconciliation?.excluded_duration ?? null,
                    timeUnit: grp.support?.time_unit ?? grp.reconciliation?.time_unit ?? null,
                    replicaCount: grp.support?.replica_count ?? null,
                };
            }
            const iv = st?.interval ?? null;
            return {
                group: grp.group,
                fraction: st?.fraction ?? null,
                low: iv?.low ?? null,
                high: iv?.high ?? null,
                positiveCount: st?.positive_count ?? null,
                negativeCount: st?.negative_count ?? null,
                eligibleCount: st?.eligible_count ?? grp.reconciliation?.eligible_count ?? null,
                excludedCount: st?.excluded_count ?? grp.reconciliation?.excluded_count ?? null,
                method: iv?.method ?? null,
                independentUnit: iv?.independent_unit ?? grp.support?.independent_unit ?? result.unit_of_independence ?? null,
                unitCount: iv?.unit_count ?? grp.support?.independent_unit_count ?? null,
                unavailableReason: st?.unavailable_reason ?? iv?.unavailable_reason ?? null,
                frameFraction: st?.frame_fraction ?? null,
                timeFraction: st?.time_fraction ?? null,
                equalReplicaFraction: st?.equal_replica_fraction ?? st?.time_series?.equal_replica_fraction ?? null,
                pooledTimeFraction: st?.pooled_time_fraction ?? st?.time_series?.pooled_time_fraction ?? null,
                coveredTime: st?.time_series?.covered_time ?? grp.support?.covered_time ?? grp.reconciliation?.covered_time ?? null,
                excludedDuration: grp.support?.excluded_duration ?? grp.reconciliation?.excluded_duration ?? null,
                timeUnit: grp.support?.time_unit ?? grp.reconciliation?.time_unit ?? null,
                replicaCount: st?.time_series?.replica_count ?? grp.support?.replica_count ?? null,
            };
        });

        const ct = contrastsByState.get(stateName);
        const contrast: NormalizedContrastPoint | null = ct
            ? {
                label: ct.label || `${ct.right_group} − ${ct.left_group}`,
                leftGroup: ct.left_group,
                rightGroup: ct.right_group,
                difference: ct.difference ?? null,
                low: ct.interval?.low ?? null,
                high: ct.interval?.high ?? null,
                method: ct.interval?.method ?? null,
                independentUnit: ct.interval?.independent_unit ?? null,
                unitCount: ct.interval?.unit_count ?? null,
                unavailableReason: ct.unavailable_reason ?? ct.interval?.unavailable_reason ?? null,
            }
            : null;

        return {
            key: stateName,
            label: stateName,
            ruleSummary,
            isOther,
            isUnknown,
            groups: groupPoints,
            contrast,
        };
    });
}

/** Build linear replica traces with explicit gap breaks and frame-0 retention (never drops t=0). */
export function buildReplicaTraces(
    observations: PopulationObservationRow[],
    maxTimeGap?: number | null,
): NormalizedReplicaTrace[] {
    const ordered = observations.filter((obs) => obs.time !== null && Number.isFinite(obs.time));
    if (ordered.length === 0) return [];

    const byReplica = new Map<string, PopulationObservationRow[]>();
    for (const row of ordered) {
        const repKey = `${row.group}::${row.replica_id || row.source_id || 'replica'}`;
        const list = byReplica.get(repKey) ?? [];
        list.push(row);
        byReplica.set(repKey, list);
    }

    const traces: NormalizedReplicaTrace[] = [];
    for (const [, rows] of byReplica) {
        const sorted = [...rows].sort((a, b) => (a.time ?? 0) - (b.time ?? 0));
        const tMin = sorted[0].time ?? 0;
        const tMax = sorted[sorted.length - 1].time ?? tMin;
        const timeUnit = sorted.find((r) => r.time_unit)?.time_unit ?? 'ns';
        const replicaId = sorted[0].replica_id || sorted[0].source_id || 'rep1';
        const group = sorted[0].group;
        const hasFrameZero = sorted.some((r) => r.time === 0);

        // Compute median positive dt when explicit maxTimeGap is absent, so obvious gaps render explicitly.
        const dts: number[] = [];
        for (let i = 0; i < sorted.length - 1; i++) {
            const dt = (sorted[i + 1].time ?? 0) - (sorted[i].time ?? 0);
            if (dt > 0) dts.push(dt);
        }
        dts.sort((a, b) => a - b);
        const medianDt = dts.length > 0 ? dts[Math.floor(dts.length / 2)] : null;
        const gapThreshold = maxTimeGap && maxTimeGap > 0
            ? maxTimeGap
            : (medianDt && medianDt > 0 ? medianDt * 2.5 : null);

        const segments: NormalizedTraceSegment[] = [];
        const endMarkers: Array<{ time: number; state: string; observationId?: string }> = [];

        for (let i = 0; i < sorted.length - 1; i++) {
            const cur = sorted[i];
            const nxt = sorted[i + 1];
            const t0 = cur.time ?? 0;
            const t1 = nxt.time ?? t0;
            if (t1 <= t0) continue;
            const dt = t1 - t0;
            const segChanged = Boolean(cur.segment_id && nxt.segment_id && cur.segment_id !== nxt.segment_id);
            const explicitGap = Boolean(
                cur.additional_flags?.includes('time_gap')
                || cur.exclusion_reason === 'time_gap'
                || segChanged
                || (gapThreshold !== null && dt > gapThreshold),
            );
            if (explicitGap) {
                // Never bridge across a gap, restart, or segment boundary.
                endMarkers.push({
                    time: t0,
                    state: cur.state || 'Unknown',
                    observationId: cur.observation_id,
                });
                segments.push({
                    start: t0,
                    end: t1,
                    state: 'Gap',
                    isGap: true,
                    gapLabel: `${dt.toFixed(dt >= 10 ? 0 : 1)} ${timeUnit} gap`,
                    observationId: cur.observation_id,
                });
            } else if (!cur.state || cur.state === 'Unknown' || cur.exclusion_reason) {
                segments.push({
                    start: t0,
                    end: t1,
                    state: 'Unknown',
                    isGap: true,
                    gapLabel: `${dt.toFixed(dt >= 10 ? 0 : 1)} ${timeUnit} excl`,
                    observationId: cur.observation_id,
                });
            } else {
                segments.push({
                    start: t0,
                    end: t1,
                    state: cur.state,
                    isGap: false,
                    observationId: cur.observation_id,
                });
            }
        }

        const last = sorted[sorted.length - 1];
        endMarkers.push({
            time: last.time ?? tMax,
            state: last.state || 'Unknown',
            observationId: last.observation_id,
        });

        traces.push({
            replicaId,
            group,
            timeUnit,
            tMin,
            tMax,
            hasFrameZero,
            segments,
            endMarkers,
            frameCount: sorted.length,
        });
    }
    return traces;
}

export function createDraftFromRun(run: PopulationRunResponse | null | undefined): PopulationDraftState {
    const def = (run?.result?.definition_snapshot?.definition ?? run?.params?.definition) as Partial<PopulationDefinitionSpec> | undefined;
    const obs = def?.observable;
    const kind: PopulationObservableKind = obs?.kind ?? 'geometry';
    const metric: PopulationGeometryMetric = (obs?.metric ?? 'distance') as PopulationGeometryMetric;
    const rawRules = Array.isArray(def?.state_rules) && def.state_rules.length > 0
        ? def.state_rules
        : [
            { label: 'Open', kind: 'interval' as const, upper: 4.2, upper_inclusive: true, priority: 1 },
            { label: 'Closed', kind: 'interval' as const, lower: 6.0, lower_inclusive: true, priority: 2 },
        ];
    const rules: DraftRuleRow[] = rawRules.map((r, idx) => ({
        id: r.rule_id || `rule_${idx + 1}`,
        label: r.label,
        lower: r.lower !== undefined && r.lower !== null ? String(r.lower) : '',
        upper: r.upper !== undefined && r.upper !== null ? String(r.upper) : '',
        lowerInclusive: r.lower_inclusive !== false,
        upperInclusive: r.upper_inclusive !== false,
        equalsValue: r.equals !== undefined ? String(r.equals) : (Array.isArray(r.values) ? r.values.map(String).join(', ') : ''),
        priority: typeof r.priority === 'number' ? r.priority : idx + 1,
    }));

    const sites: PopulationSiteSpec[] = Array.isArray(obs?.sites) && obs.sites.length > 0
        ? obs.sites
        : [
            { chain: 'A', resseq: 142, resname: 'CYS', atom_name: 'SG', label: 'A:Cys142:SG' },
            { chain: 'A', resseq: 218, resname: 'HIS', atom_name: 'NE2', label: 'A:His218:NE2' },
        ];

    return {
        observableKind: kind,
        geometryMetric: metric,
        fieldName: obs?.field ?? 'plddt_overall',
        unit: obs?.unit ?? (metric === 'dihedral' || metric === 'angle' ? 'deg' : 'angstrom'),
        wrapInterval: (obs?.wrap_interval as PopulationWrapInterval) ?? '(-180,180]',
        pbcPolicy: (obs?.pbc_policy ?? def?.pbc_policy ?? 'none') as PopulationPbcPolicy,
        fitMode: (obs?.fit_mode ?? 'kabsch') as PopulationFitMode,
        fitSelection: typeof obs?.fit_selection === 'string'
            ? obs.fit_selection
            : (obs?.fit_selection ? JSON.stringify(obs.fit_selection) : 'chain A and name CA'),
        measureSelection: typeof obs?.measure_selection === 'string'
            ? obs.measure_selection
            : (obs?.measure_selection ? JSON.stringify(obs.measure_selection) : 'chain A and resid 140-225 and name CA'),
        cutoffAngstrom: obs?.cutoff_angstrom !== undefined ? String(obs.cutoff_angstrom) : '4.5',
        minSeqSep: obs?.min_seq_sep !== undefined ? String(obs.min_seq_sep) : '1',
        sites,
        referenceSource: def?.reference_source ?? null,
        eventMode: (def?.event_mode ?? 'exclusive') as PopulationEventMode,
        overlapPolicy: (def?.overlap_policy ?? 'explicit_precedence') as PopulationOverlapPolicy,
        otherLabel: def?.other_label ?? 'Other',
        unknownLabel: def?.unknown_label ?? 'Unknown',
        clusterFitId: obs?.cluster_fit_id ?? '',
        rules,
        dirty: false,
    };
}

export function draftToDefinitionSpec(draft: PopulationDraftState): PopulationDefinitionSpec {
    const isGeometry = draft.observableKind === 'geometry';
    const isPeriodic = isGeometry && draft.geometryMetric === 'dihedral';
    const observable: PopulationDefinitionSpec['observable'] = {
        kind: draft.observableKind,
        unit: draft.unit || undefined,
        pbc_policy: draft.pbcPolicy,
    };
    if (isGeometry) {
        observable.metric = draft.geometryMetric;
        if (draft.geometryMetric === 'distance' || draft.geometryMetric === 'angle' || draft.geometryMetric === 'dihedral') {
            const need = draft.geometryMetric === 'distance' ? 2 : draft.geometryMetric === 'angle' ? 3 : 4;
            const padded = [...draft.sites];
            while (padded.length < need) {
                padded.push({ chain: 'A', resseq: 1 + padded.length, atom_name: 'CA' });
            }
            observable.sites = padded.slice(0, need);
        }
        if (isPeriodic) {
            observable.periodic = true;
            observable.wrap_interval = draft.wrapInterval;
        }
        if (draft.geometryMetric === 'rmsd') {
            observable.fit_mode = draft.fitMode;
            if (draft.fitSelection.trim()) observable.fit_selection = draft.fitSelection.trim();
            if (draft.measureSelection.trim()) observable.measure_selection = draft.measureSelection.trim();
        }
        if (
            draft.geometryMetric === 'contact_count'
            || draft.geometryMetric === 'contact_fraction'
            || draft.geometryMetric === 'contact_event'
        ) {
            const cut = Number(draft.cutoffAngstrom);
            observable.cutoff_angstrom = Number.isFinite(cut) && cut > 0 ? cut : 4.5;
            const sep = Number(draft.minSeqSep);
            observable.min_seq_sep = Number.isFinite(sep) && sep >= 0 ? Math.trunc(sep) : 1;
        }
    } else {
        observable.field = draft.fieldName.trim() || 'state';
        if (draft.observableKind === 'cluster_assignment' && draft.clusterFitId.trim()) {
            observable.cluster_fit_id = draft.clusterFitId.trim();
        }
    }

    const state_rules: PopulationStateRule[] = draft.rules.map((r, idx) => {
        const isCategorical = draft.observableKind === 'categorical' || draft.observableKind === 'cluster_assignment';
        if (isCategorical) {
            const vals = r.equalsValue.split(',').map((s) => s.trim()).filter(Boolean);
            if (vals.length <= 1) {
                return {
                    label: r.label.trim() || `State_${idx + 1}`,
                    rule_id: r.id,
                    kind: 'equals',
                    equals: vals[0] ?? r.label.trim(),
                    priority: r.priority,
                };
            }
            return {
                label: r.label.trim() || `State_${idx + 1}`,
                rule_id: r.id,
                kind: 'in_set',
                values: vals,
                priority: r.priority,
            };
        }
        const lo = r.lower.trim() !== '' && Number.isFinite(Number(r.lower)) ? Number(r.lower) : null;
        const hi = r.upper.trim() !== '' && Number.isFinite(Number(r.upper)) ? Number(r.upper) : null;
        return {
            label: r.label.trim() || `State_${idx + 1}`,
            rule_id: r.id,
            kind: isPeriodic ? 'periodic_interval' : 'interval',
            lower: lo,
            upper: hi,
            lower_inclusive: r.lowerInclusive,
            upper_inclusive: r.upperInclusive,
            unit: draft.unit || undefined,
            priority: r.priority,
        };
    });

    return {
        schema_version: 'bms.population_definition.v1',
        event_mode: draft.eventMode,
        observable,
        state_rules,
        other_label: draft.otherLabel.trim() || 'Other',
        unknown_label: draft.unknownLabel.trim() || 'Unknown',
        unknown_labels: [draft.unknownLabel.trim() || 'Unknown'],
        overlap_policy: draft.overlapPolicy,
        pbc_policy: draft.pbcPolicy,
        reference_source: draft.referenceSource,
    };
}
