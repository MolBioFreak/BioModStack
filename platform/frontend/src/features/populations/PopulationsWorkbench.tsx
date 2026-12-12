import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { BMS_CONTROL, BMS_CONTROL_GROUP, BMS_PANEL_SURFACE } from '../../components/ui/bmsStyle';
import { themedInsetStyle, themedMutedInsetStyle, themedSelectedStyle } from '../../components/ProteinDesignWorkflow';
import type { Design, Job } from '../../lib/api';
import type { NativeCandidateSource } from '../../lib/binderContinuation';
import { mountedApplicationPath } from '../../lib/sourceResultReturn';
import {
    buildPopulationExportUrl,
    buildStatsToolkitRunHref,
    cancelPopulationAnalysisRun,
    exportPopulationAnalysisRun,
    extractSourceAccessDenied,
    extractSourceFreshness,
    getPopulationAnalysisRun,
    previewPopulationDefinition,
    submitPopulationAnalysis,
    validatePopulationDefinition,
    type PopulationAtomMapping,
    type PopulationDefinitionPreviewResponse,
    type PopulationDefinitionValidateResponse,
    type PopulationObservationRow,
    type PopulationRunResponse,
    type PopulationSensitivityComparison,
    type PopulationSourceAccessDeniedDetail,
    type PopulationSourceFreshnessEntry,
    type PopulationSourceInput,
} from '../../lib/api/populations';
import {
    buildNormalizedOccupancyRows,
    buildReplicaTraces,
    createDraftFromRun,
    draftToDefinitionSpec,
    formatRuleExpression,
    type InspectedObservation,
    type PopulationDraftState,
    type PopulationsSubView,
} from './populationsTypes';
import {
    DenominatorReconciliationTable,
    OccupancyAndContrastCharts,
    ReplicaTimeTraceAndMembers,
} from './PopulationsCharts';
import { PopulationsDefinitionEditor } from './PopulationsDefinitionEditor';
import { PopulationsSensitivityPanel } from './PopulationsSensitivityPanel';
import { PopulationsLineagePanel } from './PopulationsLineagePanel';
import { PopulationsStructureInspector } from './PopulationsStructureInspector';

export interface PopulationsWorkbenchProps {
    jobId?: string | null;
    activeJob?: Job | null;
    selectedDesign?: Design | null;
    selectedDesignIds?: string[];
    selectedNativeSources?: NativeCandidateSource[];
    selectedCandidateDocuments?: Record<string, { artifact_id?: string; target_state?: string; model?: number }>;
    populationRunId?: string | null;
    initialRun?: PopulationRunResponse | null;
    onSelectRunId?: (runId: string | null) => void;
    onExitPopulations?: () => void;
    returnTo?: string | null;
    launchContextId?: string | null;
    projectId?: string | null;
    setupContextId?: string | null;
}

function buildDefaultSourcesFromContext(
    jobId: string | null | undefined,
    activeJob: Job | null | undefined,
    selectedDesignIds: string[],
    selectedNativeSources: NativeCandidateSource[],
): PopulationSourceInput[] {
    const list: PopulationSourceInput[] = [];
    if (selectedNativeSources.length > 0) {
        for (const src of selectedNativeSources) {
            list.push({
                source_kind: 'native_generation',
                source_id: src.job_id || jobId || 'native_source',
                job_id: src.job_id || jobId || undefined,
                group: activeJob?.name || 'Group A',
                role: 'comparison_group',
            });
        }
    } else if (jobId) {
        const isMd = activeJob?.model_id === 'molecular_dynamics';
        const isCm = activeJob?.model_id === 'conformational_mapping';
        list.push({
            source_kind: isMd ? 'md_trajectory' : isCm ? 'cm_ensemble' : 'design_job',
            source_id: jobId,
            job_id: jobId,
            group: activeJob?.name || jobId,
            role: 'comparison_group',
            ...(selectedDesignIds.length > 0 ? { design_ids: selectedDesignIds } : {}),
        });
    }
    return list;
}

function formatErrorMessage(error: unknown, fallback: string): string {
    if (error && typeof error === 'object') {
        const detail = (error as { response?: { data?: { detail?: unknown } }; message?: string }).response?.data?.detail;
        if (typeof detail === 'string' && detail.trim()) return detail;
        if (detail && typeof detail === 'object' && typeof (detail as { detail?: unknown }).detail === 'string') {
            return String((detail as { detail: string }).detail);
        }
        if (typeof (error as { message?: unknown }).message === 'string') {
            return (error as { message: string }).message;
        }
    }
    return fallback;
}

