import type { MolecularDynamicsAnalysisOptions, MolecularDynamicsNativeStage } from '../../components/molecularDynamicsUiState';
import { api } from './http';
import type { StatsRunRef } from './proteinAnalytics';

export interface MDArtifact {
    id: string;
    replica: number;
    window_id?: string | null; replicate_index?: number | null; stage?: string; step?: number | null;
    name: string;
    bytes: number;
    sha256: string;
    semantic_role: 'analysis_topology' | 'analysis_trajectory' | 'representative_structure' | 'trajectory_frame_map' | 'atom_order_manifest' | 'pull_coordinates' | 'production_tpr' | null;
    atom_order_identity: string | null;
    selection_method?: string | null;
    source_frame?: number | null;
    time_ps?: number | null;
    source_trajectory_sha256?: string | null;
    format: string;
    content_url: string;
}

export interface MDSummary {
    schema: 'bms.md.summary.v1';
    job_id: string;
    status: string;
    result_state: 'partial' | 'completed' | null;
    dynamics_state?: string | null; analysis_state?: string | null; analysis_error?: { code: string; message: string } | null;
    protocol?: { schema?: string; stages?: MolecularDynamicsNativeStage[]; [key: string]: unknown };
    source: 'validated_job_owned_manifests';
    bounded: true;
    aggregate_manifest_sha256: string;
    replica_count: number;
    artifact_count: number;
    replicas: Array<{ replica: number; window_id?: string | null; replicate_index?: number | null; status: string; publication_errors?: Record<string, string>; engine: { name?: string; version?: string; platform?: string }; performance: Record<string, number> }>;
    // Analysis availability is owned by the independent analysis endpoint.
    trajectory_playback: { supported: false; reason: string; error?: { code: string; message: string } } | {
        supported: true;
        replicas: Array<{
            replica: number;
            window_id?: string | null; replicate_index?: number | null;
            trajectory_sha256: string;
            frame_map_artifact_id: string;
            frame_count: number;
            first_source_frame: number;
            last_source_frame: number;
            first_time_ps: number;
            last_time_ps: number;
        }>;
    };
}

export interface MDTrajectoryFrameMap {
    schema: 'bms.md.trajectory-frame-map.v1';
    replica: number;
    window_id?: string | null; replicate_index?: number | null; stage?: string;
    trajectory_sha256: string;
    frames: Array<{ display_frame: number; source_frame: number; time_ps: number; step: number }>;
}

export interface MDAnalysisPoint {
    replica: number;
    time_ps: number;
    source_frame: number;
    rmsd_angstrom: number;
    radius_of_gyration_angstrom: number;
}

export interface MDPullCoordinateReport {
    coordinate: number; column: number; label: string; unit: string; groups: string[]; window?: string | null; replica: number; sample_count?: number;
    dimension: 1; time_unit: 'ps'; points: Array<{ time_ps: number; value: number }>;
    histogram: { edges: number[]; counts: number[]; sample_count: number; normalization: 'count' };
}

export interface MDWhamReport {
    status: 'completed' | 'failed'; dimension: 1; method: 'gmx_wham'; scope: 'selected_coordinate_across_windows';
    coordinate_unit: string; energy_unit: 'kJ/mol'; request: NonNullable<MolecularDynamicsAnalysisOptions['wham']>;
    inputs: Array<Record<string, unknown>>; returncode?: number; error?: { code: string; message: string };
    points?: Array<{ coordinate: number; pmf_kj_mol: number }>;
    histograms?: { columns: NonNullable<MolecularDynamicsAnalysisOptions['wham']>['windows']; rows: number[][] };
}

export interface MDCphmdSiteReport {
    site_index: number;
    label: string;
    resname: string;
    resid: number | null;
    chain: string;
    sample_count: number;
    protonated_count: number;
    deprotonated_count: number;
    unphysical_count: number;
    protonated_fraction: number | null;
    deprotonated_fraction: number | null;
    unphysical_fraction: number;
    transition_count: number;
    mean_lambda: number | null;
    block_sem: number | null;
    tautomer_hse_fraction?: number | null;
    tautomer_hsd_fraction?: number | null;
    points?: Array<{ time_ps: number; lambda_p: number }>;
}

