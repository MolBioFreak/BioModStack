import { mountedApplicationBase } from '../lib/sourceResultReturn';
import { resolveApiResourceUrl } from '../runtime/tailnetEnvironment';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { InspectablePlot } from './InspectablePlot';
import type { Data, Layout, PlotMouseEvent } from 'plotly.js';

import {
    fetchMDAnalysis,
    fetchMDArtifacts,
    fetchMDRun,
    fetchMDSummary,
    cancelMDRun,
    pauseMDRun,
    resumeMDRun,
    retryMDDynamics,
    reorchestrateMDRun,
    deleteFailedMDLaunch,
    fetchJobLogs,
    retryMDAnalysis,
    type MDAnalysisPoint,
    type MDTrajectoryFrameMap,
} from '../lib/api';
import MolstarViewer from './MolstarViewer';
import { requireMolecularDynamicsReturn } from './gen2StartingStructureState';
import MDNativeAnalysis, { mdLaneLabel } from './MDNativeAnalysis';
import { CohortPlot } from './CohortAnalytics';
import { InlineStatsToolkitEmbed } from './InlineStatsToolkitEmbed';
import type { MDSceneState } from '../structureViewer/contracts/mdTrajectory';
import { BMS_CONTROL, BMS_PANEL_SURFACE, BMS_PANEL_SURFACE_SOFT } from './ui/bmsStyle';

interface MDReferenceIdentity {
    role?: string;
    label?: string | null;
    source_job_id?: string | null;
    source_artifact_id?: string | null;
    source_design_id?: string | null;
    cm_request_id?: string | null;
    cm_candidate_id?: string | null;
    model_number?: number | null;
    original_sha256?: string | null;
    original_format?: string | null;
    lineage_root_job_id?: string | null;
}

interface MDConsumedStart {
    role?: string;
    sha256?: string | null;
    bytes?: number | null;
    model_number?: number | null;
    relative_path?: string | null;
    differs_from_original_document?: boolean;
}

interface MDProtocolStageEntry {
    name: string;
    phase?: string;
    integrator?: string;
    duration_ps?: number | null;
}

interface MDPreparationDisplacement {
    status?: string;
    value_angstrom?: number | null;
    reference_from?: string | null;
    reference_to?: string | null;
    fit_selection?: string | null;
    measure_selection?: string | null;
    unit?: string | null;
    reason?: string | null;
}

interface MDDisplacementSummary {
    status?: string;
    reference?: string | null;
    fit_selection?: string | null;
    measure_selection?: string | null;
    unit?: string | null;
    frame_count?: number;
    frame_zero_retained?: boolean;
    initial_at_t0_angstrom?: number | null;
    mean_angstrom?: number | null;
    min_angstrom?: number | null;
    max_angstrom?: number | null;
    final_angstrom?: number | null;
    net_change_from_t0_angstrom?: number | null;
    reason?: string | null;
}

interface MDProductionDrift {
    basis?: string | null;
    stationary?: boolean | null;
    slope_angstrom_per_time_unit?: number | null;
    net_change_angstrom?: number | null;
    max_excursion_from_start_angstrom?: number | null;
    std_angstrom?: number | null;
    time_unit?: string | null;
    fit_selection?: string | null;
    measure_selection?: string | null;
}

interface MDOmissionRecord {
    scope?: string;
    reason?: string;
    index?: number;
    omitted_count?: number;
    population_denominator_changed?: boolean;
}

interface MDTimelineInfo {
    time_unit: string;
    time_unit_known: boolean;
    ordered_by?: string;
    timeline_from_file_order?: boolean;
    population_frame_count: number;
    diagnostic_frame_count?: number;
    frame_zero_retained: boolean;
    diagnostic_omitted_frame_zero?: boolean;
    segment_count?: number;
    restart_count?: number;
    out_of_order_timestamps?: boolean;
    out_of_order_count?: number;
    duplicate_timestamp_count?: number;
    gap_count?: number;
    reported_duration?: number | null;
    reported_duration_ps?: number | null;
    first_time?: number | null;
    last_time?: number | null;
    omissions?: MDOmissionRecord[];
}

interface MDReplicaPrepVsProd {
    replica: number;
    fit_selection?: string | null;
    measure_selection?: string | null;
    post_preparation_frame?: {
        source_frame?: number | null;
        time?: number | null;
        time_unit?: string;
        segment?: number | string | null;
        rmsd_to_actual_start_angstrom?: number | null;
        rmsd_to_intended_reference_angstrom?: number | null;
        retained_in_population?: boolean;
    } | null;
    preparation_displacement?: MDPreparationDisplacement | null;
    displacement_to_intended_reference?: MDDisplacementSummary | null;
    displacement_to_actual_start?: MDDisplacementSummary | null;
    production_drift?: MDProductionDrift | null;
    timeline?: MDTimelineInfo | null;
}

interface MDPreparationVsProduction {
    schema?: string;
    population_denominator_policy?: string;
    frame_zero_retained_in_population?: boolean;
    intended_reference?: MDReferenceIdentity | null;
    consumed_starting_structure?: MDConsumedStart | null;
    protocol_stages?: {
        preparation_stages?: MDProtocolStageEntry[];
        production_stages?: MDProtocolStageEntry[];
        declared_preparation_duration_ps?: number | null;
        declared_production_duration_ps?: number | null;
        time_unit?: string;
    } | null;
    replicas?: MDReplicaPrepVsProd[];
    replica_segments?: Record<string, {
        segment_count: number;
        restart_count: number;
        reported_duration_ps?: number | null;
        time_unit?: string;
    }>;
}

interface MDConvergenceFrameAccounting {
    population_frame_count?: number;
    diagnostic_frame_count?: number;
    diagnostic_omitted_frame_zero?: boolean;
    frame_zero_retained_in_population?: boolean;
}

const formatShortSha = (value: string | null | undefined): string => (
    value ? value.slice(0, 12) : 'unavailable'
);