export function PopulationsWorkbench({
    jobId,
    activeJob,
    selectedDesignIds = [],
    selectedNativeSources = [],
    populationRunId,
    initialRun = null,
    onSelectRunId,
    onExitPopulations,
    returnTo,
    launchContextId,
    projectId,
    setupContextId,
}: PopulationsWorkbenchProps) {
    const [savedRun, setSavedRun] = useState<PopulationRunResponse | null>(initialRun);
    const [loadingRun, setLoadingRun] = useState(false);
    const [loadError, setLoadError] = useState<string | null>(null);
    const [accessDenied, setAccessDenied] = useState<PopulationSourceAccessDeniedDetail | null>(null);

    const [subView, setSubView] = useState<PopulationsSubView>('comparison');
    // R2.16: Collapsible Sources & Scope rail collapsed by default.
    const [sourcesRailOpen, setSourcesRailOpen] = useState(false);
    const [mobileInspectorOpen, setMobileInspectorOpen] = useState(false);
    const [swapContrast, setSwapContrast] = useState(false);
    const [selectedState, setSelectedState] = useState<string | null>(null);
    const [focusedObservationId, setFocusedObservationId] = useState<string | null>(null);

    const [draft, setDraft] = useState<PopulationDraftState>(() => createDraftFromRun(initialRun));
    const [validating, setValidating] = useState(false);
    const [validationResult, setValidationResult] = useState<PopulationDefinitionValidateResponse | null>(null);
    const [validationError, setValidationError] = useState<string | null>(null);
    const [previewing, setPreviewing] = useState(false);
    const [previewResult, setPreviewResult] = useState<PopulationDefinitionPreviewResponse | null>(null);
    const [sensitivityPreview, setSensitivityPreview] = useState<PopulationSensitivityComparison | null>(null);
    const [sensitivityError, setSensitivityError] = useState<string | null>(null);
    const [submitting, setSubmitting] = useState(false);
    const [cancelling, setCancelling] = useState(false);
    const [statusNotice, setStatusNotice] = useState<string | null>(null);

    // Track active context & request sequence to invalidate late completions on job change or newer draft.
    const requestSeqRef = useRef(0);
    const draftDirtyRef = useRef(false);
    draftDirtyRef.current = draft.dirty;
    const lastJobIdRef = useRef<string | null | undefined>(jobId);

    // Invalidate pending work and reset selection cleanly when active job changes (R2.04 / C2.04).
    useEffect(() => {
        if (lastJobIdRef.current !== jobId) {
            lastJobIdRef.current = jobId;
            requestSeqRef.current += 1;
            setSelectedState(null);
            setFocusedObservationId(null);
            setPreviewResult(null);
            setSensitivityPreview(null);
            setValidationResult(null);
            setValidationError(null);
            setStatusNotice(null);
        }
    }, [jobId]);

    // Strictly observational ZERO-WRITE GET readback whenever populationRunId is specified (R2.15).
    useEffect(() => {
        if (!populationRunId) {
            if (!initialRun) {
                setSavedRun(null);
                setAccessDenied(null);
                setLoadError(null);
            }
            return;
        }
        if (initialRun && initialRun.run_id === populationRunId) {
            setSavedRun(initialRun);
            if (!draftDirtyRef.current) setDraft(createDraftFromRun(initialRun));
            return;
        }
        const controller = new AbortController();
        const seq = ++requestSeqRef.current;
        setLoadingRun(true);
        setLoadError(null);
        setAccessDenied(null);

        getPopulationAnalysisRun(populationRunId, { includeResult: true, signal: controller.signal })
            .then((runData) => {
                if (controller.signal.aborted || seq !== requestSeqRef.current) return;
                setSavedRun(runData);
                // Late completion never erases a newer dirty draft (C2.16).
                if (!draftDirtyRef.current) {
                    setDraft(createDraftFromRun(runData));
                }
            })
            .catch((err) => {
                if (controller.signal.aborted || seq !== requestSeqRef.current) return;
                const denied = extractSourceAccessDenied(err);
                if (denied) {
                    setAccessDenied(denied);
                    setSavedRun(null);
                } else {
                    setLoadError(formatErrorMessage(err, 'Failed to read saved population run.'));
                }
            })
            .finally(() => {
                if (!controller.signal.aborted && seq === requestSeqRef.current) {
                    setLoadingRun(false);
                }
            });

        return () => {
            controller.abort();
        };
    }, [populationRunId, initialRun, jobId]);

    const freshness = useMemo(() => extractSourceFreshness(savedRun), [savedRun]);
    const innerSummary = savedRun?.summary?.summary ?? savedRun?.summary ?? null;
    const toolkitStatus = savedRun?.summary?.toolkit_status ?? innerSummary?.toolkit_status ?? 'saved_snapshot';
    const toolkitOffline =
        toolkitStatus === 'offline'
        || savedRun?.reason === 'stats_toolkit_unavailable'
        || savedRun?.status === 'unavailable';
    const isStale = Boolean(savedRun?.stale || freshness?.stale || freshness?.has_changed_sources);
    const hasRemovedSource = Boolean(freshness?.has_removed_sources);
    const hasRevokedSource = Boolean(freshness?.has_inaccessible_sources);
    const isRunningOrQueued = savedRun?.status === 'queued' || savedRun?.status === 'running';

    const occupancyRows = useMemo(() => buildNormalizedOccupancyRows(savedRun), [savedRun]);
    const groupNames = useMemo(
        () => (savedRun?.result?.groups ?? []).map((g) => g.group),
        [savedRun],
    );

    const observations = useMemo<PopulationObservationRow[]>(() => {
        if (Array.isArray(savedRun?.result?.observations) && savedRun.result.observations.length > 0) {
            return savedRun.result.observations;
        }
        if (Array.isArray(savedRun?.result?.members) && savedRun.result.members.length > 0) {
            return savedRun.result.members;
        }
        if (Array.isArray(previewResult?.preview_rows) && previewResult.preview_rows.length > 0) {
            return previewResult.preview_rows;
        }
        return [];
    }, [savedRun, previewResult]);

    const maxTimeGap = useMemo(() => {
        const est = savedRun?.result?.definition_snapshot?.estimate ?? savedRun?.params?.estimate;
        if (est && typeof est === 'object' && typeof (est as Record<string, unknown>).max_time_gap === 'number') {
            return (est as Record<string, unknown>).max_time_gap as number;
        }
        return null;
    }, [savedRun]);

    const replicaTraces = useMemo(
        () => buildReplicaTraces(observations, maxTimeGap),
        [observations, maxTimeGap],
    );

    // Keep selectedState & focusedObservationId sensibly initialized when data loads.
    useEffect(() => {
        if (occupancyRows.length > 0 && (!selectedState || !occupancyRows.some((r) => r.key === selectedState))) {
            setSelectedState(occupancyRows[0].key);
        }
    }, [occupancyRows, selectedState]);

    useEffect(() => {
        if (observations.length > 0 && (!focusedObservationId || !observations.some((o) => o.observation_id === focusedObservationId))) {
            setFocusedObservationId(observations[0].observation_id);
        }
    }, [observations, focusedObservationId]);

    const handleSelectState = useCallback((stateKey: string) => {
        setSelectedState(stateKey);
        const matching = observations.find((o) => (o.state ?? 'Unknown') === stateKey);
        if (matching) setFocusedObservationId(matching.observation_id);
    }, [observations]);

    const handleFocusObservation = useCallback((obs: PopulationObservationRow) => {
        setFocusedObservationId(obs.observation_id);
    }, []);

    const savedDefinition = (savedRun?.result?.definition_snapshot?.definition ?? savedRun?.params?.definition) as Record<string, unknown> | undefined;
    const savedObservable = savedDefinition?.observable as Record<string, unknown> | undefined;
    const savedUnit = typeof savedObservable?.unit === 'string' ? savedObservable.unit : draft.unit;

    const representativeObservation = useMemo(
        () => observations.find((o) => o.is_representative) ?? null,
        [observations],
    );

    const inspectedObservation = useMemo<InspectedObservation | null>(() => {
        const obs = observations.find((o) => o.observation_id === focusedObservationId) ?? observations[0] ?? null;
        if (!obs) return null;
        const defaultAtoms: PopulationAtomMapping[] = Array.isArray(savedObservable?.sites)
            ? (savedObservable.sites as Array<Record<string, unknown>>).map((s) => ({
                chain: typeof s.chain === 'string' ? s.chain : undefined,
                resname: typeof s.resname === 'string' ? s.resname : undefined,
                resseq: (typeof s.resseq === 'number' || typeof s.resseq === 'string') ? s.resseq : undefined,
                atom_name: typeof s.atom_name === 'string' ? s.atom_name : (typeof s.atom === 'string' ? s.atom : undefined),
                label: typeof s.label === 'string' ? s.label : undefined,
            }))
            : [];
        const timeUnit = obs.time_unit ?? 'ns';
        const coordLabel = obs.time !== null
            ? `${obs.replica_id ? `${obs.replica_id} · ` : ''}${obs.time} ${timeUnit}`
            : obs.observation_id;
        const prepSrc = (savedRun?.result?.preparation_vs_production?.sources ?? [])
            .find((p) => p.source_id === obs.source_id || p.group === obs.group);
        return {
            observationId: obs.observation_id,
            sourceId: obs.source_id,
            sourceLabel: obs.source_label || obs.group || obs.source_id,
            group: obs.group,
            basis: obs.basis || savedRun?.result?.sampling_basis || 'independent',
            coordLabel,
            value: obs.value,
            unit: obs.unit ?? savedUnit ?? null,
            state: obs.state ?? 'Unknown',
            eligible: !obs.exclusion_reason && (obs.state ?? 'Unknown') !== (draft.unknownLabel || 'Unknown'),
            exclusionReason: obs.exclusion_reason,
            replicaId: obs.replica_id,
            segmentId: obs.segment_id ?? null,
            time: obs.time,
            timeUnit: obs.time_unit ?? null,
            modelNumber: obs.model_number,
            candidateRef: obs.candidate_ref,
            isRepresentative: Boolean(obs.is_representative),
            representativeId: representativeObservation?.observation_id ?? null,
            prepDisplacement: obs.prep_displacement ?? prepSrc?.post_prep_displacement ?? null,
            fitScope: prepSrc?.fit_scope
                ?? (typeof savedObservable?.fit_selection === 'string' ? savedObservable.fit_selection : null),
            resolvedAtoms: Array.isArray(obs.resolved_atoms) && obs.resolved_atoms.length > 0
                ? obs.resolved_atoms
                : defaultAtoms,
            fitAtoms: Array.isArray(obs.fit_atoms) ? obs.fit_atoms : [],
            structureUrl: obs.structure_url ?? null,
            structureFormat: obs.structure_format === 'cif' ? 'cif' : 'pdb',
        };
    }, [observations, focusedObservationId, savedObservable, savedRun, savedUnit, draft.unknownLabel, representativeObservation]);

    const frameVsTimeSummary = useMemo(() => {
        const row = occupancyRows.find((r) => r.key === selectedState) ?? occupancyRows.find((r) => !r.isUnknown);
        if (!row) return null;
        const pt = row.groups.find((g) => g.frameFraction !== null || g.timeFraction !== null || g.equalReplicaFraction !== null);
        if (!pt) return null;
        return {
            state: row.label,
            frameFraction: pt.frameFraction,
            timeFraction: pt.timeFraction,
            equalReplicaFraction: pt.equalReplicaFraction,
            pooledTimeFraction: pt.pooledTimeFraction,
        };
    }, [occupancyRows, selectedState]);

    const effectiveSources = useMemo<PopulationSourceInput[]>(() => {
        const runSources = savedRun?.params?.sources;
        if (Array.isArray(runSources) && runSources.length > 0) {
            return runSources as PopulationSourceInput[];
        }
        return buildDefaultSourcesFromContext(jobId, activeJob, selectedDesignIds, selectedNativeSources);
    }, [savedRun, jobId, activeJob, selectedDesignIds, selectedNativeSources]);

    const handleRevertDraft = useCallback(() => {
        setDraft(createDraftFromRun(savedRun));
        setValidationError(null);
        setStatusNotice(savedRun?.run_id ? `Draft reverted. Saved run ${savedRun.run_id} unchanged.` : 'Draft reverted.');
    }, [savedRun]);

    const handleValidateDraft = useCallback(async () => {
        setValidating(true);
        setValidationError(null);
        try {
            const def = draftToDefinitionSpec(draft);
            const res = await validatePopulationDefinition(def, false);
            setValidationResult(res);
            setStatusNotice(`Definition validated (digest ${res.definition_digest.slice(0, 10)}).`);
        } catch (err) {
            setValidationError(formatErrorMessage(err, 'Definition validation failed.'));
        } finally {
            setValidating(false);
        }
    }, [draft]);

    const handlePreviewDraft = useCallback(async () => {
        if (effectiveSources.length === 0) {
            setValidationError('Select at least one source before previewing coverage.');
            return;
        }
        setPreviewing(true);
        setValidationError(null);
        setSensitivityError(null);
        try {
            const draftDef = draftToDefinitionSpec(draft);
            const hasSavedDef = Boolean(savedDefinition && Object.keys(savedDefinition).length > 0);
            const res = await previewPopulationDefinition({
                sources: effectiveSources,
                definition: hasSavedDef ? savedDefinition! : draftDef,
                alternate_definition: hasSavedDef ? draftDef : undefined,
                preview_limit: 100,
            });
            setPreviewResult(res);
            if (res.sensitivity) {
                setSensitivityPreview(res.sensitivity);
            }
            setStatusNotice(`Coverage preview updated (${res.row_count} observations inspected; no run submitted).`);
        } catch (err) {
            const msg = formatErrorMessage(err, 'Coverage preview failed.');
            setValidationError(msg);
            setSensitivityError(msg);
        } finally {
            setPreviewing(false);
        }
    }, [draft, effectiveSources, savedDefinition]);

    const handleComputeNewRun = useCallback(async () => {
        if (toolkitOffline) return;
        const seq = ++requestSeqRef.current;
        setSubmitting(true);
        setValidationError(null);
        try {
            const def = draftToDefinitionSpec(draft);
            const baseEstimate = (savedRun?.params?.estimate as Record<string, unknown> | undefined) ?? {};
            const baseInterval = (savedRun?.params?.interval as Record<string, unknown> | undefined) ?? { coverage: 0.95 };
            const baseContrasts = Array.isArray(savedRun?.params?.contrasts)
                ? (savedRun.params.contrasts as Array<{ left: string; right: string; label?: string; state?: string }>)
                : [];
            const created = await submitPopulationAnalysis({
                sources: effectiveSources,
                definition: def,
                estimate: baseEstimate,
                interval: baseInterval,
                contrasts: baseContrasts,
                force_refresh: false,
            });
            if (seq !== requestSeqRef.current) return;
            setSavedRun(created);
            setDraft(createDraftFromRun(created));
            setSubView('comparison');
            if (created.run_id) {
                onSelectRunId?.(created.run_id);
                setStatusNotice(`Computed population run ${created.run_id} (${created.status}).`);
            }
        } catch (err) {
            if (seq !== requestSeqRef.current) return;
            const denied = extractSourceAccessDenied(err);
            if (denied) {
                setAccessDenied(denied);
            } else {
                setValidationError(formatErrorMessage(err, 'Failed to submit population analysis.'));
            }
        } finally {
            if (seq === requestSeqRef.current) setSubmitting(false);
        }
    }, [draft, effectiveSources, savedRun, toolkitOffline, onSelectRunId]);

    const handleCancelRun = useCallback(async () => {
        if (!savedRun?.run_id) return;
        setCancelling(true);
        try {
            const cancelled = await cancelPopulationAnalysisRun(savedRun.run_id);
            setSavedRun(cancelled);
            setStatusNotice(`Run ${savedRun.run_id} cancelled.`);
        } catch (err) {
            setStatusNotice(formatErrorMessage(err, 'Unable to cancel run.'));
        } finally {
            setCancelling(false);
        }
    }, [savedRun]);

    const handleExport = useCallback(async (format: 'csv' | 'json') => {
        if (!savedRun?.run_id) return;
        try {
            const exported = await exportPopulationAnalysisRun(savedRun.run_id, format);
            if (typeof window !== 'undefined' && typeof URL.createObjectURL === 'function') {
                const blob = new Blob([exported.content], { type: exported.mediaType });
                const url = URL.createObjectURL(blob);
                const anchor = document.createElement('a');
                anchor.href = url;
                anchor.download = exported.filename;
                anchor.click();
                URL.revokeObjectURL(url);
            }
            setStatusNotice(`Exported saved run ${savedRun.run_id} (${format.toUpperCase()}; draft changes excluded).`);
        } catch (err) {
            setStatusNotice(formatErrorMessage(err, `Failed to export ${format.toUpperCase()}.`));
        }
    }, [savedRun]);

    const handleSyncSiteFromInspector = useCallback((siteIndex: number) => {
        const badge = inspectedObservation?.resolvedAtoms[siteIndex] ?? inspectedObservation?.resolvedAtoms[0];
        if (!badge) return;
        setDraft((prev) => {
            const nextSites = [...prev.sites];
            while (nextSites.length <= siteIndex) nextSites.push({ chain: 'A', resseq: siteIndex + 1, atom_name: 'CA' });
            nextSites[siteIndex] = {
                chain: badge.chain,
                resseq: typeof badge.resseq === 'number' ? badge.resseq : undefined,
                resname: badge.resname,
                atom_name: badge.atom_name ?? badge.atom,
                label: badge.label,
            };
            return { ...prev, sites: nextSites, dirty: true };
        });
    }, [inspectedObservation]);

    const sensitivityComparisons = useMemo<PopulationSensitivityComparison[]>(() => {
        const out: PopulationSensitivityComparison[] = [];
        if (sensitivityPreview) out.push(sensitivityPreview);
        if (savedRun?.result?.sensitivity) out.push(savedRun.result.sensitivity);
        if (Array.isArray(savedRun?.result?.sensitivity_comparisons)) {
            out.push(...savedRun.result.sensitivity_comparisons);
        }
        return out;
    }, [sensitivityPreview, savedRun]);

    const prepVsProdSources = useMemo(() => (
        savedRun?.result?.preparation_vs_production?.sources
        ?? innerSummary?.preparation_vs_production?.sources
        ?? previewResult?.preparation_vs_production?.sources
        ?? []
    ), [savedRun, innerSummary, previewResult]);

    const lineageChain = useMemo(() => (
        savedRun?.result?.lineage_chain
        ?? prepVsProdSources.find((s) => Array.isArray(s.lineage_chain) && s.lineage_chain.length > 0)?.lineage_chain
        ?? []
    ), [savedRun, prepVsProdSources]);

    const statsRunId = typeof savedRun?.stats_run?.run_id === 'string'
        ? savedRun.stats_run.run_id
        : typeof innerSummary?.stats_run?.run_id === 'string'
            ? String(innerSummary.stats_run.run_id)
            : null;
    const statsHref = statsRunId ? buildStatsToolkitRunHref(statsRunId) : null;
    const sourceEntries: PopulationSourceFreshnessEntry[] = freshness?.sources ?? [];
    const totalSelected = savedRun?.result?.reconciliation?.selected_unique_count
        ?? savedRun?.result?.selected_unique_count
        ?? innerSummary?.row_count
        ?? 0;
    const totalEligible = savedRun?.result?.reconciliation?.eligible_count
        ?? savedRun?.result?.eligible_count
        ?? innerSummary?.eligible_count
        ?? 0;
    const totalExcluded = savedRun?.result?.reconciliation?.excluded_count
        ?? savedRun?.result?.excluded_count
        ?? innerSummary?.excluded_count
        ?? 0;

    const savedRuleSummaryChips = useMemo(() => {
        const rules = Array.isArray(savedDefinition?.state_rules) ? savedDefinition.state_rules : [];
        return rules.slice(0, 3).map((r) => {
            const rec = r as { label?: string; lower?: number | null; upper?: number | null; lower_inclusive?: boolean; upper_inclusive?: boolean; kind?: 'interval' | 'periodic_interval' | 'equals' | 'in_set' | 'boolean'; equals?: string | number | boolean; values?: Array<string | number | boolean> };
            return `${rec.label ?? 'State'}: ${formatRuleExpression({ label: rec.label ?? 'State', ...rec }, savedUnit)}`;
        });
    }, [savedDefinition, savedUnit]);

    const safeReturnHref = returnTo ? mountedApplicationPath(returnTo) : null;

    return (
        <div
            className="w-full space-y-3 pb-6"
            data-testid="populations-workbench"
        >
            {/* Top context strip */}
            <div className={`flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5 ${BMS_PANEL_SURFACE}`}>
                <div className="flex flex-wrap items-center gap-2">
                    <h2 className="text-sm font-bold text-[var(--text-primary)]">Populations Workbench</h2>
                    {savedRun?.run_id ? (
                        <span
                            data-testid="saved-run-badge"
                            className="rounded-full border px-2 py-0.5 font-mono text-[11px] font-semibold"
                            style={isStale || toolkitOffline ? {
                                borderColor: 'color-mix(in srgb, var(--warning) 50%, var(--border-primary))',
                                backgroundColor: 'color-mix(in srgb, var(--warning) 14%, transparent)',
                                color: 'var(--warning)',
                            } : {
                                borderColor: 'color-mix(in srgb, var(--success) 48%, var(--border-primary))',
                                backgroundColor: 'color-mix(in srgb, var(--success) 12%, transparent)',
                                color: 'var(--success)',
                            }}
                        >
                            Saved: {savedRun.run_id}
                        </span>
                    ) : (
                        <span className="rounded-full border px-2 py-0.5 text-[11px] text-[var(--text-muted)]" style={themedMutedInsetStyle}>
                            No saved run loaded
                        </span>
                    )}
                    {statsRunId && (
                        <span className="font-mono text-[11px] text-[var(--text-muted)]">
                            Toolkit {statsRunId}
                        </span>
                    )}
                    {savedRun?.status && savedRun.status !== 'completed' && (
                        <span
                            data-testid="run-status-pill"
                            className="rounded-full border px-2 py-0.5 text-[10.5px] font-semibold uppercase"
                            style={themedInsetStyle}
                        >
                            {savedRun.status}
                        </span>
                    )}
                </div>

                <div className="flex flex-wrap items-center gap-1.5">
                    <button
                        type="button"
                        data-testid="btn-toggle-sources-rail"
                        aria-expanded={sourcesRailOpen}
                        onClick={() => setSourcesRailOpen((open) => !open)}
                        className={`px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] ${BMS_CONTROL}`}
                    >
                        {sourcesRailOpen ? 'Hide' : 'Sources & Scope'} ({sourceEntries.length || effectiveSources.length})
                    </button>
                    <button
                        type="button"
                        data-testid="btn-toggle-mobile-inspector"
                        aria-expanded={mobileInspectorOpen}
                        onClick={() => setMobileInspectorOpen((open) => !open)}
                        className={`px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] lg:hidden ${BMS_CONTROL}`}
                    >
                        {mobileInspectorOpen ? 'Hide Inspector' : 'Structure Inspector'}
                    </button>
                    <button
                        type="button"
                        data-testid="btn-edit-definition"
                        aria-pressed={subView === 'editor'}
                        onClick={() => setSubView((cur) => (cur === 'editor' ? 'comparison' : 'editor'))}
                        className="rounded-lg border px-2.5 py-1 text-xs font-semibold transition-colors"
                        style={subView === 'editor' ? themedSelectedStyle('var(--accent-primary)') : themedInsetStyle}
                    >
                        Edit definition
                    </button>
                    {statsHref && (
                        <a
                            href={statsHref}
                            data-testid="link-open-in-stats"
                            className={`px-2.5 py-1 text-xs font-medium text-[var(--link)] hover:underline ${BMS_CONTROL}`}
                        >
                            Open in /stats ↗
                        </a>
                    )}
                    {savedRun?.run_id && (
                        <>
                            <button
                                type="button"
                                data-testid="btn-export-csv"
                                onClick={() => { void handleExport('csv'); }}
                                className={`px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] ${BMS_CONTROL}`}
                                title={draft.dirty ? `Exports saved run ${savedRun.run_id} (excludes dirty draft)` : `Export ${savedRun.run_id} CSV`}
                            >
                                Export CSV ↓
                            </button>
                            <a
                                href={buildPopulationExportUrl(savedRun.run_id, 'json')}
                                data-testid="link-export-json"
                                onClick={(e) => {
                                    e.preventDefault();
                                    void handleExport('json');
                                }}
                                className={`px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] ${BMS_CONTROL}`}
                                title={draft.dirty ? `Exports saved run ${savedRun.run_id} JSON (excludes dirty draft)` : `Export ${savedRun.run_id} JSON`}
                            >
                                Export JSON ↓
                            </a>
                        </>
                    )}
                    {isRunningOrQueued && savedRun?.run_id && (
                        <button
                            type="button"
                            data-testid="btn-cancel-run"
                            onClick={() => { void handleCancelRun(); }}
                            disabled={cancelling}
                            className="rounded-lg border px-2.5 py-1 text-xs font-semibold"
                            style={{
                                borderColor: 'color-mix(in srgb, var(--error) 50%, var(--border-primary))',
                                backgroundColor: 'color-mix(in srgb, var(--error) 12%, transparent)',
                                color: 'var(--error)',
                            }}
                        >
                            {cancelling ? 'Cancelling…' : 'Cancel run'}
                        </button>
                    )}
                    {safeReturnHref && (
                        <a
                            href={safeReturnHref}
                            data-testid="link-return-parent"
                            className="px-2 py-1 text-xs font-medium text-[var(--link)] hover:underline"
                        >
                            ← Return to parent
                        </a>
                    )}
                    {onExitPopulations && (
                        <button
                            type="button"
                            data-testid="btn-exit-populations"
                            onClick={onExitPopulations}
                            className={`px-2.5 py-1 text-xs font-medium text-[var(--text-secondary)] ${BMS_CONTROL}`}
                        >
                            Back to Results
                        </button>
                    )}
                </div>
            </div>

            {/* Non-destructive Draft Banner */}
            {draft.dirty && (
                <div
                    role="status"
                    data-testid="populations-draft-banner"
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3.5 py-2 text-xs"
                    style={{
                        borderColor: 'color-mix(in srgb, var(--warning) 52%, var(--border-primary))',
                        backgroundColor: 'color-mix(in srgb, var(--warning) 12%, var(--bg-secondary))',
                        color: 'var(--text-primary)',
                    }}
                >
                    <div>
                        <strong style={{ color: 'var(--warning)' }}>Changed draft</strong>
                        {' · '}
                        {savedRun?.run_id
                            ? <>Saved run <code className="font-mono">{savedRun.run_id}</code> remains displayed below. Editing cutoffs or geometry never overwrites saved results.</>
                            : 'Draft definition has unsaved edits. Click Compute new run to execute via Stats Toolkit.'}
                    </div>
                    <div className="flex items-center gap-2">
                        <button
                            type="button"
                            data-testid="btn-revert-draft"
                            onClick={handleRevertDraft}
                            className={`px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] ${BMS_CONTROL}`}
                        >
                            Revert
                        </button>
                        <button
                            type="button"
                            data-testid="btn-banner-compute-new-run"
                            onClick={() => { void handleComputeNewRun(); }}
                            disabled={submitting || toolkitOffline}
                            className="rounded-lg border px-3 py-1 text-xs font-semibold disabled:opacity-50"
                            style={themedSelectedStyle('var(--accent-primary)')}
                        >
                            {submitting ? 'Submitting…' : 'Compute new run'}
                        </button>
                    </div>
                </div>
            )}

            {/* Degraded States Banners: Stale, Removed-Retained, Access Revoked, Offline Toolkit */}
            {(isStale || hasRemovedSource || hasRevokedSource || toolkitOffline) && (
                <div
                    role="status"
                    data-testid="populations-degraded-banner"
                    className="flex flex-wrap items-center justify-between gap-2 rounded-xl border px-3.5 py-2.5 text-xs"
                    style={{
                        borderColor: 'color-mix(in srgb, var(--error) 48%, var(--border-primary))',
                        backgroundColor: 'color-mix(in srgb, var(--error) 10%, var(--bg-secondary))',
                        color: 'var(--text-primary)',
                    }}
                >
                    <div className="space-y-0.5">
                        <div className="flex flex-wrap items-center gap-1.5 font-semibold">
                            {isStale && <span style={{ color: 'var(--warning)' }}>Stale snapshot</span>}
                            {hasRemovedSource && <span style={{ color: 'var(--warning)' }}>Removed original (retained snapshot)</span>}
                            {hasRevokedSource && <span style={{ color: 'var(--error)' }}>Access revoked on cohort</span>}
                            {toolkitOffline && <span style={{ color: 'var(--error)' }}>Stats Toolkit offline</span>}
                        </div>
                        <div className="text-[11px] text-[var(--text-secondary)]">
                            Saved run {savedRun?.run_id ?? ''} remains readable and exportable (zero writes on GET).
                            {toolkitOffline ? ' Recompute is paused until Stats Toolkit returns online.' : ''}
                        </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                        {isStale && (
                            <span
                                className="rounded-full border px-2 py-0.5 text-[10.5px] font-semibold"
                                style={{
                                    borderColor: 'color-mix(in srgb, var(--warning) 50%, var(--border-primary))',
                                    backgroundColor: 'color-mix(in srgb, var(--warning) 14%, transparent)',
                                    color: 'var(--warning)',
                                }}
                            >
                                Stale
                            </span>
                        )}
                        {toolkitOffline && (
                            <span
                                className="rounded-full border px-2 py-0.5 text-[10.5px] font-semibold"
                                style={{
                                    borderColor: 'color-mix(in srgb, var(--error) 50%, var(--border-primary))',
                                    backgroundColor: 'color-mix(in srgb, var(--error) 14%, transparent)',
                                    color: 'var(--error)',
                                }}
                            >
                                Toolkit Offline
                            </span>
                        )}
                        <button
                            type="button"
                            data-testid="btn-recompute-stale"
                            disabled={toolkitOffline || submitting}
                            onClick={() => { void handleComputeNewRun(); }}
                            className={`px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] disabled:opacity-50 ${BMS_CONTROL}`}
                        >
                            {toolkitOffline ? 'Recompute paused' : 'Recompute new run'}
                        </button>
                    </div>
                </div>
            )}

            {accessDenied && (
                <div
                    role="alert"
                    data-testid="populations-access-denied-banner"
                    className="rounded-xl border px-3.5 py-3 text-xs"
                    style={{
                        borderColor: 'color-mix(in srgb, var(--error) 52%, var(--border-primary))',
                        backgroundColor: 'color-mix(in srgb, var(--error) 12%, var(--bg-secondary))',
                        color: 'var(--text-primary)',
                    }}
                >
                    <div className="font-bold" style={{ color: 'var(--error)' }}>
                        Source access denied (403) — restricted aggregates and artifact links withheld
                    </div>
                    <p className="mt-1 text-[var(--text-secondary)]">{accessDenied.detail}</p>
                    {accessDenied.inaccessible_sources.length > 0 && (
                        <ul className="mt-1 list-disc pl-4 font-mono text-[11px] text-[var(--text-secondary)]">
                            {accessDenied.inaccessible_sources.map((src, i) => (
                                <li key={i}>
                                    {String(src.source_kind ?? 'source')}:{String(src.source_id ?? 'unknown')} ({String(src.status ?? 'access_revoked')})
                                </li>
                            ))}
                        </ul>
                    )}
                </div>
            )}

            {loadError && (
                <div
                    role="alert"
                    className="rounded-xl border px-3.5 py-2.5 text-xs"
                    style={{
                        borderColor: 'color-mix(in srgb, var(--error) 50%, var(--border-primary))',
                        backgroundColor: 'color-mix(in srgb, var(--error) 12%, var(--bg-secondary))',
                        color: 'var(--error)',
                    }}
                >
                    {loadError}
                </div>
            )}

            {statusNotice && (
                <div
                    role="status"
                    data-testid="populations-status-notice"
                    className="flex items-center justify-between gap-2 rounded-xl border px-3 py-2 text-xs text-[var(--text-primary)]"
                    style={themedInsetStyle}
                >
                    <span>{statusNotice}</span>
                    <button
                        type="button"
                        onClick={() => setStatusNotice(null)}
                        className="text-[11px] text-[var(--text-muted)] hover:underline"
                    >
                        Dismiss
                    </button>
                </div>
            )}

            {/* Main Responsive Workbench Layout (Plot first on narrow screens; 3 columns when Sources expanded) */}
            <div
                className={`grid grid-cols-1 gap-3 items-start ${sourcesRailOpen
                    ? 'lg:grid-cols-[260px_minmax(0,1fr)_308px]'
                    : 'lg:grid-cols-[minmax(0,1fr)_316px]'}`}
            >
                {/* Left Collapsible Sources & Scope Rail (collapsed by default) */}
                {sourcesRailOpen && (
                    <aside
                        aria-label="Sources and Scope"
                        data-testid="populations-sources-rail"
                        className={`order-2 p-3 lg:order-1 ${BMS_PANEL_SURFACE}`}
                    >
                        <div className="mb-2 flex items-center justify-between gap-2">
                            <h2 className="text-sm font-bold text-[var(--text-primary)]">Sources &amp; Scope</h2>
                            <span className="text-[10.5px] text-[var(--text-muted)]">Groups collapsed by default</span>
                        </div>

                        <div className="mb-2.5 grid grid-cols-3 gap-1.5 rounded-lg border p-2 text-center text-[11px] tabular-nums" style={themedInsetStyle}>
                            <div>
                                <div className="text-sm font-bold text-[var(--text-primary)]">{totalSelected}</div>
                                <div className="text-[10px] text-[var(--text-muted)]">Selected</div>
                            </div>
                            <div>
                                <div className="text-sm font-bold text-[var(--success)]">{totalEligible}</div>
                                <div className="text-[10px] text-[var(--text-muted)]">Eligible</div>
                            </div>
                            <div>
                                <div className="text-sm font-bold text-[var(--warning)]">{totalExcluded}</div>
                                <div className="text-[10px] text-[var(--text-muted)]">Excluded</div>
                            </div>
                        </div>

                        <div className="space-y-2">
                            {sourceEntries.length > 0 ? sourceEntries.map((src, idx) => {
                                const srcStale = Boolean(src.stale || src.state === 'stale');
                                const srcRemoved = Boolean(src.removed || src.state === 'removed_retained');
                                const srcRevoked = src.accessible === false || src.state === 'access_revoked';
                                const badgeText = srcRevoked
                                    ? 'Access revoked'
                                    : srcRemoved
                                        ? 'Removed (retained)'
                                        : srcStale
                                            ? 'Stale'
                                            : src.unknown_revision
                                                ? 'Unknown rev'
                                                : 'Current';
                                const badgeColor = srcRevoked
                                    ? 'var(--error)'
                                    : srcStale || srcRemoved
                                        ? 'var(--warning)'
                                        : 'var(--success)';
                                return (
                                    <details
                                        key={`${src.source_kind}:${src.source_id}:${idx}`}
                                        data-testid={`source-group-${src.source_id}`}
                                        className="overflow-hidden rounded-lg border"
                                        style={{
                                            borderColor: srcRevoked
                                                ? 'color-mix(in srgb, var(--error) 48%, var(--border-primary))'
                                                : srcStale
                                                    ? 'color-mix(in srgb, var(--warning) 48%, var(--border-primary))'
                                                    : 'var(--border-primary)',
                                            backgroundColor: 'var(--bg-primary)',
                                        }}
                                    >
                                        <summary className="flex cursor-pointer items-center justify-between gap-2 px-2.5 py-2 text-xs font-semibold text-[var(--text-primary)]">
                                            <span className="truncate">{src.group || src.label || src.source_id}</span>
                                            <span
                                                className="shrink-0 rounded-full border px-1.5 py-0.5 text-[9.5px] font-semibold"
                                                style={{
                                                    borderColor: `color-mix(in srgb, ${badgeColor} 48%, var(--border-primary))`,
                                                    backgroundColor: `color-mix(in srgb, ${badgeColor} 12%, transparent)`,
                                                    color: badgeColor,
                                                }}
                                            >
                                                {badgeText}
                                            </span>
                                        </summary>
                                        <div className="space-y-1 border-t border-[var(--border-primary)] px-2.5 py-2 text-[11px]">
                                            <div className="flex justify-between gap-2">
                                                <span className="text-[var(--text-muted)]">Source ID</span>
                                                <span className="truncate font-mono text-[var(--text-primary)]">{src.source_id}</span>
                                            </div>
                                            <div className="flex justify-between gap-2">
                                                <span className="text-[var(--text-muted)]">Kind / Role</span>
                                                <span className="text-[var(--text-secondary)]">{src.source_kind}{src.role ? ` · ${src.role}` : ''}</span>
                                            </div>
                                            {(src.saved_revision || src.revision) && (
                                                <div className="flex justify-between gap-2">
                                                    <span className="text-[var(--text-muted)]">Saved rev</span>
                                                    <span className="font-mono text-[var(--text-secondary)]">{src.saved_revision ?? src.revision}</span>
                                                </div>
                                            )}
                                            {src.detail && (
                                                <div className="text-[10.5px] text-[var(--text-muted)]">{src.detail}</div>
                                            )}
                                            {srcRevoked && (
                                                <div className="text-[10.5px]" style={{ color: 'var(--error)' }}>
                                                    Live artifact link withheld. Retained authorized summary remains labelled.
                                                </div>
                                            )}
                                        </div>
                                    </details>
                                );
                            }) : effectiveSources.map((src, idx) => (
                                <details
                                    key={`${src.source_id ?? idx}`}
                                    className="overflow-hidden rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)]"
                                >
                                    <summary className="flex cursor-pointer items-center justify-between gap-2 px-2.5 py-2 text-xs font-semibold text-[var(--text-primary)]">
                                        <span className="truncate">{src.group || src.label || src.source_id || `Source ${idx + 1}`}</span>
                                        <span className="text-[10px] text-[var(--text-muted)]">{src.source_kind ?? 'source'}</span>
                                    </summary>
                                    <div className="border-t border-[var(--border-primary)] px-2.5 py-2 text-[11px] text-[var(--text-secondary)]">
                                        Role: {src.role ?? 'comparison_group'} · Basis: {src.sampling_basis ?? 'declared on compute'}
                                    </div>
                                </details>
                            ))}
                        </div>

                        <details className="mt-2.5 rounded-lg border px-2.5 py-1.5 text-[11px] text-[var(--text-secondary)]" style={themedMutedInsetStyle}>
                            <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">
                                Denominator &amp; exclusion rules
                            </summary>
                            <p className="mt-1 leading-relaxed">
                                Selected = Eligible + Excluded. Independent draws and trajectory durations are never silently pooled.
                                Other = measured residual outside named rules; Unknown = not evaluable and excluded from the eligible denominator.
                            </p>
                        </details>
                    </aside>
                )}

                {/* Center Comparison Canvas (always first on narrow mobile viewports) */}
                <main className={`order-1 min-w-0 p-3.5 ${sourcesRailOpen ? 'lg:order-2' : 'lg:order-1'} ${BMS_PANEL_SURFACE}`}>
                    {/* Definition chips & 4-subview segmented switcher */}
                    <div className="mb-3 flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-primary)] pb-2.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                            <span
                                className="rounded-full border px-2 py-0.5 text-[10.5px] font-semibold"
                                style={themedSelectedStyle('var(--accent-primary)')}
                            >
                                {draft.observableKind === 'geometry'
                                    ? `Geometry: ${draft.geometryMetric}`
                                    : `${draft.observableKind}: ${draft.fieldName}`}
                            </span>
                            {savedRuleSummaryChips.map((chip, idx) => (
                                <span key={idx} className="rounded-full border px-2 py-0.5 text-[10.5px] text-[var(--text-secondary)]" style={themedInsetStyle}>
                                    {chip}
                                </span>
                            ))}
                        </div>

                        <div
                            role="tablist"
                            aria-label="Populations views"
                            className={`inline-flex flex-wrap items-center gap-1 p-1 ${BMS_CONTROL_GROUP}`}
                        >
                            {([
                                ['comparison', 'Saved Comparison'],
                                ['editor', 'Definition Editor'],
                                ['sensitivity', 'Sensitivity'],
                                ['lineage', 'Lineage & Prep'],
                            ] as const).map(([key, label]) => (
                                <button
                                    key={key}
                                    type="button"
                                    role="tab"
                                    aria-selected={subView === key}
                                    data-testid={`subview-tab-${key}`}
                                    onClick={() => setSubView(key)}
                                    className="rounded-md border px-2.5 py-1 text-[11.5px] font-semibold transition-colors"
                                    style={subView === key
                                        ? themedSelectedStyle('var(--accent-primary)')
                                        : { borderColor: 'transparent', backgroundColor: 'transparent', color: 'var(--text-secondary)' }}
                                >
                                    {label}
                                </button>
                            ))}
                        </div>
                    </div>

                    {loadingRun ? (
                        <div role="status" className="py-12 text-center text-xs text-[var(--text-secondary)]">
                            Reading saved population run {populationRunId} (read-only)…
                        </div>
                    ) : !savedRun && !accessDenied ? (
                        <div className="space-y-3" data-testid="populations-cold-empty-state">
                            <div className="rounded-xl border p-4 text-xs text-[var(--text-secondary)]" style={themedInsetStyle}>
                                <div className="text-sm font-bold text-[var(--text-primary)]">
                                    No population run computed yet (zero automatic computation on open)
                                </div>
                                <p className="mt-1">
                                    Configure your observable, state rules, and explicit Other vs Unknown policy below, preview coverage,
                                    then click <strong>Compute new run</strong> to submit to Stats Toolkit.
                                </p>
                            </div>
                            <PopulationsDefinitionEditor
                                savedRunId={null}
                                draft={draft}
                                onChangeDraft={setDraft}
                                onRevertDraft={handleRevertDraft}
                                onValidateDraft={() => { void handleValidateDraft(); }}
                                onPreviewDraft={() => { void handlePreviewDraft(); }}
                                onComputeNewRun={() => { void handleComputeNewRun(); }}
                                validating={validating}
                                previewing={previewing}
                                submitting={submitting}
                                toolkitOffline={toolkitOffline}
                                validationResult={validationResult}
                                validationError={validationError}
                                previewResult={previewResult}
                                onSyncSiteFromInspector={handleSyncSiteFromInspector}
                            />
                        </div>
                    ) : (
                        <>
                            {subView === 'editor' && (
                                <PopulationsDefinitionEditor
                                    savedRunId={savedRun?.run_id ?? null}
                                    draft={draft}
                                    onChangeDraft={setDraft}
                                    onRevertDraft={handleRevertDraft}
                                    onValidateDraft={() => { void handleValidateDraft(); }}
                                    onPreviewDraft={() => { void handlePreviewDraft(); }}
                                    onComputeNewRun={() => { void handleComputeNewRun(); }}
                                    validating={validating}
                                    previewing={previewing}
                                    submitting={submitting}
                                    toolkitOffline={toolkitOffline}
                                    validationResult={validationResult}
                                    validationError={validationError}
                                    previewResult={previewResult}
                                    savedMappingDiagnostics={savedRun?.result?.mapping_diagnostics ?? innerSummary?.mapping_diagnostics ?? null}
                                    savedMeasurementDigest={typeof savedDefinition?.measurement_digest === 'string' ? savedDefinition.measurement_digest : null}
                                    onSyncSiteFromInspector={handleSyncSiteFromInspector}
                                />
                            )}

                            {subView === 'sensitivity' && (
                                <PopulationsSensitivityPanel
                                    savedRunId={savedRun?.run_id ?? null}
                                    comparisons={sensitivityComparisons}
                                    onRunAlternatePreview={() => { void handlePreviewDraft(); }}
                                    previewingAlternate={previewing}
                                    hasDraftAlternate={effectiveSources.length > 0}
                                    previewError={sensitivityError}
                                />
                            )}

                            {subView === 'lineage' && (
                                <PopulationsLineagePanel
                                    lineageChain={lineageChain}
                                    prepVsProdSources={prepVsProdSources}
                                    preparationFramesExcluded={savedRun?.result?.preparation_vs_production?.preparation_frames_excluded_from_production ?? 0}
                                    returnTo={returnTo}
                                    launchContextId={launchContextId}
                                    projectId={projectId}
                                    setupContextId={setupContextId}
                                />
                            )}

                            {/* Keep Saved Comparison visible below Editor & Sensitivity so saved answer is never overwritten */}
                            {subView !== 'lineage' && (
                                <>
                                    <OccupancyAndContrastCharts
                                        rows={occupancyRows}
                                        groupNames={groupNames}
                                        eventMode={String(savedRun?.result?.event_mode ?? innerSummary?.event_mode ?? draft.eventMode)}
                                        selectedState={selectedState}
                                        onSelectState={handleSelectState}
                                        swapContrast={swapContrast}
                                        onToggleSwapContrast={() => setSwapContrast((v) => !v)}
                                    />
                                    <DenominatorReconciliationTable
                                        reconciliation={savedRun?.result?.reconciliation ?? {
                                            selected_unique_count: totalSelected,
                                            eligible_count: totalEligible,
                                            excluded_count: totalExcluded,
                                        }}
                                        groups={savedRun?.result?.groups ?? []}
                                        samplingBasis={savedRun?.result?.sampling_basis ?? innerSummary?.sampling_basis ?? null}
                                        unitOfIndependence={savedRun?.result?.unit_of_independence ?? innerSummary?.unit_of_independence ?? null}
                                    />
                                </>
                            )}

                            <ReplicaTimeTraceAndMembers
                                traces={replicaTraces}
                                observations={observations}
                                selectedState={selectedState}
                                focusedObservationId={focusedObservationId}
                                onFocusObservation={handleFocusObservation}
                                frameVsTimeSummary={frameVsTimeSummary}
                                unit={savedUnit}
                            />
                        </>
                    )}
                </main>

                {/* Right Linked Structure Inspector Rail */}
                <div className={`order-3 ${mobileInspectorOpen ? 'block' : 'hidden lg:block'} ${sourcesRailOpen ? 'lg:order-3' : 'lg:order-2'}`}>
                    <PopulationsStructureInspector
                        observation={inspectedObservation}
                        returnTo={returnTo}
                        launchContextId={launchContextId}
                        projectId={projectId}
                        setupContextId={setupContextId}
                        onSelectSiteForEditor={subView === 'editor'
                            ? (siteLabel) => {
                                setDraft((prev) => {
                                    const nextSites = [...prev.sites];
                                    if (nextSites.length < 2) nextSites.push({ label: siteLabel });
                                    else nextSites[1] = { ...nextSites[1], label: siteLabel };
                                    return { ...prev, sites: nextSites, dirty: true };
                                });
                            }
                            : undefined}
                    />
                </div>
            </div>
        </div>
    );
}

export default PopulationsWorkbench;