export interface MDCphmdReplicaReport {
    schema: 'bms.md.cphmd-analysis.v1';
    backend: 'phbuilder' | 'fmm';
    ph: number;
    cutoff_deprotonated?: number;
    cutoff_protonated?: number;
    discard_fraction?: number;
    sites: MDCphmdSiteReport[];
}

export interface MDCphmdTitrationPoint {
    ph: number;
    protonated_fraction: number;
    sem: number | null;
    n_replicates: number;
}

export interface MDCphmdTitrationSite {
    site_index: number;
    label: string;
    resname: string;
    resid: number | null;
    chain: string;
    pka: number | null;
    pka_stderr: number | null;
    hill_n: number | null;
    hill_n_stderr: number | null;
    pka_fixed_hill: number | null;
    pka_fixed_hill_stderr: number | null;
    r_squared: number | null;
    fit_status: 'fitted' | 'monotonic_outside_range' | 'insufficient_points' | 'failed';
    points: MDCphmdTitrationPoint[];
}

export interface MDCphmdTitrationReport {
    schema: 'bms.md.cphmd-titration.v1';
    status: 'completed' | 'insufficient_windows' | 'failed';
    backend: 'phbuilder' | 'fmm' | null;
    ph_values: number[];
    sites: MDCphmdTitrationSite[];
}

export interface MDAnalysisReplicaReport {
    schema: 'bms.md.analysis.v1';
    status: 'completed' | 'failed' | 'not_applicable';
    method?: string; selection?: string | null; reason?: string;
    window_id?: string | null; replicate_index?: number | null;
    observables?: Record<string, string>; specialized_analyzers?: Array<{ analyzer_id: string; status: string; reason?: string; definition?: string; selection_a?: string; selection_b?: string; cutoff_angstrom?: number; points?: Array<{ time_ps: number; source_frame: number; minimum_distance_angstrom: number; contact_count: number }> }>;
    pull_coordinates?: MDPullCoordinateReport[];
    pull_source?: { sha256: string; path: string }; pull_error?: { code: string; message: string };
    constant_ph?: MDCphmdReplicaReport | null;
    replica?: number;
    points?: MDAnalysisPoint[];
    residue_metrics?: Array<{ segid: string; resid: number; resname: string; backbone_rmsf_angstrom?: number; backbone_atom_count?: number; rmsf_angstrom?: number; atom_count?: number }>;
    block_statistics?: Array<{ block: number; count: number; mean_rmsd_angstrom: number; mean_radius_of_gyration_angstrom: number }>;
    summary?: { count: number; min: number; mean: number; max: number; final: number };
    failure?: { code: string; message: string };
    inputs: { manifest_sha256: string | null; topology_sha256?: string; trajectory_sha256?: string; atom_order_identity?: string };
}

export interface MDConvergenceBlockCurvePoint {
    block_size: number;
    n_blocks?: number | null;
    block_sem: number;
    sem_error?: number | null;
}

export interface MDConvergenceReplica {
    replica: number | null;
    n_frames?: number | null;
    std?: number | null;
    tau_int?: number | null;
    tau_int_frames?: number | null;
    statistical_inefficiency?: number | null;
    effective_sample_size?: number | null;
    block_sem?: number | null;
    naive_sem?: number | null;
    geweke_z?: number | null;
    geweke_p_value?: number | null;
    changepoint_time_ps?: number | null;
    equilibrated_after_index?: number | null;
    drift_slope_angstrom_per_ps?: number | null;
    drift_p_value?: number | null;
    converged?: boolean | null;
    convergence_caveat?: string | null;
    stats_run?: StatsRunRef | null;
    block_curve?: MDConvergenceBlockCurvePoint[] | null;
    acf_lags?: number[] | null;
}

export interface MDConvergenceDiagnostics {
    minimum_frames?: number;
    status?: 'available' | 'unavailable' | 'failed';
    reason?: string | null;
    stats_backend?: string;
    stats_tool_id?: string;
    stats_method_version?: string | null;
    stats_run?: StatsRunRef | null;
    stats_runs?: StatsRunRef[];
    analysis_run_id?: string | null;
    stale?: boolean;
    errors?: Array<{ replica?: number | null; error: string }>;
    replicas: MDConvergenceReplica[];
}