const formatAngstrom = (value: number | null | undefined): string => (
    typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(3)} Å` : 'n/a'
);

const formatApiError = (error: unknown, fallback: string): string => {
    if (error && typeof error === 'object') {
        const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail;
        if (typeof detail === 'string' && detail.trim()) return detail;
        if (detail && typeof detail === 'object' && !Array.isArray(detail) && 'message' in detail && typeof (detail as { message: unknown }).message === 'string') {
            return (detail as { message: string }).message;
        }
        if (Array.isArray(detail) && detail.length > 0) {
            return detail
                .map((entry) => {
                    if (entry && typeof entry === 'object' && 'msg' in entry) {
                        const loc = Array.isArray((entry as { loc?: unknown[] }).loc)
                            ? (entry as { loc: unknown[] }).loc.filter((part) => part !== 'body').join('.')
                            : '';
                        return loc ? `${loc}: ${String((entry as { msg: unknown }).msg)}` : String((entry as { msg: unknown }).msg);
                    }
                    return String(entry);
                })
                .join('; ');
        }
    }
    return error instanceof Error ? error.message : fallback;
};

const formatFailure = (failure: unknown): string | null => {
    if (!failure) return null;
    if (typeof failure === 'string') return failure;
    if (typeof failure === 'object') {
        const record = failure as { code?: unknown; message?: unknown };
        const parts = [record.code, record.message].filter((v): v is string => typeof v === 'string' && v.trim().length > 0);
        return parts.length ? parts.join(': ') : null;
    }
    return null;
};

const CONVERGENCE_REPLICA_COLORS = ['#22d3ee', '#f59e0b', '#a78bfa', '#34d399', '#fb7185', '#60a5fa'];

const layout: Partial<Layout> = {
    autosize: true,
    height: 390,
    margin: { l: 58, r: 24, t: 32, b: 52 },
    paper_bgcolor: '#0f172a',
    plot_bgcolor: '#0f172a',
    font: { color: '#cbd5e1' },
    xaxis: { title: { text: 'Time (ps)' }, gridcolor: '#334155' },
    yaxis: { title: { text: 'Backbone RMSD (Å)' }, gridcolor: '#334155' },
};

export default function MDResultsPane({ jobId, returnTo }: { jobId: string; returnTo?: string | null }) {
    let safeReturn: string | null = null;
    try { safeReturn = returnTo ? requireMolecularDynamicsReturn(returnTo) : null; } catch { /* Historical unlinked result. */ }
    const queryClient = useQueryClient();
    const navigate = useNavigate();
    const [selectedReplica, setSelectedReplica] = useState<number | null>(null);
    const [selection, setSelection] = useState<
        { kind: 'point'; point: Pick<MDAnalysisPoint, 'replica' | 'source_frame'> } | { kind: 'display'; displayFrame: number } | null
    >(null);
    const [playbackState, setPlaybackState] = useState<'stopped' | 'playing' | 'paused'>('stopped');
    const [loopPlayback, setLoopPlayback] = useState(true);
    const [trajectoryJobId, setTrajectoryJobId] = useState<string | null>(null);
    const trajectoryRequested = trajectoryJobId === jobId;
    useEffect(() => {
        setSelectedReplica(null);
        setSelection(null);
        setPlaybackState('stopped');
        setLoopPlayback(true);
        setTrajectoryJobId(null);
    }, [jobId]);
    const lifecycle = useQuery({
        queryKey: ['md-run', jobId], queryFn: () => fetchMDRun(jobId), retry: false,
        refetchInterval: (query) => query.state.data?.data.phase && !['completed', 'partial', 'failed', 'cancelled'].includes(query.state.data.data.phase) ? 5_000 : false,
    });
    const lifecycleReady = lifecycle.isSuccess && !lifecycle.isFetching;
    const preReplicaTerminal = Boolean(
        lifecycle.data
        && ['failed', 'cancelled'].includes(lifecycle.data.data.phase)
        && lifecycle.data.data.replicas.length === 0,
    );
    const summary = useQuery({ queryKey: ['md-summary', jobId], queryFn: () => fetchMDSummary(jobId), enabled: (Boolean(lifecycle.data) || lifecycle.isError) && !preReplicaTerminal });
    const artifacts = useQuery({ queryKey: ['md-artifacts', jobId], queryFn: () => fetchMDArtifacts(jobId), enabled: (Boolean(lifecycle.data) || lifecycle.isError) && !preReplicaTerminal });
    const analysis = useQuery({
        queryKey: ['md-analysis', jobId],
        queryFn: () => fetchMDAnalysis(jobId),
        enabled: (Boolean(lifecycle.data) || lifecycle.isError) && !preReplicaTerminal,
        retry: false,
        refetchInterval: (query) => {
            if (preReplicaTerminal) return false;
            if (query.state.data?.data.retry.active) return 5_000;
            const run = lifecycle.data?.data;
            return run && (run.job_status === 'running' || !['completed', 'partial', 'failed', 'cancelled', 'paused'].includes(run.phase)
                || run.job_status === 'awaiting_input' || run.queue_status === 'returning') ? 5_000 : false;
        },
    });
    // Publication changes refresh bounded readers, not a perpetual inventory poll.
    const publication = lifecycle.data ? JSON.stringify([jobId, lifecycle.data.data.state_version, lifecycle.data.data.phase, lifecycle.data.data.replicas.map(replica => [replica.id, replica.state])]) : null;
    const priorPublication = useRef<{ jobId: string; identity: string } | null>(null);
    useEffect(() => {
        if (publication && priorPublication.current?.jobId === jobId && publication !== priorPublication.current.identity) {
            for (const family of ['md-summary', 'md-artifacts', 'md-analysis', 'md-trajectory-frame-map']) void queryClient.invalidateQueries({ queryKey: [family, jobId] });
        }
        priorPublication.current = publication ? { jobId, identity: publication } : null;
    }, [publication, jobId, queryClient]);
    const analysisPublication = analysis.data ? JSON.stringify([jobId, analysis.data.data.status, analysis.data.data.retry.active, analysis.data.data.reports.map(report => report.inputs)]) : null;
    const priorAnalysisPublication = useRef<{ jobId: string; identity: string } | null>(null);
    useEffect(() => {
        if (analysisPublication && priorAnalysisPublication.current?.jobId === jobId && analysisPublication !== priorAnalysisPublication.current.identity) {
            for (const family of ['md-summary', 'md-artifacts', 'md-trajectory-frame-map']) void queryClient.invalidateQueries({ queryKey: [family, jobId] });
        }
        priorAnalysisPublication.current = analysisPublication ? { jobId, identity: analysisPublication } : null;
    }, [analysisPublication, jobId, queryClient]);
    const logs = useQuery({ queryKey: ['job-logs', jobId], queryFn: () => fetchJobLogs(jobId), enabled: false });
    const lifecycleCommand = useMutation({
        mutationFn: async ({ action, replicaIndex }: { action: 'pause' | 'resume_dynamics' | 'retry_dynamics' | 'cancel'; replicaIndex?: number }) => {
            if (!lifecycleReady || !lifecycle.data) throw new Error('Refresh lifecycle state before issuing commands.');
            const run = lifecycle.data.data;
            const key = `${action}:${jobId}:${replicaIndex ?? 'run'}:${run.state_version}:${crypto.randomUUID()}`;
            if (action === 'pause') return pauseMDRun(jobId, run.state_version, key);
            if (action === 'cancel') return cancelMDRun(jobId, run.state_version, key);
            if (action === 'retry_dynamics') return retryMDDynamics(jobId, replicaIndex!, run.state_version, key);
            return resumeMDRun(jobId, run.state_version, key);
        },
        onSuccess: async () => {
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: ['md-run', jobId] }),
                queryClient.invalidateQueries({ queryKey: ['jobs'] }),
            ]);
        },
    });
    const retry = useMutation({
        mutationFn: () => retryMDAnalysis(jobId),
        onSuccess: async () => {
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: ['md-run', jobId] }),
                queryClient.invalidateQueries({ queryKey: ['md-summary', jobId] }),
                queryClient.invalidateQueries({ queryKey: ['md-artifacts', jobId] }),
                queryClient.invalidateQueries({ queryKey: ['md-analysis', jobId] }),
                queryClient.invalidateQueries({ queryKey: ['jobs'] }),
            ]);
        },
    });
    const recomputeConvergence = useMutation({
        mutationFn: () => fetchMDAnalysis(jobId, { recompute: true }),
        onSuccess: (response) => { queryClient.setQueryData(['md-analysis', jobId], response); },
    });
    const failedLaunchCommand = useMutation({
        mutationFn: async (action: 'reorchestrate' | 'delete_failed_launch') => {
            if (!lifecycleReady || !lifecycle.data) throw new Error('Refresh lifecycle state before issuing commands.');
            const run = lifecycle.data.data;
            if (action === 'delete_failed_launch') return deleteFailedMDLaunch(jobId, run.state_version);
            const key = `${action}:${jobId}:${run.state_version}:${crypto.randomUUID()}`;
            return reorchestrateMDRun(jobId, run.state_version, key);
        },
        onSuccess: async (response, action) => {
            await queryClient.invalidateQueries({ queryKey: ['jobs'] });
            await queryClient.invalidateQueries({ queryKey: ['md-run', jobId] });
            if (action === 'reorchestrate') {
                const newJobId = (response as { data: { new_job_id: string } }).data.new_job_id;
                navigate(`/designs/${newJobId}`);
            } else {
                queryClient.removeQueries({ queryKey: ['md-run', jobId] });
                navigate('/');
            }
        },
    });
    const finalStructures = (artifacts.isError ? [] : artifacts.data?.data.artifacts ?? []).filter((item) => item.semantic_role === 'representative_structure');
    const finalStructure = selectedReplica == null ? finalStructures[0] : finalStructures.find((item) => item.replica === selectedReplica);
    const playbackCapability = summary.isError ? undefined : summary.data?.data.trajectory_playback;
    const activeReplica = selectedReplica ?? finalStructure?.replica ?? (playbackCapability?.supported ? playbackCapability.replicas[0]?.replica : null) ?? null;
    const frameMapArtifact = (artifacts.data?.data.artifacts ?? []).find((item) => (
        item.replica === activeReplica && item.semantic_role === 'trajectory_frame_map'
    ));
    const frameMap = useQuery({
        queryKey: ['md-trajectory-frame-map', jobId, frameMapArtifact?.id, frameMapArtifact?.sha256],
        enabled: trajectoryRequested && Boolean(frameMapArtifact) && Boolean(playbackCapability?.supported),
        retry: false,
        queryFn: async ({ signal }): Promise<MDTrajectoryFrameMap> => {
            const response = await fetch(resolveApiResourceUrl(frameMapArtifact!.content_url), { credentials: 'same-origin', signal });
            if (!response.ok) throw new Error(`MD trajectory frame map request failed with HTTP ${response.status}`);
            return response.json() as Promise<MDTrajectoryFrameMap>;
        },
    });
    const nativeAnalysis = analysis.isError ? undefined : analysis.data?.data;
    const lanes = useMemo(() => (summary.data?.data.replicas ?? []), [summary.data]);
    const reports = useMemo(() => (nativeAnalysis?.reports ?? []).map(report => ({ ...lanes.find(lane => lane.replica === report.replica), ...report })), [nativeAnalysis, lanes]);
    const explicitSelection = reports.some(report => report.method === 'md_selection_rmsd_v1');
    const structuralLabel = explicitSelection ? 'Selection' : 'Backbone';
    const laneLabel = (replica: number | null | undefined) => mdLaneLabel(lanes.find(lane => lane.replica === replica) ?? { replica: replica ?? undefined });
    const viewerReplicas = [...new Set([...finalStructures.map(item => item.replica), ...(playbackCapability?.supported ? playbackCapability.replicas.map(item => item.replica) : [])])];
    const hasWindows = lanes.some(lane => lane.window_id != null) || reports.some(report => report.window_id != null || report.pull_coordinates?.some(pull => pull.window != null)) || Boolean(nativeAnalysis?.wham?.request.windows.length) || Boolean(nativeAnalysis?.cphmd_titration && nativeAnalysis.cphmd_titration.ph_values.length > 1);
    const playbackFrames = trajectoryRequested && !frameMap.isError ? frameMap.data?.frames ?? [] : [];
    const selectedFrame = selection?.kind === 'point'
        ? playbackFrames.find((frame) => selection.point.replica === activeReplica && frame.source_frame === selection.point.source_frame)
        : selection?.kind === 'display'
            ? playbackFrames.find((frame) => frame.display_frame === selection.displayFrame)
            : playbackCapability?.supported ? playbackFrames[0] : undefined;
    const selectedFrameIndex = selectedFrame
        ? Math.max(0, playbackFrames.findIndex((frame) => frame.display_frame === selectedFrame.display_frame))
        : 0;
    const selectedFrameIndexRef = useRef(selectedFrameIndex);
    selectedFrameIndexRef.current = selectedFrameIndex;
    useEffect(() => {
        if (playbackState !== 'playing' || playbackFrames.length === 0) return undefined;
        const timer = window.setInterval(() => {
            const nextIndex = selectedFrameIndexRef.current + 1;
            if (nextIndex < playbackFrames.length) {
                setSelection({ kind: 'display', displayFrame: playbackFrames[nextIndex].display_frame });
            } else if (loopPlayback) {
                setSelection({ kind: 'display', displayFrame: playbackFrames[0].display_frame });
            } else {
                setPlaybackState('paused');
            }
        }, 500);
        return () => window.clearInterval(timer);
    }, [loopPlayback, playbackFrames, playbackState]);
    const handleTraceClick = useCallback((event: PlotMouseEvent) => {
        const raw = event.points[0]?.customdata;
        if (!Array.isArray(raw)) return;
        const point = reports.flatMap((report) => report.points ?? []).find(
            (candidate) => candidate.replica === Number(raw[0]) && candidate.source_frame === Number(raw[1]),
        );
        if (point) {
            setTrajectoryJobId(jobId);
            setPlaybackState('paused');
            setSelection({ kind: 'point', point: { replica: point.replica, source_frame: point.source_frame } });
            setSelectedReplica(point.replica);
        }
    }, [jobId, reports]);
    const selectedPoint = reports.flatMap((report) => report.points ?? [])
        .find((point) => point.replica === activeReplica && point.source_frame === (selection?.kind === 'point' ? selection.point.source_frame : selectedFrame?.source_frame));
    const molecularDynamics = useMemo<MDSceneState | undefined>(() => {
        if (artifacts.isError || !trajectoryRequested || frameMap.isError || activeReplica == null || !summary.data || !playbackCapability?.supported) return undefined;
        const topology = (artifacts.data?.data.artifacts ?? []).find((item) => item.replica === activeReplica && item.semantic_role === 'analysis_topology');
        const trajectory = (artifacts.data?.data.artifacts ?? []).find((item) => item.replica === activeReplica && item.semantic_role === 'analysis_trajectory');
        if (!topology || !trajectory || trajectory.format !== 'xtc' || !topology.atom_order_identity || topology.atom_order_identity !== trajectory.atom_order_identity) return undefined;
        return {
            activeReplica,
            replicas: [{
                replica: activeReplica,
                topologyArtifactId: topology.id,
                trajectoryArtifactId: trajectory.id,
                atomOrderIdentity: topology.atom_order_identity,
                topologySha256: topology.sha256,
                trajectorySha256: trajectory.sha256,
                trajectoryFormat: 'xtc',
            }],
            playbackCapability,
            playback: {
                state: playbackCapability.supported ? playbackState : 'unsupported',
                selectedFrame: playbackCapability.supported && selectedFrame ? {
                    replica: activeReplica,
                    displayFrame: selectedFrame.display_frame,
                    sourceFrame: selectedFrame.source_frame,
                    timePs: selectedFrame.time_ps,
                    step: selectedFrame.step,
                } : undefined,
                framesPerSecond: playbackState === 'playing' ? 2 : 0,
            },
        };
    }, [activeReplica, artifacts.data?.data.artifacts, playbackCapability, playbackState, selectedFrame, summary.data, trajectoryRequested, frameMap.isError, artifacts.isError]);
    const traces = useMemo<Data[]>(() => reports
        .filter((report) => report.status === 'completed' && report.replica != null && report.points?.length)
        .map((report) => ({
            type: 'scatter', mode: 'lines+markers', name: `${mdLaneLabel(report)}${report.selection ? ` · ${report.selection}` : ''}`,
            x: report.points!.map((point) => point.time_ps),
            y: report.points!.map((point) => point.rmsd_angstrom),
            customdata: report.points!.map((point) => [point.replica, point.source_frame]),
            hovertemplate: 'Replica %{customdata[0]}<br>Time %{x:.2f} ps<br>Source frame %{customdata[1]}<br>RMSD %{y:.3f} Å<extra></extra>',
        })), [reports]);
    const replicaTrace = useMemo<Data[]>(() => [{
        type: 'bar',
        x: reports.filter((report) => report.status === 'completed').map((report) => mdLaneLabel(report)),
        y: reports.filter((report) => report.status === 'completed').map((report) => report.summary?.final ?? null),
        customdata: reports.filter((report) => report.status === 'completed').map((report) => [report.replica ?? -1, report.inputs.trajectory_sha256 ?? '']),
        hovertemplate: 'Replica %{customdata[0]}<br>Final RMSD %{y:.3f} Å<br>Trajectory SHA-256 %{customdata[1]}<extra></extra>',
        marker: { color: '#22d3ee' },
    }], [reports]);
    const rgTraces = useMemo<Data[]>(() => reports
        .filter((report) => report.status === 'completed' && report.replica != null && report.points?.length)
        .map((report) => ({
            type: 'scatter', mode: 'lines', name: `${mdLaneLabel(report)}${report.selection ? ` · ${report.selection}` : ''}`,
            x: report.points!.map((point) => point.time_ps),
            y: report.points!.map((point) => point.radius_of_gyration_angstrom),
            customdata: report.points!.map((point) => [point.replica, point.source_frame]),
            hovertemplate: 'Replica %{customdata[0]}<br>Time %{x:.2f} ps<br>Source frame %{customdata[1]}<br>Rg %{y:.3f} Å<extra></extra>',
        })), [reports]);
    const rmsfTraces = useMemo<Data[]>(() => reports
        .filter((report) => report.status === 'completed' && report.replica != null && report.residue_metrics?.length)
        .map((report) => ({
            type: 'scatter', mode: 'lines', name: `${mdLaneLabel(report)}${report.selection ? ` · ${report.selection}` : ''}`,
            x: report.residue_metrics!.map((residue) => `${residue.segid}:${residue.resid}`),
            y: report.residue_metrics!.map((residue) => report.method === 'md_selection_rmsd_v1' ? residue.rmsf_angstrom ?? null : residue.backbone_rmsf_angstrom ?? null),
            customdata: report.residue_metrics!.map((residue) => [residue.resname, report.method === 'md_selection_rmsd_v1' ? residue.atom_count ?? null : residue.backbone_atom_count ?? null]),
            hovertemplate: '%{x} %{customdata[0]}<br>RMSF %{y:.3f} Å<br>%{customdata[1]} selected atoms<extra></extra>',
        })), [reports]);
    const convergenceReplicas = useMemo(
        () => nativeAnalysis?.convergence_diagnostics?.replicas ?? [],
        [nativeAnalysis?.convergence_diagnostics?.replicas],
    );
    const blockSemTraces = useMemo<Data[]>(() => {
        const built: Data[] = [];
        convergenceReplicas.forEach((row, idx) => {
            const rawCurve = Array.isArray(row.block_curve) ? row.block_curve : [];
            const points = rawCurve.filter(
                (pt) =>
                    typeof pt.block_size === 'number'
                    && Number.isFinite(pt.block_size)
                    && pt.block_size > 0
                    && typeof pt.block_sem === 'number'
                    && Number.isFinite(pt.block_sem)
                    && pt.block_sem >= 0,
            );
            if (points.length === 0) return;
            const color = CONVERGENCE_REPLICA_COLORS[idx % CONVERGENCE_REPLICA_COLORS.length];
            const name = mdLaneLabel(lanes.find((lane) => lane.replica === row.replica) ?? { replica: row.replica ?? idx });
            const hasSemError = points.some((pt) => typeof pt.sem_error === 'number' && Number.isFinite(pt.sem_error) && pt.sem_error >= 0);
            built.push({
                type: 'scatter',
                mode: 'lines+markers',
                name: `${name} Block SEM`,
                x: points.map((pt) => pt.block_size),
                y: points.map((pt) => pt.block_sem),
                ...(hasSemError ? {
                    error_y: {
                        type: 'data' as const,
                        array: points.map((pt) => (typeof pt.sem_error === 'number' && Number.isFinite(pt.sem_error) && pt.sem_error >= 0 ? pt.sem_error : 0)),
                        visible: true,
                    },
                } : {}),
                line: { color, width: 2 },
                marker: { color, size: 6 },
                customdata: points.map((pt) => [pt.n_blocks ?? null, pt.sem_error ?? null]),
                hovertemplate: `${name}<br>Block size %{x}<br>Block SEM %{y:.4f} Å<br>Blocks %{customdata[0]}<extra></extra>`,
            });
            if (typeof row.naive_sem === 'number' && Number.isFinite(row.naive_sem)) {
                const sizes = points.map((pt) => pt.block_size);
                const minSize = Math.min(...sizes);
                const maxSize = Math.max(...sizes);
                built.push({
                    type: 'scatter',
                    mode: 'lines',
                    name: `${name} Naive SEM`,
                    x: [minSize, maxSize],
                    y: [row.naive_sem, row.naive_sem],
                    line: { color, width: 1.5, dash: 'dash' },
                    hovertemplate: `${name} Naive SEM %{y:.4f} Å<extra></extra>`,
                });
            }
        });
        return built;
    }, [convergenceReplicas, lanes]);
    const blockSemLayout = useMemo<Partial<Layout>>(() => ({
        margin: { l: 64, r: 20, t: 24, b: 56 },
        paper_bgcolor: '#0f172a',
        plot_bgcolor: '#0f172a',
        font: { color: '#cbd5e1' },
        legend: { orientation: 'h', y: -0.26 },
        xaxis: { title: { text: 'Block size (frames)' }, type: 'log', gridcolor: '#334155' },
        yaxis: { title: { text: 'Block SEM (Å)' }, gridcolor: '#334155', rangemode: 'tozero' },
    }), []);
    const { acfTraces, acfConfidenceBound } = useMemo(() => {
        const built: Data[] = [];
        const validFrameCounts: number[] = [];
        convergenceReplicas.forEach((row, idx) => {
            if (!Array.isArray(row.acf_lags) || row.acf_lags.length === 0) return;
            const lags: number[] = [];
            for (const value of row.acf_lags) {
                if (typeof value !== 'number' || !Number.isFinite(value)) break;
                lags.push(value);
            }
            if (lags.length === 0) return;
            if (typeof row.n_frames === 'number' && Number.isFinite(row.n_frames) && row.n_frames > 0) {
                validFrameCounts.push(row.n_frames);
            }
            const color = CONVERGENCE_REPLICA_COLORS[idx % CONVERGENCE_REPLICA_COLORS.length];
            const name = mdLaneLabel(lanes.find((lane) => lane.replica === row.replica) ?? { replica: row.replica ?? idx });
            built.push({
                type: 'bar',
                name: `${name} ACF`,
                x: lags.map((_, lag) => lag),
                y: lags,
                marker: { color },
                hovertemplate: `${name}<br>Lag %{x}<br>ACF %{y:.3f}<extra></extra>`,
            });
        });
        const nFrames = validFrameCounts.length > 0 ? Math.min(...validFrameCounts) : null;
        const bound = nFrames != null ? 1.96 / Math.sqrt(nFrames) : null;
        return {
            acfTraces: built,
            acfConfidenceBound: nFrames != null && bound != null ? { nFrames, bound } : null,
        };
    }, [convergenceReplicas, lanes]);
    const acfLayout = useMemo<Partial<Layout>>(() => ({
        margin: { l: 58, r: 20, t: 24, b: 56 },
        paper_bgcolor: '#0f172a',
        plot_bgcolor: '#0f172a',
        font: { color: '#cbd5e1' },
        barmode: 'group',
        legend: { orientation: 'h', y: -0.26 },
        xaxis: { title: { text: 'Lag (frames)' }, gridcolor: '#334155' },
        yaxis: { title: { text: 'Autocorrelation (ACF)' }, range: [-1.05, 1.05], gridcolor: '#334155', zeroline: true, zerolinecolor: '#475569' },
        shapes: acfConfidenceBound ? [
            {
                type: 'line',
                xref: 'paper',
                x0: 0,
                x1: 1,
                y0: acfConfidenceBound.bound,
                y1: acfConfidenceBound.bound,
                line: { color: '#94a3b8', width: 1.5, dash: 'dash' },
            },
            {
                type: 'line',
                xref: 'paper',
                x0: 0,
                x1: 1,
                y0: -acfConfidenceBound.bound,
                y1: -acfConfidenceBound.bound,
                line: { color: '#94a3b8', width: 1.5, dash: 'dash' },
            },
        ] : [],
    }), [acfConfidenceBound]);
    const lifecyclePanel = lifecycle.isError ? <div role="alert" className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-amber-100">
        Dynamics lifecycle is unavailable. Lifecycle commands are disabled. Available independent results are shown below.
        <button type="button" disabled={lifecycle.isFetching} onClick={() => lifecycle.refetch()} className="ml-3 underline disabled:opacity-50">Retry lifecycle read</button>
    </div> : lifecycle.data?.data ? <div className="rounded-xl border border-cyan-500/20 bg-slate-900/70 p-4" data-bms-md-lifecycle="true">
        <div className="flex flex-wrap items-start justify-between gap-3">
            <div><div className="text-xs uppercase tracking-wide text-cyan-300">Dynamics lifecycle</div><div className="mt-1 text-lg font-semibold text-white">{lifecycle.data.data.phase.replaceAll('_', ' ')}</div><div className="mt-1 text-xs text-slate-400">{lifecycle.data.data.engine} · {lifecycle.data.data.chemistry.profile_id} · {lifecycle.data.data.simulated_time_ps.toFixed(2)} / {lifecycle.data.data.requested_time_ps.toFixed(2)} ps</div></div>
            <div className="flex flex-wrap gap-2">{lifecycle.data.data.allowed_actions.filter((action): action is 'pause' | 'resume_dynamics' | 'cancel' => action === 'pause' || action === 'resume_dynamics' || action === 'cancel').map((action) => <button key={action} type="button" disabled={!lifecycleReady || lifecycleCommand.isPending} onClick={() => lifecycleCommand.mutate({ action })} className="rounded-lg border border-cyan-400/40 bg-cyan-500/10 px-3 py-2 text-sm font-medium text-cyan-100 disabled:opacity-50">{action === 'resume_dynamics' ? 'Resume dynamics' : action[0].toUpperCase() + action.slice(1)}</button>)}
            {lifecycle.data.data.allowed_actions.includes('view_logs') || ['failed', 'partial', 'cancelled'].includes(lifecycle.data.data.phase) || lifecycle.data.data.replicas.some((r) => ['failed', 'orphaned'].includes(r.state)) ? <button type="button" onClick={() => logs.refetch()} className="rounded-lg border border-slate-500 px-3 py-2 text-sm text-slate-100">View logs</button> : null}
            {lifecycle.data.data.allowed_actions.includes('reorchestrate') && <button type="button" disabled={!lifecycleReady || failedLaunchCommand.isPending} onClick={() => window.confirm('Create a fresh MD launch from this failed setup?') && failedLaunchCommand.mutate('reorchestrate')} className="rounded-lg border border-cyan-400/40 px-3 py-2 text-sm text-cyan-100">Re-orchestrate</button>}
            {lifecycle.data.data.allowed_actions.includes('delete_failed_launch') && <button type="button" disabled={!lifecycleReady || failedLaunchCommand.isPending} onClick={() => window.confirm('Delete this failed MD launch permanently?') && failedLaunchCommand.mutate('delete_failed_launch')} className="rounded-lg border border-rose-400/40 px-3 py-2 text-sm text-rose-200">Delete failed launch</button>}
            {['failed', 'cancelled'].includes(lifecycle.data.data.phase) && lifecycle.data.data.replicas.length === 0 && <><button type="button" disabled title={lifecycle.data.data.action_explanations?.resume_dynamics} className="rounded-lg border border-cyan-400/40 bg-cyan-500/10 px-3 py-2 text-sm font-medium text-cyan-100 disabled:cursor-not-allowed disabled:opacity-50">Resume dynamics</button><button type="button" disabled title={lifecycle.data.data.action_explanations?.retry_dynamics} className="rounded-lg border border-cyan-400/40 bg-cyan-500/10 px-3 py-2 text-sm font-medium text-cyan-100 disabled:cursor-not-allowed disabled:opacity-50">Retry dynamics</button></>}</div>
        </div>
        <div className="mt-3 flex flex-wrap gap-2">{lifecycle.data.data.replicas.map((replica) => {
            const failureText = formatFailure(replica.failure);
            return <span key={replica.id} className="flex flex-wrap items-center gap-2 rounded border border-slate-700 px-2 py-1 text-xs text-slate-300">
                <span>{replica.window_id != null ? `Window ${replica.window_id} · ` : ''}Replica {replica.replica_index} · attempt {replica.attempt} · {replica.state}</span>
                {failureText && <span className="text-rose-300">({failureText})</span>}
                {lifecycle.data.data.allowed_actions.includes('retry_dynamics') && replica.retry_eligible && <button type="button" disabled={!lifecycleReady || lifecycleCommand.isPending} onClick={() => lifecycleCommand.mutate({ action: 'retry_dynamics', replicaIndex: replica.replica_index })} className="rounded border border-amber-400/40 px-2 py-1 text-amber-200 disabled:opacity-50">Retry dynamics</button>}
            </span>;
        })}</div>
        {lifecycle.data.data.controls_blocked && <div role="status" className="mt-2 rounded border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">Lifecycle controls are temporarily paused while a state transition or shared retry reconciles.</div>}
        {lifecycle.data.data.pending_retry && <div role="status" className="mt-2 rounded border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">Shared retry pending reconciliation{lifecycle.data.data.pending_retry.replica_index != null ? ` for replica ${lifecycle.data.data.pending_retry.replica_index}` : ''} (operation {lifecycle.data.data.pending_retry.operation_id}).</div>}
        <div className="mt-2 text-xs text-slate-500">State version {lifecycle.data.data.state_version} · accepted checkpoints {lifecycle.data.data.checkpoints.length} · dynamics retry and analysis retry are independent operations.</div>
        {!lifecycle.data.data.allowed_actions.includes('resume_dynamics') && lifecycle.data.data.action_explanations?.resume_dynamics && <div className="mt-2 text-xs text-slate-400">Resume dynamics disabled: {lifecycle.data.data.action_explanations.resume_dynamics}</div>}
        {!lifecycle.data.data.allowed_actions.includes('retry_dynamics') && lifecycle.data.data.action_explanations?.retry_dynamics && <div className="mt-1 text-xs text-slate-400">Retry dynamics disabled: {lifecycle.data.data.action_explanations.retry_dynamics}</div>}
        {['failed', 'cancelled'].includes(lifecycle.data.data.phase) && lifecycle.data.data.replicas.length === 0 && <div className="mt-3 rounded border border-rose-500/30 bg-rose-500/10 p-3 text-sm text-rose-100">This launch failed before any replica began. Results and analysis are unavailable; use the job-owned log to diagnose the launch.</div>}
        {logs.data?.data && <div className="mt-3"><div className="mb-1 text-xs text-slate-400">Log source: {logs.data.data.nextflow_log_source === 'job_output' ? 'job output' : 'no job-owned Nextflow log'}</div><pre className="max-h-64 overflow-auto rounded bg-slate-950 p-3 text-xs text-slate-200">{logs.data.data.nextflow_log || logs.data.data.command_err || logs.data.data.parsed_error || 'No job-owned logs are available.'}</pre></div>}
        {lifecycleCommand.isError && <div role="alert" className="mt-2 text-xs text-rose-300">{formatApiError(lifecycleCommand.error, 'The lifecycle command was rejected because durable state changed or a safety precondition was not met. Refresh before retrying.')}</div>}
        {failedLaunchCommand.isError && <div role="alert" className="mt-2 text-xs text-rose-300">{formatApiError(failedLaunchCommand.error, 'The failed-launch action was rejected. Refresh before retrying.')}</div>}
    </div> : null;
    const loading = !lifecycle.data && lifecycle.isLoading;
    if (loading) return <section className="space-y-4" data-bms-result-pane="molecular-dynamics">{lifecyclePanel}<div className="rounded-xl border border-slate-800 bg-slate-900/70 p-8 text-slate-300">Loading MD results…</div></section>;
    if (preReplicaTerminal) return <section className="space-y-4" data-bms-result-pane="molecular-dynamics">{lifecyclePanel}</section>;
    const summaryData = summary.isError ? undefined : summary.data?.data;
    const analysisData = nativeAnalysis;
    const prepVsProd: MDPreparationVsProduction | null = (
        (analysisData as unknown as { preparation_vs_production?: MDPreparationVsProduction } | undefined)?.preparation_vs_production
        ?? (summaryData as unknown as { preparation_vs_production?: MDPreparationVsProduction } | undefined)?.preparation_vs_production
        ?? (lifecycle.data?.data as unknown as { preparation_vs_production?: MDPreparationVsProduction } | undefined)?.preparation_vs_production
        ?? null
    );
    const convergenceOmittedFrameZero = convergenceReplicas.some(
        (row) => Boolean((row as unknown as MDConvergenceFrameAccounting).diagnostic_omitted_frame_zero),
    );
    const cphmdTitration = analysisData?.cphmd_titration ?? null;
    const cphmdReports = reports.filter((report): report is typeof report & { constant_ph: NonNullable<typeof report.constant_ph> } => report.constant_ph != null);
    const cphmdBackend = cphmdTitration?.backend ?? cphmdReports[0]?.constant_ph.backend ?? null;
    const cphmdSiteRows = cphmdReports.flatMap((report, reportIdx) => {
        const cp = report.constant_ph;
        const laneText = `${mdLaneLabel(report)} (pH ${cp.ph})`;
        return cp.sites.map((site) => ({
            key: `${report.replica ?? reportIdx}:${site.site_index}:${site.label}`,
            laneText,
            site,
        }));
    });
    return (
        <section className="space-y-4" data-bms-result-pane="molecular-dynamics">
            {safeReturn && <button type="button" onClick={() => navigate(safeReturn!)}>Return to selected parent</button>}
            {lifecyclePanel}
            {(summary.isError || artifacts.isError || analysis.isError) && <div role="alert" className="rounded border border-amber-500/30 p-3 text-amber-200">Some result reads failed. Valid independent results remain available. {summary.isError && <span>Summary: {String(summary.error?.message)}</span>} {artifacts.isError && <span>Artifacts: {String(artifacts.error?.message)}</span>} {analysis.isError && <span>Analysis: {String(analysis.error?.message)}</span>} <button type="button" onClick={() => { void summary.refetch(); void artifacts.refetch(); void analysis.refetch(); }} className="underline">Retry result reads</button></div>}
            {artifacts.data?.data.analysis_error && <div role="alert" className="rounded border border-amber-500/30 p-3 text-amber-200">Analysis artifacts unavailable: {artifacts.data.data.analysis_error.message}</div>}
            <div className="grid grid-cols-2 gap-2.5 md:grid-cols-4">
                {[
                    ['Replicas', summaryData?.replica_count ?? 'unavailable'], ['Dynamics artifacts', summaryData?.artifact_count ?? 'unavailable'],
                    ['Dynamics', summaryData?.dynamics_state ?? summaryData?.status ?? 'unavailable'], ['Analysis', summaryData?.analysis_state ?? (analysis.isError ? 'unavailable' : analysisData?.status ?? 'loading')],
                ].map(([label, value]) => <div key={label} className="rounded-xl border border-slate-800 bg-slate-900/70 px-3.5 py-2.5"><div className="text-[11px] uppercase tracking-wide text-slate-500">{label}</div><div className="mt-0.5 text-lg font-semibold text-white">{value}</div></div>)}
            </div>
            {analysisData && analysisData.status !== 'completed' && <div className="flex items-center justify-between rounded-xl border border-amber-500/20 bg-amber-500/5 p-4"><div><div className="font-medium text-amber-100">Analysis requires attention</div><div className="mt-1 text-xs text-amber-200/70">{analysisData.retry.active ? 'A CPU-only analysis attempt is active.' : 'Retry schedules CPU analysis attempts only. Completed dynamics artifacts remain immutable.'}</div></div>{analysisData.retry.eligible && <button type="button" disabled={retry.isPending} onClick={() => retry.mutate()} className="rounded-lg border border-cyan-400/40 bg-cyan-500/10 px-4 py-2 text-sm font-medium text-cyan-100 disabled:cursor-not-allowed disabled:opacity-50">{retry.isPending ? 'Scheduling…' : 'Retry analysis'}</button>}</div>}
            {summaryData?.analysis_error && <p role="alert" className="text-amber-200">Optional analysis: {summaryData.analysis_error.message}</p>}
            {summaryData?.replicas.map(lane => Object.entries(lane.publication_errors ?? {}).map(([artifact, message]) => <p role="alert" className="text-amber-200" key={`${lane.replica}:${artifact}`}>{mdLaneLabel(lane)} publication · {artifact}: {message}</p>))}
            <MDNativeAnalysis analysis={analysisData && { ...analysisData, reports }} />
            {retry.isError && <div role="alert" className="rounded-lg border border-rose-500/30 bg-rose-500/10 px-4 py-3 text-sm text-rose-200">{formatApiError(retry.error, 'Analysis retry was rejected. Refresh the job state before retrying.')}</div>}
            {retry.data?.data.remaining_replica_indices && retry.data.data.remaining_replica_indices.length > 0 && (
                <div role="status" className="rounded-lg border border-cyan-500/30 bg-cyan-500/10 px-4 py-3 text-xs text-cyan-100">
                    Scheduled analysis retry for replica {(retry.data.data.scheduled_replica_indices ?? []).join(', ')}. Remaining failed analysis lane(s): {retry.data.data.remaining_replica_indices.join(', ')} — click Retry analysis again once this lane finishes.
                </div>
            )}
            {analysisData && !hasWindows && <div className="rounded-xl border border-amber-500/20 bg-amber-500/5 p-4 text-sm text-amber-100">
                <div className="font-semibold">{analysisData.evidence.status.replace('_', ' ')}</div>
                <div className="mt-1 text-xs text-amber-200/80">{analysisData.evidence.reason} Frames are not treated as independent biological replicates.</div>
                <div className="mt-2 text-xs text-slate-300">Completed independent replicas: {analysisData.ensemble.completed_replicas} · mean replica RMSD: {analysisData.ensemble.mean_of_replica_mean_rmsd_angstrom?.toFixed(3) ?? 'n/a'} Å · sample SD across replica means: {analysisData.ensemble.sample_stdev_of_replica_mean_rmsd_angstrom?.toFixed(3) ?? 'n/a'} Å</div>
            </div>}
            {prepVsProd && (() => {
                const intendedRef = prepVsProd.intended_reference;
                const consumedStart = prepVsProd.consumed_starting_structure;
                const prepStageNames = (prepVsProd.protocol_stages?.preparation_stages ?? []).map((stage) => stage.name);
                const prodStageNames = (prepVsProd.protocol_stages?.production_stages ?? []).map((stage) => stage.name);
                const replicaRows = prepVsProd.replicas ?? [];
                const allOmissions = replicaRows.flatMap((rep) => (rep.timeline?.omissions ?? []).map((omission) => ({ replica: rep.replica, omission })));
                const segmentEntries = Object.entries(prepVsProd.replica_segments ?? {});
                return (
                <section
                    data-bms-md-prep-prod="true"
                    aria-label="Preparation versus production separation"
                    className={`${BMS_PANEL_SURFACE} space-y-3 p-4 text-content`}
                >
                    <div className="flex flex-wrap items-start justify-between gap-2">
                        <div>
                            <h2 className="font-semibold text-content">Preparation vs. production separation</h2>
                            <p className="mt-0.5 text-xs text-content-secondary">
                                Intended parent reference, consumed starting structure, post-preparation frame (t = 0), and production drift remain distinct; frame 0 is retained in population denominators.
                            </p>
                        </div>
                        {prepVsProd.protocol_stages && (
                            <div className="flex flex-wrap items-center gap-2 text-xs text-content-secondary">
                                <span className={`${BMS_CONTROL} px-2 py-0.5`}>
                                    Preparation: {prepStageNames.length ? prepStageNames.join(', ') : 'unspecified'}
                                </span>
                                <span className={`${BMS_CONTROL} px-2 py-0.5`}>
                                    Production: {prodStageNames.length ? prodStageNames.join(', ') : 'production'}
                                </span>
                            </div>
                        )}
                    </div>
                    <div className="grid gap-3 md:grid-cols-2">
                        <div className={`${BMS_PANEL_SURFACE_SOFT} p-3 text-xs`} data-bms-md-intended-reference="true">
                            <div className="font-semibold text-content">Intended parent reference</div>
                            <div className="mt-1 space-y-0.5 text-content-secondary">
                                {intendedRef?.label && <div>Label: {intendedRef.label}</div>}
                                <div>
                                    Source job: {intendedRef?.source_job_id ?? 'standalone'}
                                    {intendedRef?.source_artifact_id ? ` · artifact ${intendedRef.source_artifact_id}` : ''}
                                    {intendedRef?.source_design_id ? ` · design ${intendedRef.source_design_id}` : ''}
                                    {intendedRef?.cm_candidate_id ? ` · CM candidate ${intendedRef.cm_candidate_id}` : ''}
                                </div>
                                <div>
                                    Model: {intendedRef?.model_number ?? 'primary'} · Original SHA-256: <span className="font-mono">{formatShortSha(intendedRef?.original_sha256)}</span>
                                </div>
                            </div>
                        </div>
                        <div className={`${BMS_PANEL_SURFACE_SOFT} p-3 text-xs`} data-bms-md-consumed-start="true">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="font-semibold text-content">Consumed starting structure</span>
                                {consumedStart?.differs_from_original_document && (
                                    <span className="rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[11px] text-amber-200">
                                        Differs from original document
                                    </span>
                                )}
                            </div>
                            <div className="mt-1 space-y-0.5 text-content-secondary">
                                <div>
                                    Model: {consumedStart?.model_number ?? 'primary'}
                                    {consumedStart?.relative_path ? ` · ${consumedStart.relative_path}` : ''}
                                </div>
                                <div>
                                    Consumed SHA-256: <span className="font-mono">{formatShortSha(consumedStart?.sha256)}</span>
                                </div>
                            </div>
                        </div>
                    </div>
                    {allOmissions.length > 0 && (
                        <div role="status" data-bms-md-timeline-warnings="true" className="space-y-1 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                            {allOmissions.map(({ replica, omission }, idx) => (
                                <div key={`o:${replica}:${idx}`}>
                                    Replica {replica} · {omission.scope ?? 'timeline'}: {(omission.reason ?? 'omission').replaceAll('_', ' ')} ({omission.population_denominator_changed ? 'denominator changed' : 'population denominator unchanged'})
                                </div>
                            ))}
                        </div>
                    )}
                    {replicaRows.length > 0 && (
                        <div className="overflow-x-auto">
                            <table className="w-full text-left text-xs text-content">
                                <thead>
                                    <tr className="border-b border-border-secondary text-content-secondary">
                                        <th className="py-1.5 pr-3">Replica</th>
                                        <th className="py-1.5 pr-3">Post-prep frame (t = 0)</th>
                                        <th className="py-1.5 pr-3">Preparation displacement</th>
                                        <th className="py-1.5 pr-3">Production vs. actual start</th>
                                        <th className="py-1.5 pr-3">Production vs. intended ref</th>
                                        <th className="py-1.5 pr-3">Production drift</th>
                                        <th className="py-1.5">Timeline integrity</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {replicaRows.map((rep) => {
                                        const tl = rep.timeline;
                                        const drift = rep.production_drift;
                                        const unitKnown = tl?.time_unit_known ?? true;
                                        const unitLabel = unitKnown ? (tl?.time_unit ?? 'ps') : 'unknown unit';
                                        const flags: string[] = [];
                                        if (!unitKnown) flags.push('unknown time unit');
                                        if ((tl?.restart_count ?? 0) > 0) flags.push(`${tl?.restart_count} restart(s)`);
                                        if ((tl?.gap_count ?? 0) > 0) flags.push(`${tl?.gap_count} gap(s)`);
                                        if ((tl?.duplicate_timestamp_count ?? 0) > 0) flags.push(`${tl?.duplicate_timestamp_count} duplicate timestamp(s)`);
                                        if (tl?.out_of_order_timestamps) flags.push('out-of-order timestamps');
                                        return (
                                            <tr key={rep.replica} data-bms-md-prep-replica={rep.replica} className="border-b border-border-secondary/60 align-top">
                                                <td className="py-1.5 pr-3 font-medium">{laneLabel(rep.replica)}</td>
                                                <td className="py-1.5 pr-3">
                                                    <div>
                                                        {rep.post_preparation_frame?.time != null ? `t = ${rep.post_preparation_frame.time} ${unitLabel}` : 'unavailable'}
                                                    </div>
                                                    <div className="text-content-muted">
                                                        {tl?.frame_zero_retained ? `t = 0 retained · ${tl.population_frame_count} population frames` : `${tl?.population_frame_count ?? 0} frames`}
                                                    </div>
                                                </td>
                                                <td className="py-1.5 pr-3">
                                                    <div>{formatAngstrom(rep.preparation_displacement?.value_angstrom)}</div>
                                                    {rep.preparation_displacement?.fit_selection && (
                                                        <div className="text-content-muted">fit/measure: {rep.preparation_displacement.fit_selection}</div>
                                                    )}
                                                </td>
                                                <td className="py-1.5 pr-3">
                                                    <div>mean {formatAngstrom(rep.displacement_to_actual_start?.mean_angstrom)} · final {formatAngstrom(rep.displacement_to_actual_start?.final_angstrom)}</div>
                                                    {rep.displacement_to_actual_start?.fit_selection && (
                                                        <div className="text-content-muted">{rep.displacement_to_actual_start.fit_selection}</div>
                                                    )}
                                                </td>
                                                <td className="py-1.5 pr-3">
                                                    <div>mean {formatAngstrom(rep.displacement_to_intended_reference?.mean_angstrom)} · final {formatAngstrom(rep.displacement_to_intended_reference?.final_angstrom)}</div>
                                                    {rep.displacement_to_intended_reference?.fit_selection && (
                                                        <div className="text-content-muted">{rep.displacement_to_intended_reference.fit_selection}</div>
                                                    )}
                                                </td>
                                                <td className="py-1.5 pr-3">
                                                    <div>
                                                        {drift?.stationary === true ? 'Stationary' : drift?.stationary === false ? 'Drifting' : 'n/a'}
                                                        {typeof drift?.slope_angstrom_per_time_unit === 'number' ? ` · slope ${drift.slope_angstrom_per_time_unit.toFixed(4)} Å/${unitLabel}` : ''}
                                                    </div>
                                                    {typeof drift?.net_change_angstrom === 'number' && (
                                                        <div className="text-content-muted">net {drift.net_change_angstrom.toFixed(3)} Å · max excursion {formatAngstrom(drift.max_excursion_from_start_angstrom)}</div>
                                                    )}
                                                </td>
                                                <td className="py-1.5">
                                                    <div>
                                                        {tl?.segment_count ?? 1} segment(s)
                                                        {typeof tl?.reported_duration === 'number' ? ` · continuous ${tl.reported_duration.toFixed(2)} ${unitLabel}` : ''}
                                                    </div>
                                                    {flags.length > 0 ? (
                                                        <div className="mt-0.5 text-amber-200">{flags.join(' · ')}</div>
                                                    ) : (
                                                        <div className="mt-0.5 text-content-muted">Ordered by declared timestamps</div>
                                                    )}
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    )}
                    {replicaRows.length === 0 && segmentEntries.length > 0 && (
                        <div className="flex flex-wrap gap-2 text-xs text-content-secondary">
                            {segmentEntries.map(([repKey, seg]) => (
                                <span key={repKey} className={`${BMS_CONTROL} px-2 py-0.5`}>
                                    Replica {repKey}: {seg.segment_count} segment(s) · {seg.restart_count} restart(s)
                                    {typeof seg.reported_duration_ps === 'number' ? ` · ${seg.reported_duration_ps.toFixed(2)} ${seg.time_unit ?? 'ps'}` : ''}
                                </span>
                            ))}
                        </div>
                    )}
                </section>
                );
            })()}
            <div className="grid gap-4 xl:grid-cols-2">
                <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                    <div className="mb-3 flex items-center justify-between"><h2 className="font-semibold text-white">{structuralLabel} RMSD</h2><span className="text-xs text-slate-400">Server-produced bounded points</span></div>
                    {!analysisData ? <div className="py-20 text-center text-amber-300">{analysis.isError ? 'Analysis unavailable: report validation or read failed. Independent dynamics remain available.' : 'Loading analysis…'}</div> : analysisData.status === 'absent' ? <div className="py-20 text-center text-slate-400">Analysis has not been produced for this dynamics run.</div>
                        : traces.length === 0 ? <div className="py-20 text-center text-amber-300">No structural RMSD samples published. See analysis states and reasons above.</div>
                            : <InspectablePlot figureLabel={`${structuralLabel} RMSD`} data={traces} layout={{ ...layout, yaxis: { title: { text: `${structuralLabel} RMSD (Å)` }, gridcolor: '#334155' } }} config={{ responsive: true, displaylogo: false }} useResizeHandler className="w-full"
                                onClick={handleTraceClick} />}
                    {selectedPoint && <div className="mt-2 rounded-lg border border-cyan-500/20 bg-cyan-500/5 px-3 py-2 text-xs text-cyan-100">Replica {selectedPoint.replica} · source frame {selectedPoint.source_frame} · {selectedPoint.time_ps.toFixed(2)} ps · {selectedPoint.rmsd_angstrom.toFixed(3)} Å</div>}
                    <div className="mt-3 flex flex-wrap gap-2">{analysisData?.replica_states.map((state) => <span key={state.replica} className="rounded border border-slate-700 px-2 py-1 text-xs text-slate-300">Replica {state.replica}: {state.status}</span>)}</div>
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                    <div className="mb-3 flex items-center justify-between"><h2 className="font-semibold text-white">{molecularDynamics ? 'Selected trajectory frame' : 'Replica final structure'}</h2>{viewerReplicas.length > 1 && <select aria-label="Trajectory or structure lane" value={activeReplica ?? ''} onChange={(event) => { setPlaybackState('paused'); setSelection(null); setSelectedReplica(Number(event.target.value)); }} className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-sm">{viewerReplicas.map(replica => <option key={replica} value={replica}>{laneLabel(replica)}</option>)}</select>}</div>
                    {(finalStructure || molecularDynamics) ? <MolstarViewer structureUrl={finalStructure ? resolveApiResourceUrl(finalStructure.content_url) : ''} format={finalStructure ? (finalStructure.format === 'cif' || finalStructure.format === 'mmcif' ? 'cif' : 'pdb') : 'pdb'} height={460} label={molecularDynamics && selectedFrame ? `${laneLabel(activeReplica)} · source frame ${selectedFrame.source_frame} · ${selectedFrame.time_ps} ps · step ${selectedFrame.step}` : finalStructure ? `MD replica ${finalStructure.replica} final structure` : 'MD GRO+XTC trajectory'} showMetricWorkbench={false} molecularDynamics={molecularDynamics} artifactJobId={jobId} /> : <div className="py-20 text-center text-slate-400">No checksum-bound PDB/mmCIF final structure or GRO+XTC trajectory is available.</div>}
                    {summaryData?.trajectory_playback.supported && !trajectoryRequested && <button type="button" data-bms-md-activate-trajectory onClick={() => setTrajectoryJobId(jobId)} className="mt-3 rounded border border-cyan-400/50 px-3 py-2 text-cyan-100">Load trajectory playback</button>}
                    {summaryData?.trajectory_playback.supported && playbackFrames.length > 0 && selectedFrame && <div className="mt-3 rounded-lg border border-cyan-500/20 bg-cyan-500/5 px-3 py-3 text-xs text-cyan-100">
                        <div className="mb-2 flex flex-wrap items-center gap-2" aria-label="Governed trajectory playback controls">
                            {playbackState === 'playing'
                                ? <button type="button" data-bms-md-playback="pause" onClick={() => setPlaybackState('paused')} className="rounded border border-cyan-400/50 bg-cyan-500/10 px-3 py-1 font-medium text-cyan-50">Pause</button>
                                : <button type="button" data-bms-md-playback="play" onClick={() => setPlaybackState('playing')} className="rounded border border-cyan-400/50 bg-cyan-500/10 px-3 py-1 font-medium text-cyan-50">Play</button>}
                            <button type="button" disabled={selectedFrameIndex <= 0} onClick={() => { setPlaybackState('paused'); setSelection({ kind: 'display', displayFrame: playbackFrames[Math.max(0, selectedFrameIndex - 1)].display_frame }); }} className="rounded border border-slate-600 bg-slate-950/50 px-2.5 py-1 text-slate-200 disabled:opacity-40">Prev</button>
                            <button type="button" disabled={selectedFrameIndex >= playbackFrames.length - 1} onClick={() => { setPlaybackState('paused'); setSelection({ kind: 'display', displayFrame: playbackFrames[Math.min(playbackFrames.length - 1, selectedFrameIndex + 1)].display_frame }); }} className="rounded border border-slate-600 bg-slate-950/50 px-2.5 py-1 text-slate-200 disabled:opacity-40">Next</button>
                            <button type="button" aria-pressed={loopPlayback} onClick={() => setLoopPlayback((enabled) => !enabled)} className="rounded border border-slate-600 bg-slate-950/50 px-3 py-1 text-slate-200">Loop {loopPlayback ? 'on' : 'off'}</button>
                            <span className="ml-auto text-slate-300">Frame {selectedFrameIndex + 1} / {playbackFrames.length}</span>
                        </div>
                        <div className="flex items-center gap-3" aria-label="Governed trajectory display frames">
                            <input
                                type="range"
                                aria-label="Trajectory frame scrubber"
                                data-bms-md-frame-scrubber="true"
                                min={0}
                                max={Math.max(0, playbackFrames.length - 1)}
                                step={1}
                                value={selectedFrameIndex}
                                onChange={(event) => {
                                    const nextIdx = Math.max(0, Math.min(playbackFrames.length - 1, Number(event.target.value)));
                                    setPlaybackState('paused');
                                    setSelection({ kind: 'display', displayFrame: playbackFrames[nextIdx].display_frame });
                                }}
                                className="w-full accent-cyan-400"
                            />
                            <input
                                type="number"
                                aria-label="Jump to display frame"
                                min={0}
                                max={Math.max(0, playbackFrames.length - 1)}
                                value={selectedFrameIndex}
                                onChange={(event) => {
                                    const raw = Number(event.target.value);
                                    if (!Number.isInteger(raw) || raw < 0 || raw >= playbackFrames.length) return;
                                    setPlaybackState('paused');
                                    setSelection({ kind: 'display', displayFrame: playbackFrames[raw].display_frame });
                                }}
                                className="w-20 rounded border border-slate-600 bg-slate-950 px-2 py-1 text-right text-slate-100"
                            />
                        </div>
                        <div className="mt-2 font-medium" data-bms-md-frame-receipt="true">
                            Display frame {selectedFrame.display_frame} · source {selectedFrame.source_frame} / {selectedFrame.time_ps} ps / step {selectedFrame.step}
                        </div>
                        <div className="mt-1 text-slate-400">Display indices address the bounded decoder; source/time/step values come from the governed frame map.</div>
                    </div>}
                    {selection?.kind === 'point' && !selectedFrame && <div className="mt-2 text-xs text-amber-200">Selected source frame is not in the governed playback frame map; no trajectory frame is selected.</div>}
                    {frameMap.isError && <div className="mt-2 text-xs text-amber-200">Trajectory frame map is unavailable: {frameMap.error.message} <button type="button" disabled={frameMap.isFetching} onClick={() => void frameMap.refetch()} className="underline">Retry playback read</button></div>}
                    {finalStructure && !molecularDynamics?.playback.selectedFrame && <div className="mt-3 space-y-1 rounded-lg border border-slate-700 bg-slate-950/60 px-3 py-2 text-xs text-slate-300"><div>Replica {finalStructure.replica} · source frame {finalStructure.source_frame ?? 'n/a'} · {finalStructure.time_ps != null ? `${finalStructure.time_ps.toFixed(2)} ps` : 'time unavailable'}</div><div className="break-all text-slate-500">Structure SHA-256 {finalStructure.sha256}</div><div className="break-all text-slate-500">Source trajectory SHA-256 {finalStructure.source_trajectory_sha256 ?? 'unavailable'}</div><div className="text-slate-500">Selection: {finalStructure.selection_method ?? 'completed production final coordinates'}</div></div>}
                    {!summaryData?.trajectory_playback.supported && <div className="mt-3 rounded-lg border border-amber-500/20 bg-amber-500/5 px-3 py-2 text-xs text-amber-200">Trajectory playback unavailable: {summaryData?.trajectory_playback.supported === false ? summaryData.trajectory_playback.reason : 'Summary unavailable'}. Plot selections retain exact replica/time/source-frame provenance but do not move Mol*.</div>}
                </div>
            </div>
            <div className="grid gap-4 xl:grid-cols-2">
                <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                    <h2 className="mb-3 font-semibold text-white">Radius of gyration</h2>
                    {rgTraces.length ? <InspectablePlot figureLabel="Radius of gyration" data={rgTraces} layout={{ ...layout, yaxis: { title: { text: `${structuralLabel} Rg (Å)` }, gridcolor: '#334155' } }} config={{ responsive: true, displaylogo: false }} useResizeHandler className="w-full" onClick={handleTraceClick} /> : <div className="py-16 text-center text-slate-400">No completed radius-of-gyration series.</div>}
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                    <h2 className="mb-3 font-semibold text-white">Residue {structuralLabel.toLowerCase()} RMSF</h2>
                    {rmsfTraces.length ? <InspectablePlot figureLabel={`Residue ${structuralLabel.toLowerCase()} RMSF`} data={rmsfTraces} layout={{ ...layout, xaxis: { title: { text: 'Residue' }, gridcolor: '#334155' }, yaxis: { title: { text: `${structuralLabel} RMSF (Å)` }, gridcolor: '#334155' } }} config={{ responsive: true, displaylogo: false }} useResizeHandler className="w-full" /> : <div className="py-16 text-center text-slate-400">No completed residue RMSF table.</div>}
                </div>
            </div>
            {analysisData?.convergence_diagnostics && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4" data-bms-md-convergence="true">
                    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                        <h2 className="font-semibold text-white">Convergence diagnostics (Stats Toolkit)</h2>
                        <div className="flex flex-wrap items-center gap-2 text-xs has-[[data-inline-stats-panel=true]]:w-full">
                            {analysisData.convergence_diagnostics.stale && <span className="rounded border border-amber-400/50 bg-amber-500/10 px-1.5 py-0.5 text-amber-200">stale</span>}
                            {analysisData.convergence_diagnostics.stats_run?.run_id && (
                                <a
                                    href={`${mountedApplicationBase()}stats?run_id=${encodeURIComponent(analysisData.convergence_diagnostics.stats_run.run_id)}`}
                                    data-open-in-stats="true"
                                    className="rounded border border-cyan-400/40 bg-cyan-500/10 px-2 py-0.5 text-cyan-200 hover:bg-cyan-500/20"
                                >
                                    Open in Stats
                                </a>
                            )}
                            {analysisData.convergence_diagnostics.stats_run?.run_id && (
                                <InlineStatsToolkitEmbed
                                    runId={analysisData.convergence_diagnostics.stats_run.run_id}
                                    title="MD convergence diagnostics in Stats Toolkit"
                                />
                            )}
                            <button
                                type="button"
                                disabled={recomputeConvergence.isPending}
                                onClick={() => recomputeConvergence.mutate()}
                                className="rounded border border-slate-600 bg-slate-900 px-2 py-0.5 text-slate-200 hover:border-cyan-400/50 disabled:opacity-50"
                            >
                                {recomputeConvergence.isPending ? 'Recomputing…' : 'Recompute'}
                            </button>
                        </div>
                    </div>
                    {recomputeConvergence.isError && <p role="alert" className="mb-2 text-xs text-rose-300">{formatApiError(recomputeConvergence.error, 'Convergence recomputation failed.')}</p>}
                    {analysisData.convergence_diagnostics.status === 'unavailable' ? (
                        <p className="text-xs text-amber-200" data-bms-stats-unavailable="true">
                            {analysisData.convergence_diagnostics.reason === 'insufficient_frames'
                                ? `Convergence needs at least ${analysisData.convergence_diagnostics.minimum_frames} frames in one replica.`
                                : 'Stats Toolkit convergence diagnostics unavailable.'}
                        </p>
                    ) : analysisData.convergence_diagnostics.status === 'failed' ? (
                        <div role="alert" className="text-xs text-rose-300">
                            Convergence diagnostics failed.{analysisData.convergence_diagnostics.errors?.length ? ` ${analysisData.convergence_diagnostics.errors.map((e) => `Replica ${e.replica ?? '?'}: ${e.error}`).join('; ')}` : ''}
                        </div>
                    ) : analysisData.convergence_diagnostics.replicas.length > 0 ? (
                        <>
                        {convergenceOmittedFrameZero && (
                            <p data-bms-md-convergence-frame-zero-note="true" className="mb-2 text-xs text-content-secondary">
                                Convergence diagnostics omitted deterministic self-reference frame 0 from the autocorrelation denominator; frame 0 remains retained in trajectory points, summaries, and population counts.
                            </p>
                        )}
                        <div className="overflow-x-auto">
                            <table className="w-full text-left text-xs text-slate-200">
                                <thead>
                                    <tr className="border-b border-slate-700 text-slate-400">
                                        <th className="py-1 pr-2">Replica</th>
                                        <th className="py-1 pr-2">Block SEM (Å)</th>
                                        <th className="py-1 pr-2">Naive SEM (Å)</th>
                                        <th className="py-1 pr-2">ESS</th>
                                        <th className="py-1 pr-2">τ_int (frames)</th>
                                        <th className="py-1 pr-2">Equilibration</th>
                                        <th className="py-1 pr-2">Geweke z (p)</th>
                                        <th className="py-1">Converged</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {analysisData.convergence_diagnostics.replicas.map((row, idx) => {
                                        const tauFrames = row.tau_int_frames ?? row.tau_int;
                                        const equilibrated = row.equilibrated_after_index != null && row.equilibrated_after_index > 0;
                                        return (
                                            <tr key={row.replica ?? idx} className="border-b border-slate-800/80">
                                                <td className="py-1 pr-2">{row.replica ?? idx}</td>
                                                <td className="py-1 pr-2">{typeof row.block_sem === 'number' ? row.block_sem.toFixed(4) : 'n/a'}</td>
                                                <td className="py-1 pr-2">{typeof row.naive_sem === 'number' ? row.naive_sem.toFixed(4) : 'n/a'}</td>
                                                <td className="py-1 pr-2">{typeof row.effective_sample_size === 'number' ? row.effective_sample_size.toFixed(1) : 'n/a'}</td>
                                                <td className="py-1 pr-2">{typeof tauFrames === 'number' ? tauFrames.toFixed(2) : 'n/a'}</td>
                                                <td className="py-1 pr-2">{equilibrated ? (row.changepoint_time_ps != null ? `${Number(row.changepoint_time_ps).toFixed(1)} ps (idx ${row.equilibrated_after_index})` : `idx ${row.equilibrated_after_index}`) : 'none detected'}</td>
                                                <td className="py-1 pr-2">{typeof row.geweke_z === 'number' ? `${row.geweke_z.toFixed(2)} (${typeof row.geweke_p_value === 'number' ? row.geweke_p_value.toFixed(3) : 'n/a'})` : 'n/a'}</td>
                                                <td className="py-1">
                                                    {row.converged == null ? 'n/a' : (row.converged ? 'yes' : 'no')}
                                                    {row.convergence_caveat && <span className="ml-1.5 rounded border border-amber-500/40 bg-amber-500/10 px-1 py-0.5 text-[10px] text-amber-200">{row.convergence_caveat.replaceAll('_', ' ')}</span>}
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                        {(blockSemTraces.length > 0 || acfTraces.length > 0) && (
                            <div className="mt-4 grid gap-4 xl:grid-cols-2" data-bms-md-convergence-charts="true">
                                {blockSemTraces.length > 0 && (
                                    <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3" data-bms-md-block-sem-chart="true">
                                        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                                            <h3 className="text-xs font-semibold text-slate-200">Flyvbjerg-Petersen Block-SEM curve</h3>
                                            <span className="text-[11px] text-slate-400">Dashed line: naive SEM</span>
                                        </div>
                                        <CohortPlot
                                            label="Flyvbjerg-Petersen Block-SEM curve"
                                            data={blockSemTraces}
                                            layout={blockSemLayout}
                                            height={300}
                                        />
                                    </div>
                                )}
                                {acfTraces.length > 0 && (
                                    <div className="rounded-lg border border-slate-800 bg-slate-950/50 p-3" data-bms-md-acf-chart="true">
                                        <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                                            <h3 className="text-xs font-semibold text-slate-200">Autocorrelation function (ACF)</h3>
                                            {acfConfidenceBound && (
                                                <span className="text-[11px] text-slate-400">
                                                    95% CI ±{acfConfidenceBound.bound.toFixed(3)} (±1.96/√{acfConfidenceBound.nFrames})
                                                </span>
                                            )}
                                        </div>
                                        <CohortPlot
                                            label="Autocorrelation function (ACF) by lag"
                                            data={acfTraces}
                                            layout={acfLayout}
                                            height={300}
                                        />
                                    </div>
                                )}
                            </div>
                        )}
                        </>
                    ) : (
                        <p className="text-xs text-slate-400">No convergence diagnostics published.</p>
                    )}
                </div>
            )}
            {(cphmdTitration || cphmdReports.length > 0) && (
                <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4" data-bms-md-cphmd="true">
                    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                        <h2 className="font-semibold text-white">Constant-pH protonation &amp; titration</h2>
                        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
                            {cphmdBackend && <span className="rounded border border-slate-700 bg-slate-950/60 px-2 py-0.5 text-slate-200">{cphmdBackend}</span>}
                            {cphmdTitration?.ph_values.length ? (
                                <span>pH {cphmdTitration.ph_values.join(', ')}</span>
                            ) : cphmdReports.length === 1 ? (
                                <span>pH {cphmdReports[0].constant_ph.ph}</span>
                            ) : null}
                            {cphmdTitration && (
                                <span className="rounded border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-cyan-200">
                                    {cphmdTitration.status.replaceAll('_', ' ')}
                                </span>
                            )}
                        </div>
                    </div>
                    {cphmdTitration && (
                        cphmdTitration.sites.length > 0 ? (
                            <div className="overflow-x-auto" data-bms-md-cphmd-titration="true">
                                <table className="w-full text-left text-xs text-slate-200">
                                    <thead>
                                        <tr className="border-b border-slate-700 text-slate-400">
                                            <th className="py-1 pr-3">Site</th>
                                            <th className="py-1 pr-3">pKa (± SE)</th>
                                            <th className="py-1 pr-3">Hill n (± SE)</th>
                                            <th className="py-1 pr-3">pKa (n=1)</th>
                                            <th className="py-1 pr-3">R²</th>
                                            <th className="py-1 pr-3">Fit</th>
                                            {cphmdReports.length === 0 && <th className="py-1">Protonated frac. by pH</th>}
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {cphmdTitration.sites.map((site) => (
                                            <tr key={`${site.site_index}:${site.label}`} className="border-b border-slate-800/80">
                                                <td className="py-1.5 pr-3 font-medium text-white">{site.label}</td>
                                                <td className="py-1.5 pr-3">
                                                    {site.pka != null
                                                        ? (site.pka_stderr != null ? `${site.pka.toFixed(2)} ± ${site.pka_stderr.toFixed(2)}` : site.pka.toFixed(2))
                                                        : 'n/a'}
                                                </td>
                                                <td className="py-1.5 pr-3">
                                                    {site.hill_n != null
                                                        ? (site.hill_n_stderr != null ? `${site.hill_n.toFixed(2)} ± ${site.hill_n_stderr.toFixed(2)}` : site.hill_n.toFixed(2))
                                                        : 'n/a'}
                                                </td>
                                                <td className="py-1.5 pr-3">
                                                    {site.pka_fixed_hill != null
                                                        ? (site.pka_fixed_hill_stderr != null ? `${site.pka_fixed_hill.toFixed(2)} ± ${site.pka_fixed_hill_stderr.toFixed(2)}` : site.pka_fixed_hill.toFixed(2))
                                                        : 'n/a'}
                                                </td>
                                                <td className="py-1.5 pr-3">{site.r_squared != null ? site.r_squared.toFixed(3) : 'n/a'}</td>
                                                <td className="py-1.5 pr-3 text-slate-300">{site.fit_status.replaceAll('_', ' ')}</td>
                                                {cphmdReports.length === 0 && (
                                                    <td className="py-1.5 text-slate-300">
                                                        {site.points.length > 0
                                                            ? site.points.map((pt) => `pH ${pt.ph}: ${pt.protonated_fraction.toFixed(2)}`).join(' · ')
                                                            : 'n/a'}
                                                    </td>
                                                )}
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        ) : (
                            <p className="text-xs text-slate-400">Titration fit status: {cphmdTitration.status.replaceAll('_', ' ')}.</p>
                        )
                    )}
                    {cphmdReports.length > 0 && (
                        <div className={cphmdTitration ? 'mt-4' : undefined} data-bms-md-cphmd-sites="true">
                            {cphmdTitration && <h3 className="mb-2 text-xs font-semibold text-slate-300">Per-replica site protonation</h3>}
                            {cphmdSiteRows.length > 0 ? (
                                <div className="max-h-72 overflow-auto">
                                    <table className="w-full text-left text-xs text-slate-200">
                                        <thead>
                                            <tr className="border-b border-slate-700 text-slate-400">
                                                {cphmdReports.length > 1 && <th className="py-1 pr-3">Lane / pH</th>}
                                                <th className="py-1 pr-3">Site</th>
                                                <th className="py-1 pr-3">Protonated frac.</th>
                                                <th className="py-1 pr-3">Transitions</th>
                                                <th className="py-1 pr-3">Mean λ</th>
                                                <th className="py-1">Unphysical</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            {cphmdSiteRows.map(({ key, laneText, site }) => (
                                                <tr key={key} className="border-b border-slate-800/80">
                                                    {cphmdReports.length > 1 && <td className="py-1.5 pr-3 text-slate-300">{laneText}</td>}
                                                    <td className="py-1.5 pr-3">
                                                        <span className="font-medium text-white">{site.label}</span>
                                                        {(site.tautomer_hse_fraction != null || site.tautomer_hsd_fraction != null) && (
                                                            <span className="ml-1.5 text-[11px] text-slate-400">
                                                                HSE {site.tautomer_hse_fraction != null ? site.tautomer_hse_fraction.toFixed(2) : 'n/a'} / HSD {site.tautomer_hsd_fraction != null ? site.tautomer_hsd_fraction.toFixed(2) : 'n/a'}
                                                            </span>
                                                        )}
                                                    </td>
                                                    <td className="py-1.5 pr-3">
                                                        {site.protonated_fraction != null
                                                            ? (site.block_sem != null ? `${site.protonated_fraction.toFixed(3)} ± ${site.block_sem.toFixed(3)}` : site.protonated_fraction.toFixed(3))
                                                            : 'n/a'}
                                                    </td>
                                                    <td className="py-1.5 pr-3">{site.transition_count}</td>
                                                    <td className="py-1.5 pr-3">{site.mean_lambda != null ? site.mean_lambda.toFixed(3) : 'n/a'}</td>
                                                    <td className="py-1.5">{(site.unphysical_fraction * 100).toFixed(1)}%</td>
                                                </tr>
                                            ))}
                                        </tbody>
                                    </table>
                                </div>
                            ) : (
                                <p className="text-xs text-slate-400">No titratable sites reported.</p>
                            )}
                        </div>
                    )}
                </div>
            )}
            <div className="grid gap-4 xl:grid-cols-2">
                <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                    <h2 className="mb-3 font-semibold text-white">{hasWindows ? 'Window / replicate comparison' : 'Replica comparison'}</h2>{hasWindows && <p className="text-xs text-slate-400">Execution lanes retain window and replicate identity; biased windows are not independent replica estimates.</p>}
                    {reports.some((report) => report.status === 'completed') ? <InspectablePlot figureLabel={hasWindows ? 'Window / replicate comparison' : 'Replica comparison'} data={replicaTrace} layout={{ ...layout, xaxis: { title: { text: 'Replica' }, gridcolor: '#334155' }, yaxis: { title: { text: `Final ${structuralLabel.toLowerCase()} RMSD (Å)` }, gridcolor: '#334155' } }} config={{ responsive: true, displaylogo: false }} useResizeHandler className="w-full" /> : <div className="py-16 text-center text-slate-400">No completed replica analysis is available.</div>}
                </div>
                <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4">
                    <h2 className="mb-3 font-semibold text-white">Replica QC provenance</h2>
                    <div className="space-y-2">{summaryData?.replicas.map((replica) => <div key={replica.replica} className="rounded-lg border border-slate-800 bg-slate-950/60 p-3 text-sm"><div className="flex justify-between"><span className="font-medium text-white">{laneLabel(replica.replica)}</span><span className="text-slate-300">{replica.status}</span></div><div className="mt-1 text-xs text-slate-400">{replica.engine.name ?? 'unknown engine'} {replica.engine.version ?? ''} · {replica.engine.platform ?? 'unknown platform'}</div><div className="mt-1 text-xs text-slate-500">{Object.entries(replica.performance).length ? Object.entries(replica.performance).map(([key, value]) => `${key}: ${value}`).join(' · ') : 'No bounded engine performance metrics reported'}</div></div>)}</div>
                </div>
            </div>
            <details className="rounded-xl border border-slate-700 bg-slate-900/60 p-3"><summary className="cursor-pointer text-sm font-medium">Native artifacts ({(artifacts.isError ? [] : artifacts.data?.data.artifacts ?? []).length})</summary>
                <div className="mt-2 space-y-2">
                    {(artifacts.isError ? [] : artifacts.data?.data.artifacts ?? []).map(item => <a key={item.id} href={resolveApiResourceUrl(item.content_url)} className="block text-xs text-cyan-300 underline">{item.name} · {item.id}</a>)}
                </div>
            </details>
        </section>
    );
}
