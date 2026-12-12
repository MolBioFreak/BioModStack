import { useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../lib/api';
import { mountedApplicationBase } from '../../lib/sourceResultReturn';
import { InlineStatsToolkitEmbed } from '../InlineStatsToolkitEmbed';
import {
    cmArtifactUrl,
    type CmArtifact,
    type CmBioEmu2ConvergenceRollout,
    type CmBioEmu2ConvergenceSummary,
    type CmBioEmu2PropagationCoordinates,
    type CmBioEmu2PropagationX0Source,
} from './conformationalMappingApi';
import {
    formatPropagationTimeNs,
    isBioEmu2PropagationCoordinate,
    type CmCandidate,
    type CmEnsemble,
} from './conformationalMappingSemantics';
import { BioEmu2RolloutRmsdPlot } from './BioEmu2EnsembleCharts';
import {
    findBioEmu2RolloutRmsdArtifact,
    formatRolloutLaneHumanLabel,
    formatX0SourceLabel,
    hasMultipleX0Sources,
    parseBioEmu2RolloutRmsdArtifact,
} from './bioemu2VisualHelpers';

export interface BioEmu2PropagationPanelProps {
    requestId?: string;
    ensemble: CmEnsemble;
    candidates: CmCandidate[];
    artifacts?: CmArtifact[];
    artifactUrl?: typeof cmArtifactUrl;
    selectedCandidateId: string;
    onSelectCandidate: (candidateId: string) => void;
    onJumpToViewer?: () => void;
    convergence: CmBioEmu2ConvergenceSummary | null;
    convergenceError?: string | null;
}

const shortHash = (value: string): string => (
    value.length > 20 ? `${value.slice(0, 12)}…${value.slice(-8)}` : value
);

const formatServerMetric = (value: number | null | undefined, digits = 3): string => {
    if (value == null || !Number.isFinite(value)) return '—';
    return Number(value.toFixed(digits)).toString();
};

interface RolloutLaneGroup {
    laneKey: string;
    x0Index: number;
    orderedSeed: number;
    sampleIndex: number;
    entries: Array<{
        candidate: CmCandidate;
        coord: CmBioEmu2PropagationCoordinates;
    }>;
}

export function BioEmu2PropagationPanel({
    requestId,
    ensemble,
    candidates,
    artifacts = [],
    artifactUrl = cmArtifactUrl,
    selectedCandidateId,
    onSelectCandidate,
    onJumpToViewer,
    convergence,
    convergenceError,
}: BioEmu2PropagationPanelProps) {
    const propagationEntries = useMemo(
        () => candidates.flatMap((candidate) => (
            isBioEmu2PropagationCoordinate(candidate.backend_coordinates)
                ? [{ candidate, coord: candidate.backend_coordinates as CmBioEmu2PropagationCoordinates }]
                : []
        )),
        [candidates],
    );

    const propagationMode = ensemble.propagation?.propagation_mode
        ?? propagationEntries[0]?.coord.propagation_mode
        ?? 'endpoints';
    const lagTimeNs = ensemble.propagation?.lag_time_ns
        ?? propagationEntries[0]?.coord.lag_time_ns
        ?? null;
    const rolloutSteps = ensemble.propagation?.rollout_steps
        ?? (propagationMode === 'endpoints' ? 1 : null);

    const x0Sources = useMemo<CmBioEmu2PropagationX0Source[]>(() => {
        if (ensemble.propagation?.x0_sources?.length) {
            return ensemble.propagation.x0_sources;
        }
        const seen = new Map<number, CmBioEmu2PropagationX0Source>();
        propagationEntries.forEach(({ coord }) => {
            if (!seen.has(coord.x0_index)) {
                seen.set(coord.x0_index, {
                    x0_index: coord.x0_index,
                    source_id: `x0_${coord.x0_index}`,
                    content_sha256: coord.x0_source_sha256,
                    x0_candidate_id: coord.x0_candidate_id,
                    x0_source_request_id: null,
                    label: null,
                });
            }
        });
        return Array.from(seen.values()).sort((a, b) => a.x0_index - b.x0_index);
    }, [ensemble.propagation?.x0_sources, propagationEntries]);

    const x0ByIndex = useMemo(
        () => new Map(x0Sources.map((source) => [source.x0_index, source])),
        [x0Sources],
    );

    const rolloutLanes = useMemo<RolloutLaneGroup[]>(() => {
        const groups = new Map<string, RolloutLaneGroup>();
        propagationEntries.forEach((entry) => {
            const { x0_index, ordered_seed, sample_index } = entry.coord;
            const laneKey = `${x0_index}:${ordered_seed}:${sample_index}`;
            let group = groups.get(laneKey);
            if (!group) {
                group = {
                    laneKey,
                    x0Index: x0_index,
                    orderedSeed: ordered_seed,
                    sampleIndex: sample_index,
                    entries: [],
                };
                groups.set(laneKey, group);
            }
            group.entries.push(entry);
        });
        return Array.from(groups.values()).map((group) => ({
            ...group,
            entries: [...group.entries].sort((a, b) => a.coord.step_index - b.coord.step_index),
        }));
    }, [propagationEntries]);

    const selectedEntry = propagationEntries.find(
        (entry) => entry.candidate.candidate_id === selectedCandidateId,
    ) ?? null;
    const activeLane = selectedEntry
        ? rolloutLanes.find((lane) => lane.laneKey === `${selectedEntry.coord.x0_index}:${selectedEntry.coord.ordered_seed}:${selectedEntry.coord.sample_index}`) ?? null
        : null;
    const activeStepPos = activeLane
        ? activeLane.entries.findIndex((entry) => entry.candidate.candidate_id === selectedCandidateId)
        : -1;
    const multiX0 = useMemo(() => hasMultipleX0Sources(candidates), [candidates]);
    const rolloutRmsdArtifact = useMemo(
        () => (
            propagationMode === 'rollout'
                ? findBioEmu2RolloutRmsdArtifact(artifacts, convergence?.source_rollout_rmsd_path)
                : null
        ),
        [artifacts, convergence?.source_rollout_rmsd_path, propagationMode],
    );
    const rolloutRmsdQuery = useQuery({
        queryKey: ['cm-bioemu2-rollout-rmsd', requestId, rolloutRmsdArtifact?.artifact_id, rolloutRmsdArtifact?.sha256],
        queryFn: async () => parseBioEmu2RolloutRmsdArtifact((await api.get(artifactUrl(requestId!, rolloutRmsdArtifact!.artifact_id))).data),
        enabled: propagationMode === 'rollout' && Boolean(requestId) && Boolean(rolloutRmsdArtifact),
        retry: false,
        staleTime: Infinity,
    });

    const convergenceEffectiveStatus = convergence
        ? (
            convergence.status === 'insufficient_frames'
            || (convergence.status === 'unavailable' && convergence.reason === 'insufficient_frames')
                ? 'insufficient_frames'
                : convergence.status
        )
        : null;
    const primaryConvergenceRunId = convergence?.status === 'available'
        ? (convergence.stats_run?.run_id || convergence.stats_runs[0]?.run_id || null)
        : null;

    const renderRolloutStatusBadge = (rollout: CmBioEmu2ConvergenceRollout, minimumFrames: number) => {
        if (rollout.status === 'insufficient_frames') {
            return (
                <span
                    data-cm-rollout-insufficient="true"
                    className="inline-block rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-200"
                >
                    Insufficient frames (&lt; {minimumFrames})
                </span>
            );
        }
        if (rollout.status === 'failed') {
            return (
                <span
                    data-cm-rollout-failed="true"
                    className="inline-block rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 text-[10px] font-medium text-rose-200"
                >
                    Failed{rollout.reason ? ` (${rollout.reason})` : ''}
                </span>
            );
        }
        if (rollout.converged === true) {
            return (
                <span
                    data-cm-rollout-converged="true"
                    className="inline-block rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-medium text-emerald-200"
                >
                    Converged
                </span>
            );
        }
        if (rollout.converged === false) {
            return (
                <span
                    data-cm-rollout-converged="false"
                    className="inline-block rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-medium text-amber-200"
                >
                    Not converged
                </span>
            );
        }
        return (
            <span
                data-cm-rollout-converged="indeterminate"
                className="inline-block rounded border border-slate-600 bg-slate-800/70 px-1.5 py-0.5 text-[10px] font-medium text-slate-300"
            >
                Indeterminate
            </span>
        );
    };

    return (
        <div className="space-y-4" data-cm-bioemu2-propagation-panel="true">
            {propagationEntries.length > 0 && (
                <section
                    className="rounded-2xl border border-indigo-500/30 bg-slate-900/75 p-4"
                    aria-label="BioEmu2 time-lagged propagation and rollouts"
                    data-cm-bioemu2-propagation={propagationMode}
                >
                    <div className="flex flex-wrap items-start justify-between gap-3 border-b border-slate-800 pb-3">
                        <div>
                            <div className="flex flex-wrap items-center gap-2">
                                <span className="rounded border border-indigo-400/40 bg-indigo-500/15 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-indigo-200">
                                    Time-lagged propagation
                                </span>
                                <span
                                    data-cm-propagation-mode={propagationMode}
                                    className="rounded border border-slate-700 bg-slate-950/60 px-2 py-0.5 text-[11px] font-medium text-slate-200"
                                >
                                    {propagationMode === 'rollout' ? 'Sequential rollout' : 'Endpoints'}
                                </span>
                                {lagTimeNs !== null && (
                                    <span
                                        data-cm-propagation-lag-ns={formatPropagationTimeNs(lagTimeNs)}
                                        className="rounded border border-slate-700 bg-slate-950/60 px-2 py-0.5 font-mono text-[11px] text-sky-200"
                                    >
                                        Δt = {formatPropagationTimeNs(lagTimeNs)} ns
                                    </span>
                                )}
                                {propagationMode === 'rollout' && rolloutSteps !== null && (
                                    <span className="rounded border border-slate-700 bg-slate-950/60 px-2 py-0.5 font-mono text-[11px] text-slate-300">
                                        {rolloutSteps} steps ({rolloutSteps + 1} frames / rollout)
                                    </span>
                                )}
                            </div>
                            <h2 className="mt-2 font-semibold text-white">
                                {propagationMode === 'rollout'
                                    ? 'BioEmu2 sequential rollout time-axis navigator'
                                    : 'BioEmu2 time-lagged endpoints navigator'}
                            </h2>
                            <p className="mt-1 text-xs text-slate-400">
                                Conformations are conditioned on verified starting structures (x0) at fixed lag time Δt rather than unordered equilibrium hypotheses.
                            </p>
                        </div>
                        {propagationMode === 'rollout' && activeLane && activeStepPos >= 0 && (
                            <div className="flex items-center gap-2">
                                <button
                                    type="button"
                                    data-cm-propagation-prev-step="true"
                                    disabled={activeStepPos <= 0}
                                    onClick={() => onSelectCandidate(activeLane.entries[activeStepPos - 1].candidate.candidate_id)}
                                    className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-200 hover:border-indigo-400 disabled:opacity-35"
                                >
                                    Previous step
                                </button>
                                <button
                                    type="button"
                                    data-cm-propagation-next-step="true"
                                    disabled={activeStepPos >= activeLane.entries.length - 1}
                                    onClick={() => onSelectCandidate(activeLane.entries[activeStepPos + 1].candidate.candidate_id)}
                                    className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-200 hover:border-indigo-400 disabled:opacity-35"
                                >
                                    Next step
                                </button>
                            </div>
                        )}
                    </div>

                    {x0Sources.length > 0 && (
                        <details
                            className="mt-3 rounded-xl border border-slate-800 bg-slate-950/40 px-3 py-2 text-xs"
                            data-cm-propagation-x0-sources="true"
                        >
                            <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2 text-slate-300">
                                <span className="font-medium text-slate-200">
                                    Starting conformations (x0) provenance · {x0Sources.length} {x0Sources.length === 1 ? 'source' : 'sources'}
                                    {x0Sources.length === 1 && x0Sources[0].label ? ` (${formatX0SourceLabel(x0Sources[0])})` : ''}
                                </span>
                                <span className="text-[11px] text-slate-500">SHA-256 &amp; source IDs</span>
                            </summary>
                            <div className="mt-2.5 grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
                                {x0Sources.map((source) => (
                                    <div
                                        key={`${source.x0_index}:${source.content_sha256}`}
                                        data-cm-propagation-x0={source.x0_index}
                                        className="rounded-xl border border-slate-800 bg-slate-950/50 p-2.5 text-xs"
                                    >
                                        <div className="flex flex-wrap items-center justify-between gap-1">
                                            <span className="font-medium text-white" title={source.label ?? undefined}>
                                                x0 #{source.x0_index + 1}{source.label ? ` · ${formatX0SourceLabel(source)}` : ''}
                                            </span>
                                            <span className="font-mono text-[10px] text-slate-500" title={source.source_id}>
                                                {shortHash(source.source_id)}
                                            </span>
                                        </div>
                                        {source.x0_candidate_id && (
                                            <div
                                                data-cm-propagation-x0-candidate={source.x0_candidate_id}
                                                className="mt-1 text-[11px] text-sky-200"
                                            >
                                                Prior CM equilibrium candidate: <span className="font-mono">{source.x0_candidate_id}</span>
                                                {source.x0_source_request_id && (
                                                    <span className="text-slate-400"> ({source.x0_source_request_id})</span>
                                                )}
                                            </div>
                                        )}
                                        <div
                                            className="mt-1 font-mono text-[10px] text-slate-400"
                                            title={source.content_sha256}
                                        >
                                            SHA-256: {shortHash(source.content_sha256)}
                                        </div>
                                    </div>
                                ))}
                            </div>
                        </details>
                    )}

                    {propagationMode === 'rollout' && rolloutRmsdQuery.data && (
                        <BioEmu2RolloutRmsdPlot
                            rolloutRmsd={rolloutRmsdQuery.data}
                            candidates={candidates}
                            selectedCandidateId={selectedCandidateId}
                            onSelectCandidate={onSelectCandidate}
                            onJumpToViewer={onJumpToViewer}
                        />
                    )}
                    {propagationMode === 'rollout' && rolloutRmsdQuery.isError && (
                        <div role="status" className="mt-3 rounded-lg border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-100">
                            Rollout CA-RMSD series could not be loaded: {rolloutRmsdQuery.error instanceof Error ? rolloutRmsdQuery.error.message : 'artifact unavailable'}
                        </div>
                    )}

                    <div className="mt-4 space-y-3" data-cm-propagation-timeline="true">
                        {rolloutLanes.map((lane) => {
                            const x0 = x0ByIndex.get(lane.x0Index);
                            const x0Display = x0?.label ? formatX0SourceLabel(x0) : null;
                            return (
                                <div
                                    key={lane.laneKey}
                                    data-cm-propagation-rollout-lane={lane.laneKey}
                                    className="rounded-xl border border-slate-800 bg-slate-950/40 p-3"
                                >
                                    <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                                        <div className="font-medium text-slate-200" title={x0?.label ?? undefined}>
                                            {formatRolloutLaneHumanLabel(lane.x0Index, lane.orderedSeed, lane.sampleIndex, propagationMode, { multiX0 })}
                                            <span className="ml-2 text-[11px] font-normal text-slate-400">
                                                x0 #{lane.x0Index + 1}{x0Display && x0Display !== `x0 #${lane.x0Index + 1}` ? ` · ${x0Display}` : ''}
                                            </span>
                                        </div>
                                        <div className="font-mono text-[11px] text-slate-500">
                                            {lane.entries.length} {lane.entries.length === 1 ? 'conformation' : 'ordered conformations'}
                                        </div>
                                    </div>
                                    <div className="mt-2 flex flex-wrap gap-1.5">
                                        {lane.entries.map(({ candidate, coord }) => {
                                            const isSelected = candidate.candidate_id === selectedCandidateId;
                                            const isRejected = candidate.physicality?.status === 'rejected';
                                            return (
                                                <button
                                                    key={candidate.candidate_id}
                                                    type="button"
                                                    data-cm-propagation-step-chip={candidate.candidate_id}
                                                    data-step-index={coord.step_index}
                                                    data-time-ns={formatPropagationTimeNs(coord.time_ns)}
                                                    aria-pressed={isSelected}
                                                    onClick={() => onSelectCandidate(candidate.candidate_id)}
                                                    className={`rounded-lg border px-2.5 py-1.5 text-left text-xs transition ${
                                                        isSelected
                                                            ? 'border-orange-400 bg-orange-500/20 font-semibold text-white'
                                                            : isRejected
                                                                ? 'border-amber-500/40 bg-amber-500/10 text-amber-100 hover:border-amber-400'
                                                                : 'border-slate-700 bg-slate-900/80 text-slate-300 hover:border-indigo-400'
                                                    }`}
                                                >
                                                    <span className="font-mono">
                                                        Step {coord.step_index}
                                                    </span>
                                                    <span className="ml-1.5 text-[11px] opacity-80">
                                                        t={formatPropagationTimeNs(coord.time_ns)} ns
                                                    </span>
                                                    {coord.step_index === 0 && (
                                                        <span className="ml-1.5 rounded bg-indigo-500/25 px-1 py-0.5 text-[10px] text-indigo-200">
                                                            x0
                                                        </span>
                                                    )}
                                                </button>
                                            );
                                        })}
                                    </div>
                                </div>
                            );
                        })}
                    </div>
                </section>
            )}

            {convergenceError && (
                <div role="alert" data-cm-bioemu2-convergence-error="true" className="rounded-xl border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">
                    BioEmu2 rollout convergence diagnostics unavailable: {convergenceError}
                </div>
            )}

            {convergence && convergenceEffectiveStatus && (
                <section
                    className="rounded-2xl border border-slate-800 bg-slate-900/70 p-4"
                    aria-label="BioEmu2 Stats Toolkit rollout convergence diagnostics"
                    data-cm-bioemu2-convergence={convergenceEffectiveStatus}
                >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                            <h2 className="font-semibold text-white">BioEmu2 rollout convergence diagnostics</h2>
                            <p className="mt-1 text-xs text-slate-400">
                                Controller-computed via BioModStack Stats Toolkit ({convergence.stats_tool_id || 'timeseries.convergence_diagnostics'}) per individual rollout; values are never pooled across seeds or starting conformations.
                            </p>
                        </div>
                        <div className="flex flex-wrap items-center gap-2 text-xs has-[[data-inline-stats-panel=true]]:w-full">
                            {convergenceEffectiveStatus === 'available' && (
                                <span
                                    data-cm-bioemu2-convergence-status="available"
                                    className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 font-medium text-emerald-200"
                                >
                                    Status: available
                                </span>
                            )}
                            {convergenceEffectiveStatus === 'insufficient_frames' && (
                                <span
                                    role="status"
                                    data-cm-bioemu2-convergence-status="insufficient_frames"
                                    className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 font-medium text-amber-200"
                                >
                                    Insufficient frames (&lt; {convergence.minimum_frames})
                                </span>
                            )}
                            {convergenceEffectiveStatus === 'unavailable' && (
                                <span
                                    role="status"
                                    data-stats-unavailable="true"
                                    data-cm-bioemu2-convergence-status="unavailable"
                                    className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 font-medium text-rose-300"
                                >
                                    Stats unavailable
                                </span>
                            )}
                            {convergenceEffectiveStatus === 'not_computed' && (
                                <span
                                    role="status"
                                    data-stats-not-computed="true"
                                    data-cm-bioemu2-convergence-status="not_computed"
                                    className="rounded border border-slate-500/40 bg-slate-500/15 px-1.5 py-0.5 font-medium text-slate-300"
                                >
                                    Not computed
                                </span>
                            )}
                            {convergenceEffectiveStatus === 'failed' && (
                                <span
                                    role="status"
                                    data-cm-bioemu2-convergence-status="failed"
                                    className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 font-medium text-rose-300"
                                >
                                    Failed
                                </span>
                            )}
                            {primaryConvergenceRunId && (
                                <a
                                    href={`${mountedApplicationBase()}stats?run_id=${encodeURIComponent(primaryConvergenceRunId)}`}
                                    data-open-in-stats="true"
                                    className="rounded border border-sky-400/40 bg-sky-500/10 px-2 py-1 text-xs text-sky-200 underline hover:bg-sky-500/20"
                                >
                                    Open in Stats{convergence.stats_runs.length > 1 ? ` (${convergence.stats_runs.length} runs)` : ''}
                                </a>
                            )}
                            {primaryConvergenceRunId && (
                                <InlineStatsToolkitEmbed
                                    runId={primaryConvergenceRunId}
                                    title="BioEmu2 rollout convergence diagnostics in Stats Toolkit"
                                />
                            )}
                        </div>
                    </div>

                    {convergenceEffectiveStatus === 'insufficient_frames' && (
                        <div
                            role="status"
                            data-cm-bioemu2-convergence-insufficient="true"
                            className="mt-3 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-100"
                        >
                            Minimum {convergence.minimum_frames} frames per rollout are required for BioModStack Stats Toolkit convergence diagnostics (at least {Math.max(1, convergence.minimum_frames - 1)} rollout steps including step 0). Rollouts are never padded or pooled.
                        </div>
                    )}

                    {convergenceEffectiveStatus === 'unavailable' && (
                        <div
                            role="status"
                            data-cm-bioemu2-convergence-unavailable="true"
                            className="mt-3 rounded-lg border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-100"
                        >
                            BioModStack Stats Toolkit is unavailable for BioEmu2 rollout convergence diagnostics{convergence.reason ? ` (${convergence.reason})` : ''}. Raw rollout CA-RMSD artifacts and candidate structures remain available; no client-side fallback statistics are computed.
                        </div>
                    )}

                    {convergenceEffectiveStatus === 'not_computed' && (
                        <p role="status" data-cm-bioemu2-convergence-not-computed="true" className="mt-3 text-xs text-slate-400">
                            BioEmu2 rollout convergence diagnostics were not computed{convergence.reason ? ` (${convergence.reason})` : ''}.
                        </p>
                    )}

                    {convergenceEffectiveStatus === 'failed' && (
                        <div
                            role="status"
                            data-cm-bioemu2-convergence-failed="true"
                            className="mt-3 rounded-lg border border-rose-500/30 bg-rose-500/10 p-3 text-xs text-rose-100"
                        >
                            <div>
                                BioEmu2 rollout convergence diagnostics failed{convergence.reason ? ` (${convergence.reason})` : ''}.
                            </div>
                            {convergence.errors.length > 0 && (
                                <ul className="mt-2 list-disc space-y-1 pl-4 text-[11px] text-rose-200">
                                    {convergence.errors.map((err, idx) => (
                                        <li key={idx}>{err}</li>
                                    ))}
                                </ul>
                            )}
                        </div>
                    )}

                    {convergence.rollouts.length > 0 && (
                        <div className="mt-3 overflow-x-auto">
                            <table className="w-full min-w-[760px] text-left text-xs">
                                <thead className="border-b border-slate-800 text-[11px] text-slate-400">
                                    <tr>
                                        <th className="py-2 pr-3">Rollout</th>
                                        <th className="py-2 pr-3">Frames</th>
                                        <th className="py-2 pr-3">Autocorrelation time (τ)</th>
                                        <th className="py-2 pr-3">Effective sample size (ESS)</th>
                                        <th className="py-2 pr-3">Block SEM</th>
                                        <th className="py-2 pr-3">Convergence</th>
                                        <th className="py-2">Stats Toolkit</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {convergence.rollouts.map((rollout) => (
                                        <tr
                                            key={rollout.rollout_id}
                                            data-cm-bioemu2-convergence-rollout={rollout.rollout_id}
                                            className="border-t border-slate-800/80 align-top"
                                        >
                                            <td className="py-2 pr-3">
                                                <div className="font-medium text-white" title={rollout.rollout_id}>
                                                    {`Rollout ${rollout.sample_index + 1} · seed ${rollout.ordered_seed}`}
                                                </div>
                                                <div className="mt-0.5 text-[11px] text-slate-400" title={rollout.x0_candidate_id ?? undefined}>
                                                    x0 #{rollout.x0_index + 1}
                                                    {x0ByIndex.get(rollout.x0_index)?.label ? ` · ${formatX0SourceLabel(x0ByIndex.get(rollout.x0_index)!)}` : ''}
                                                </div>
                                            </td>
                                            <td className="py-2 pr-3 font-mono text-slate-200">{rollout.n_frames}</td>
                                            <td className="py-2 pr-3 font-mono text-slate-200">{formatServerMetric(rollout.autocorrelation_time)}</td>
                                            <td className="py-2 pr-3 font-mono text-slate-200">{formatServerMetric(rollout.effective_sample_size)}</td>
                                            <td className="py-2 pr-3 font-mono text-slate-200">{formatServerMetric(rollout.block_sem, 4)}</td>
                                            <td className="py-2 pr-3">
                                                {renderRolloutStatusBadge(rollout, convergence.minimum_frames)}
                                            </td>
                                            <td className="py-2">
                                                {rollout.stats_run?.run_id ? (
                                                    <a
                                                        href={`${mountedApplicationBase()}stats?run_id=${encodeURIComponent(rollout.stats_run.run_id)}`}
                                                        data-cm-rollout-open-in-stats={rollout.rollout_id}
                                                        className="rounded border border-sky-400/40 bg-sky-500/10 px-2 py-0.5 text-[11px] text-sky-200 underline hover:bg-sky-500/20"
                                                    >
                                                        Open in Stats
                                                    </a>
                                                ) : (
                                                    <span className="text-[11px] text-slate-500">—</span>
                                                )}
                                            </td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    )}
                </section>
            )}
        </div>
    );
}

export default BioEmu2PropagationPanel;