export interface MDAnalysisReportSet {
    schema: 'bms.md.analysis-report-set.v1';
    job_id: string;
    status: 'absent' | 'partial' | 'completed' | 'failed';
    bounded: true;
    wham?: MDWhamReport | null;
    cphmd_titration?: MDCphmdTitrationReport | null;
    collection?: { status: string | null; completed_analysis_children: number | null; failed_analysis_children: number | null; cancelled_analysis_children: number | null; collection_errors?: Array<{ code: string; message: string }> | null } | null;
    execution?: Array<{ replica: number; job_id: string; status: string; error?: string | { code?: string; message: string } | null }>;
    replica_states: Array<{ replica: number; status: 'absent' | 'completed' | 'failed' | 'not_applicable' }>;
    reports: MDAnalysisReplicaReport[];
    ensemble: {
        statistical_unit: 'replica';
        frame_pooling: false;
        completed_replicas: number;
        mean_of_replica_mean_rmsd_angstrom: number | null;
        sample_stdev_of_replica_mean_rmsd_angstrom: number | null;
        mean_of_replica_final_rmsd_angstrom: number | null;
        sample_stdev_of_replica_final_rmsd_angstrom: number | null;
    };
    convergence_diagnostics?: MDConvergenceDiagnostics | null;
    evidence: { status: 'insufficient_evidence'; reason: string; frames_are_independent_replicates: false };
    retry: { eligible: boolean; active: boolean; reason: string };
}

/** Validate numeric plotting data without projecting away native result fields. */
export function parseMDAnalysisReportSet(value: unknown): MDAnalysisReportSet {
    const fail = () => { throw new Error('Invalid MD analysis report response.'); };
    const record = (v: unknown): Record<string, unknown> => !v || typeof v !== 'object' || Array.isArray(v) ? fail() : v as Record<string, unknown>;
    const array = (v: unknown): unknown[] => Array.isArray(v) ? v : fail();
    const number = (v: unknown) => { if (typeof v !== 'number' || !Number.isFinite(v)) fail(); };
    const string = (v: unknown) => { if (typeof v !== 'string') fail(); };
    const error = (v: unknown) => { const e = record(v); string(e.message); if (e.code !== undefined) string(e.code); };
    const root = record(value);
    if (root.schema !== 'bms.md.analysis-report-set.v1' || root.bounded !== true || !['absent', 'partial', 'completed', 'failed'].includes(String(root.status))) fail();
    string(root.job_id);
    array(root.replica_states).forEach(v => { const r = record(v); number(r.replica); if (!['absent', 'completed', 'failed', 'not_applicable'].includes(String(r.status))) fail(); });
    array(root.reports).forEach(v => {
        const r = record(v);
        if (r.schema !== 'bms.md.analysis.v1' || !['completed', 'failed', 'not_applicable'].includes(String(r.status))) fail();
        record(r.inputs);
        if (r.selection !== undefined && r.selection !== null) string(r.selection);
        if (r.method !== undefined) string(r.method);
        if (r.window_id != null) string(r.window_id);
        if (r.replicate_index != null) number(r.replicate_index);
        if (r.specialized_analyzers !== undefined) array(r.specialized_analyzers).forEach(v => {
            const c = record(v); string(c.analyzer_id); string(c.status);
            ['reason', 'definition', 'selection_a', 'selection_b'].forEach(k => { if (c[k] !== undefined) string(c[k]); });
            if (c.cutoff_angstrom !== undefined) number(c.cutoff_angstrom);
            if (c.points !== undefined) array(c.points).forEach(v => { const p = record(v); ['time_ps', 'source_frame', 'minimum_distance_angstrom', 'contact_count'].forEach(k => number(p[k])); });
        });
        if (r.points !== undefined) array(r.points).forEach(v => { const p = record(v); ['replica', 'time_ps', 'source_frame', 'rmsd_angstrom', 'radius_of_gyration_angstrom'].forEach(k => number(p[k])); });
        if (r.residue_metrics !== undefined) array(r.residue_metrics).forEach(v => { const p = record(v); ['segid', 'resname'].forEach(k => string(p[k])); number(p.resid); ['backbone_rmsf_angstrom', 'backbone_atom_count', 'rmsf_angstrom', 'atom_count'].forEach(k => { if (k in p) number(p[k]); }); });
        if (r.pull_coordinates !== undefined) array(r.pull_coordinates).forEach(v => {
            const p = record(v); if (p.dimension !== 1 || p.time_unit !== 'ps') fail();
            ['coordinate', 'column', 'replica'].forEach(k => number(p[k])); ['label', 'unit'].forEach(k => string(p[k]));
            array(p.groups).forEach(string); if (p.window != null) string(p.window);
            if (p.sample_count !== undefined) number(p.sample_count);
            array(p.points).forEach(v => { const q = record(v); number(q.time_ps); number(q.value); });
            const h = record(p.histogram); if (h.normalization !== 'count') fail(); array(h.edges).forEach(number); array(h.counts).forEach(number); number(h.sample_count);
        });
        if (r.constant_ph != null) {
            const cp = record(r.constant_ph);
            if (cp.schema !== 'bms.md.cphmd-analysis.v1' || !['phbuilder', 'fmm'].includes(String(cp.backend))) fail();
            number(cp.ph);
            if ((cp.ph as number) < 0 || (cp.ph as number) > 14) fail();
            ['cutoff_deprotonated', 'cutoff_protonated', 'discard_fraction'].forEach(k => { if (cp[k] !== undefined) number(cp[k]); });
            array(cp.sites).forEach(siteVal => {
                const s = record(siteVal);
                number(s.site_index);
                ['label', 'resname', 'chain'].forEach(k => string(s[k]));
                if (s.resid != null) number(s.resid);
                ['sample_count', 'protonated_count', 'deprotonated_count', 'unphysical_count', 'unphysical_fraction', 'transition_count'].forEach(k => number(s[k]));
                ['protonated_fraction', 'deprotonated_fraction', 'mean_lambda', 'block_sem', 'tautomer_hse_fraction', 'tautomer_hsd_fraction'].forEach(k => {
                    if (s[k] != null) number(s[k]);
                });
                if (s.points !== undefined) array(s.points).forEach(pt => { const q = record(pt); number(q.time_ps); number(q.lambda_p); });
            });
        }
    });
    if (root.wham != null) {
        const w = record(root.wham);
        if (w.dimension !== 1 || w.method !== 'gmx_wham' || w.scope !== 'selected_coordinate_across_windows' || w.energy_unit !== 'kJ/mol' || !['completed', 'failed'].includes(String(w.status))) fail();
        string(w.coordinate_unit); record(w.request); array(w.inputs);
        if (w.points !== undefined) array(w.points).forEach(v => { const p = record(v); number(p.coordinate); number(p.pmf_kj_mol); });
        if (w.histograms !== undefined) { const h = record(w.histograms); array(h.columns); array(h.rows).forEach(row => array(row).forEach(number)); }
    }
    if (root.cphmd_titration != null) {
        const t = record(root.cphmd_titration);
        if (
            t.schema !== 'bms.md.cphmd-titration.v1'
            || !['completed', 'insufficient_windows', 'failed'].includes(String(t.status))
            || (t.backend != null && !['phbuilder', 'fmm'].includes(String(t.backend)))
        ) fail();
        array(t.ph_values).forEach(v => { number(v); if ((v as number) < 0 || (v as number) > 14) fail(); });
        array(t.sites).forEach(siteVal => {
            const s = record(siteVal);
            number(s.site_index);
            ['label', 'resname', 'chain'].forEach(k => string(s[k]));
            if (s.resid != null) number(s.resid);
            if (!['fitted', 'monotonic_outside_range', 'insufficient_points', 'failed'].includes(String(s.fit_status))) fail();
            ['pka', 'pka_stderr', 'hill_n', 'hill_n_stderr', 'pka_fixed_hill', 'pka_fixed_hill_stderr', 'r_squared'].forEach(k => {
                if (s[k] != null) number(s[k]);
            });
            array(s.points).forEach(pt => {
                const q = record(pt);
                number(q.ph);
                number(q.protonated_fraction);
                if (q.sem != null) number(q.sem);
                number(q.n_replicates);
            });
        });
    }
    if (root.collection != null) {
        const c = record(root.collection);
        if (c.collection_errors != null) array(c.collection_errors).forEach(error);
    }
    if (root.execution !== undefined) array(root.execution).forEach(v => { const e = record(v); number(e.replica); string(e.job_id); string(e.status); if (e.error != null) { if (typeof e.error === 'string') string(e.error); else error(e.error); } });
    return value as MDAnalysisReportSet;
}

export const fetchMDSummary = (jobId: string) => api.get<MDSummary>(`/api/jobs/${jobId}/md/summary`);

export const fetchMDArtifacts = (jobId: string) => api.get<{ schema: string; job_id: string; source: string; bounded: true; analysis_error?: { code: string; message: string } | null; artifacts: MDArtifact[] }>(`/api/jobs/${jobId}/md/artifacts`);

export const fetchMDAnalysis = async (jobId: string, options?: { recompute?: boolean }) => {
    const response = await api.get<unknown>(`/api/jobs/${jobId}/md/analysis`, options?.recompute ? { params: { recompute: true } } : undefined);
    return { ...response, data: parseMDAnalysisReportSet(response.data) };
};

export const retryMDAnalysis = (jobId: string) => api.post<{ schema: 'bms.md.analysis-retry.v1'; status: string; created_child_ids: string[]; scheduled_replica_indices?: number[]; remaining_replica_indices?: number[] }>(`/api/jobs/${jobId}/md/analysis/retry`);

export interface MDRunDetail {
    schema: 'bms.md.run-detail.v1'; job_id: string; job_status: string; queue_status: string; phase: string; state_version: number;
    chemistry: { profile_id: string; profile_sha256: string; assurance: string; verification_status: string; requested_scope?: string | null };
    engine: 'gromacs'; replica_count: number; replica_summary: Record<string, number>;
    simulated_time_ps: number; requested_time_ps: number; checkpoint_available: boolean;
    controls_blocked?: boolean;
    pending_retry?: { operation_id: string; expected_state_version: number; replica_index?: number | null } | null;
    allowed_actions: Array<'pause' | 'resume_dynamics' | 'retry_dynamics' | 'cancel' | 'view_logs' | 'reorchestrate' | 'delete_failed_launch'>;
    action_explanations?: Partial<Record<'resume_dynamics' | 'retry_dynamics', string>>;
    replicas: Array<{ id: string; replica_index: number; window_id?: string | null; replicate_index?: number | null; attempt: number; state: string; active: boolean; engine: string; failure: unknown; retry_eligible: boolean }>;
    segments: Array<{ id: string; replica_run_id: string; segment_index: number; state: string; source_segment_id: string | null; source_checkpoint_id: string | null; start_step: number | null; end_step: number | null; start_time_ps: number | null; end_time_ps: number | null }>;
    checkpoints: Array<{ id: string; segment_id: string; logical_role: string; relative_path: string; sha256: string; bytes: number; step: number; time_ps: number }>;
    events: Array<{ id: string; event_type: string; state_version: number; payload: Record<string, unknown>; created_at: string }>;
}

export const fetchMDRun = (jobId: string) => api.get<MDRunDetail>(`/api/molecular-dynamics/runs/${jobId}`);

export const pauseMDRun = (jobId: string, stateVersion: number, idempotencyKey: string) => api.post<MDRunDetail>(`/api/molecular-dynamics/runs/${jobId}/pause`, { expected_state_version: stateVersion, idempotency_key: idempotencyKey });

export const cancelMDRun = (jobId: string, stateVersion: number, idempotencyKey: string) => api.post<MDRunDetail>(`/api/molecular-dynamics/runs/${jobId}/cancel`, { expected_state_version: stateVersion, idempotency_key: idempotencyKey });

export const resumeMDRun = (jobId: string, stateVersion: number, idempotencyKey: string) => api.post(`/api/molecular-dynamics/runs/${jobId}/resume`, { expected_state_version: stateVersion, idempotency_key: idempotencyKey });

export const retryMDDynamics = (jobId: string, replicaIndex: number, stateVersion: number, idempotencyKey: string) => api.post<{ schema: 'bms.md.retry-receipt.v1'; job_id: string; replica_run_id: string; child_job_id: string; replica_index: number; attempt: number }>(`/api/molecular-dynamics/runs/${jobId}/retry`, { replica_index: replicaIndex, expected_state_version: stateVersion, idempotency_key: idempotencyKey });

export const reorchestrateMDRun = (jobId: string, stateVersion: number, idempotencyKey: string) => api.post<{ new_job_id: string }>(`/api/molecular-dynamics/runs/${jobId}/reorchestrate`, { expected_state_version: stateVersion, idempotency_key: idempotencyKey });

export const deleteFailedMDLaunch = (jobId: string, stateVersion: number) => api.delete(`/api/molecular-dynamics/runs/${jobId}/failed-launch`, { data: { expected_state_version: stateVersion } });
