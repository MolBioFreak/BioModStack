import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
    fetchOntInstrumentRunLive,
    fetchOntPositionActiveRunLive,
    fetchOntPositionActiveRunOutputFiles,
    fetchOntPositionActiveRunUntil,
    fetchOntRunOutputFiles,
    fetchOntRunUntil,
    pauseOntInstrumentRun,
    pauseOntPositionActiveRun,
    resumeOntInstrumentRun,
    resumeOntPositionActiveRun,
    stopOntInstrumentRun,
    stopOntPositionActiveRun,
    triggerOntPositionActiveRunMuxScan,
    triggerOntRunMuxScan,
    updateOntPositionActiveRunUntil,
    updateOntRunUntil,
    type OntRunLive,
    type OntStopDataAction,
} from '../../lib/api';
import {
    OntRunExtendedChartsGrid,
    OntRunLiveSummaryTables,
    OntRunOutputBrowserPanel,
    OntRunStopPopover,
    OntRunUntilEditorPanel,
} from './OntRunLiveExtendedPanels';
import {
    BarcodeReads,
    CumulativeOutput,
    PoreActivity,
    ReadLengths,
} from './OntRunLivePrimaryCharts';
import { ChannelPoreMap } from './OntRunLiveTelemetryCharts';
import {
    bases,
    count,
    criteriaToDraft,
    draftToCriteria,
    emptyRunUntilDraft,
    errorDetail,
    formatBytes,
    formatPhaseLabel,
    percent,
    runTime,
    type RunUntilDraft,
} from './ontRunLiveHelpers';

export interface OntRunLiveStatsProps {
    runId?: string;
    position?: string;
    mode?: 'active' | 'completed' | 'external';
    title?: string;
    runStatus?: string;
    canStop?: boolean;
    onRunMutated?: () => void;
    onOpenReport?: () => void;
    onAdoptRun?: () => void;
    adoptingRun?: boolean;
}

/** Live or completed reads, basecalled yield, MinKNOW graphs, pore map, and mid-run controls. */
export default function OntRunLiveStats({
    runId,
    position,
    mode: explicitMode,
    title,
    runStatus,
    canStop,
    onRunMutated,
    onOpenReport,
    onAdoptRun,
    adoptingRun,
}: OntRunLiveStatsProps) {
    const mode = explicitMode ?? (position && !runId ? 'external' : 'active');
    const queryClient = useQueryClient();
    const [showChannelMap, setShowChannelMap] = useState(false);
    const [showOutputBrowser, setShowOutputBrowser] = useState(false);
    const [outputSubpath, setOutputSubpath] = useState('');
    const [showRunUntilEditor, setShowRunUntilEditor] = useState(false);
    const [showStopPopover, setShowStopPopover] = useState(false);
    const [stopDataAction, setStopDataAction] = useState<OntStopDataAction>('default');
    const [actionMessage, setActionMessage] = useState('');
    const [stopDraft, setStopDraft] = useState<RunUntilDraft>(emptyRunUntilDraft);
    const [pauseDraft, setPauseDraft] = useState<RunUntilDraft>(emptyRunUntilDraft);

    const liveKey = mode === 'external'
        ? ['ont-position-active-run-live', position, showChannelMap]
        : ['ont-instrument-run-live', runId, showChannelMap];

    const live = useQuery({
        queryKey: liveKey,
        queryFn: async () => {
            if (mode === 'external' && position) {
                return (await fetchOntPositionActiveRunLive(position, showChannelMap ? { includeChannels: true } : undefined)).data;
            }
            if (!runId) throw new Error('Run ID is required');
            // Preserve exact 1-arg call signature when pore map is not requested.
            return (showChannelMap
                ? await fetchOntInstrumentRunLive(runId, { includeChannels: true })
                : await fetchOntInstrumentRunLive(runId)).data;
        },
        enabled: mode === 'external' ? Boolean(position) : Boolean(runId),
        retry: false,
        refetchInterval: mode === 'completed' ? false : 15000,
    });

    const runUntilQuery = useQuery({
        queryKey: mode === 'external' ? ['ont-position-active-run-until', position] : ['ont-run-until', runId],
        queryFn: async () => {
            if (mode === 'external' && position) return (await fetchOntPositionActiveRunUntil(position)).data;
            if (!runId) throw new Error('Run ID is required');
            return (await fetchOntRunUntil(runId)).data;
        },
        enabled: showRunUntilEditor && (mode === 'external' ? Boolean(position) : Boolean(runId)),
        retry: false,
    });

    const outputFilesQuery = useQuery({
        queryKey: mode === 'external'
            ? ['ont-position-active-run-output-files', position, outputSubpath]
            : ['ont-run-output-files', runId, outputSubpath],
        queryFn: async () => {
            if (mode === 'external' && position) {
                return (await fetchOntPositionActiveRunOutputFiles(position, outputSubpath ? { subpath: outputSubpath } : undefined)).data;
            }
            if (!runId) throw new Error('Run ID is required');
            return (await fetchOntRunOutputFiles(runId, outputSubpath ? { subpath: outputSubpath } : undefined)).data;
        },
        enabled: showOutputBrowser && (mode === 'external' ? Boolean(position) : Boolean(runId)),
        retry: false,
    });

    const data: OntRunLive | undefined = live.data;

    useEffect(() => {
        if (!showRunUntilEditor) return;
        const source = runUntilQuery.data ?? data?.run_until;
        if (source) {
            setStopDraft(criteriaToDraft(source.stop_criteria));
            setPauseDraft(criteriaToDraft(source.pause_criteria));
        }
    }, [showRunUntilEditor, runUntilQuery.data, data?.run_until]);

    const afterMutation = (msg: string) => {
        setActionMessage(msg);
        void queryClient.invalidateQueries({ queryKey: liveKey });
        onRunMutated?.();
    };

    const pauseMutation = useMutation({
        mutationFn: async () => {
            if (mode === 'external' && position) return (await pauseOntPositionActiveRun(position)).data;
            if (!runId) throw new Error('Run ID required');
            return (await pauseOntInstrumentRun(runId)).data;
        },
        onSuccess: () => afterMutation('Pause request sent to MinKNOW.'),
        onError: (err) => setActionMessage(errorDetail(err, 'Could not pause run.')),
    });

    const resumeMutation = useMutation({
        mutationFn: async () => {
            if (mode === 'external' && position) return (await resumeOntPositionActiveRun(position)).data;
            if (!runId) throw new Error('Run ID required');
            return (await resumeOntInstrumentRun(runId)).data;
        },
        onSuccess: () => afterMutation('Resume request sent to MinKNOW.'),
        onError: (err) => setActionMessage(errorDetail(err, 'Could not resume run.')),
    });

    const muxScanMutation = useMutation({
        mutationFn: async () => {
            if (mode === 'external' && position) return (await triggerOntPositionActiveRunMuxScan(position)).data;
            if (!runId) throw new Error('Run ID required');
            return (await triggerOntRunMuxScan(runId)).data;
        },
        onSuccess: () => afterMutation('Mux scan triggered in MinKNOW.'),
        onError: (err) => setActionMessage(errorDetail(err, 'Could not trigger mux scan.')),
    });

    const stopMutation = useMutation({
        mutationFn: async (action: OntStopDataAction) => {
            if (mode === 'external' && position) return (await stopOntPositionActiveRun(position, action)).data;
            if (!runId) throw new Error('Run ID required');
            return (await stopOntInstrumentRun(runId, action)).data;
        },
        onSuccess: () => {
            setShowStopPopover(false);
            afterMutation('Stop sent to MinKNOW. Data collected so far is kept.');
        },
        onError: (err) => setActionMessage(errorDetail(err, 'Could not stop run.')),
    });

    const runUntilMutation = useMutation({
        mutationFn: async () => {
            const payload = {
                stop_criteria: draftToCriteria(stopDraft) ?? {},
                pause_criteria: draftToCriteria(pauseDraft) ?? {},
            };
            if (mode === 'external' && position) return (await updateOntPositionActiveRunUntil(position, payload)).data;
            if (!runId) throw new Error('Run ID required');
            return (await updateOntRunUntil(runId, payload)).data;
        },
        onSuccess: () => {
            setShowRunUntilEditor(false);
            afterMutation('Run-Until criteria updated in MinKNOW.');
        },
        onError: (err) => setActionMessage(errorDetail(err, 'Could not update Run-Until criteria.')),
    });

    const heading = title ?? (
        mode === 'completed'
            ? `Completed run telemetry · ${runId}`
            : mode === 'external'
                ? `Active MinKNOW run on ${position}`
                : `Live run ${runId}`
    );

    if (!data?.available || !data.totals) {
        return (
            <div data-testid="ont-run-live" className="rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-4 text-xs text-[var(--text-secondary)]">
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <h3 className="text-sm font-semibold uppercase tracking-wide">{heading}</h3>
                    <div className="flex flex-wrap items-center gap-1.5">
                        {onAdoptRun ? (
                            <button
                                type="button"
                                disabled={adoptingRun}
                                onClick={onAdoptRun}
                                className="rounded-md bg-[var(--accent-primary)] px-2.5 py-1 text-xs font-semibold text-[var(--text-on-accent)] disabled:opacity-50"
                            >
                                {adoptingRun ? 'Attaching…' : 'Attach to BMS Project'}
                            </button>
                        ) : null}
                        {onOpenReport ? (
                            <button
                                type="button"
                                onClick={onOpenReport}
                                className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                            >
                                View Report
                            </button>
                        ) : null}
                    </div>
                </div>
                <p className="mt-1">
                    {live.isLoading
                        ? 'Reading live numbers from MinKNOW…'
                        : mode === 'completed'
                            ? 'MinKNOW has no stored telemetry summary for this run.'
                            : 'MinKNOW has no live numbers for this run yet.'}
                </p>
            </div>
        );
    }

    const totals = data.totals;
    const called = data.fraction_basecalled ?? 0;
    const skipped = data.fraction_skipped ?? 0;
    const waiting = Math.max(0, 1 - called - skipped);
    const passReads = totals.basecalled_pass_read_count;
    const basecalledN50 = typeof data.read_length_n50?.basecalled_n50 === 'number'
        && Number.isFinite(data.read_length_n50.basecalled_n50)
        && data.read_length_n50.basecalled_n50 > 0
        ? data.read_length_n50.basecalled_n50
        : null;
    const estimatedN50 = typeof data.read_length_n50?.estimated_n50 === 'number'
        && Number.isFinite(data.read_length_n50.estimated_n50)
        && data.read_length_n50.estimated_n50 > 0
        ? data.read_length_n50.estimated_n50
        : null;
    const liveN50 = basecalledN50 ?? estimatedN50;
    const liveN50Source = basecalledN50 != null ? 'basecalled' : 'estimated';
    const hasLiveN50 = liveN50 != null;
    const barcodes = [...(data.barcodes ?? [])].sort((a, b) =>
        Number(a.barcode === 'unclassified') - Number(b.barcode === 'unclassified') || a.barcode.localeCompare(b.barcode));

    const effectiveStatus = (runStatus ?? data.status ?? '').toLowerCase();
    const isPaused = effectiveStatus === 'paused' || data.protocol_phase === 'PHASE_PAUSED';
    const isStopping = effectiveStatus === 'stopping';
    const phaseLabel = formatPhaseLabel(data.protocol_phase);
    const etaSeconds = data.run_until?.eta_seconds;
    const canShowMidRunControls = mode !== 'completed' && !isStopping;
    const anyMutationPending = pauseMutation.isPending || resumeMutation.isPending || muxScanMutation.isPending || stopMutation.isPending;

    const charts = data.charts;
    const hasExtendedCharts = Boolean(
        charts?.q_scores?.buckets?.length
        || charts?.q_accuracy?.buckets?.length
        || charts?.q_score_boxplots?.length
        || charts?.speed_boxplots?.length
        || charts?.temperature?.length
        || charts?.bias_voltages?.length,
    );

    return (
        <div data-testid="ont-run-live" className="space-y-3 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-4 text-xs text-[var(--text-secondary)]">
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-sm font-semibold uppercase tracking-wide text-[var(--text-primary)]">{heading}</h3>
                    {phaseLabel ? (
                        <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${
                            isPaused
                                ? 'border-[color-mix(in_srgb,var(--warning)_45%,transparent)] bg-[color-mix(in_srgb,var(--warning)_12%,transparent)] text-[var(--warning)]'
                                : 'border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_10%,transparent)] text-[var(--accent-primary)]'
                        }`}>
                            {phaseLabel}
                        </span>
                    ) : null}
                    {typeof etaSeconds === 'number' && etaSeconds >= 0 ? (
                        <span className="rounded-full border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-0.5 text-[10px] font-medium text-[var(--text-primary)]">
                            ETA {runTime(etaSeconds)}
                        </span>
                    ) : null}
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                    {canShowMidRunControls && isPaused ? (
                        <button
                            type="button"
                            disabled={anyMutationPending}
                            onClick={() => resumeMutation.mutate()}
                            className="rounded-md bg-[var(--accent-primary)] px-2.5 py-1 text-xs font-semibold text-[var(--text-on-accent)] disabled:opacity-50"
                        >
                            {resumeMutation.isPending ? 'Resuming…' : 'Resume'}
                        </button>
                    ) : null}
                    {canShowMidRunControls && !isPaused && data.can_pause ? (
                        <button
                            type="button"
                            disabled={anyMutationPending}
                            onClick={() => {
                                if (window.confirm('Pause this MinKNOW sequencing run?')) pauseMutation.mutate();
                            }}
                            className="rounded-md border border-[color-mix(in_srgb,var(--warning)_45%,transparent)] px-2.5 py-1 text-xs font-semibold text-[var(--warning)] hover:bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] disabled:opacity-50"
                        >
                            {pauseMutation.isPending ? 'Pausing…' : 'Pause'}
                        </button>
                    ) : null}
                    {canShowMidRunControls && data.can_trigger_mux_scan ? (
                        <button
                            type="button"
                            disabled={anyMutationPending}
                            onClick={() => {
                                if (window.confirm('Trigger a manual mux scan on this flow cell now?')) muxScanMutation.mutate();
                            }}
                            className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                        >
                            {muxScanMutation.isPending ? 'Scanning…' : 'Mux Scan'}
                        </button>
                    ) : null}
                    {canShowMidRunControls ? (
                        <button
                            type="button"
                            onClick={() => setShowRunUntilEditor((prev) => !prev)}
                            className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                        >
                            {showRunUntilEditor ? 'Close Run-Until' : 'Edit Run-Until'}
                        </button>
                    ) : null}
                    {canShowMidRunControls && (mode === 'external' || canStop) ? (
                        <button
                            type="button"
                            disabled={anyMutationPending}
                            onClick={() => setShowStopPopover((prev) => !prev)}
                            className="rounded-md border border-[color-mix(in_srgb,var(--error)_45%,transparent)] px-2.5 py-1 text-xs font-semibold text-[var(--error)] hover:bg-[color-mix(in_srgb,var(--error)_10%,transparent)] disabled:opacity-50"
                        >
                            Stop options
                        </button>
                    ) : null}
                    <button
                        type="button"
                        onClick={() => setShowChannelMap((prev) => !prev)}
                        className={`rounded-md border px-2.5 py-1 text-xs font-medium transition ${
                            showChannelMap
                                ? 'border-[var(--accent-primary)] bg-[color-mix(in_srgb,var(--accent-primary)_12%,transparent)] text-[var(--accent-primary)]'
                                : 'border-[var(--border-primary)] bg-[var(--bg-secondary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]'
                        }`}
                    >
                        {showChannelMap ? 'Hide Pore Map' : 'Pore Map'}
                    </button>
                    <button
                        type="button"
                        onClick={() => setShowOutputBrowser((prev) => !prev)}
                        className={`rounded-md border px-2.5 py-1 text-xs font-medium transition ${
                            showOutputBrowser
                                ? 'border-[var(--accent-primary)] bg-[color-mix(in_srgb,var(--accent-primary)_12%,transparent)] text-[var(--accent-primary)]'
                                : 'border-[var(--border-primary)] bg-[var(--bg-secondary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]'
                        }`}
                    >
                        {showOutputBrowser ? 'Hide Output Files' : 'Output Files'}
                    </button>
                    {onAdoptRun ? (
                        <button
                            type="button"
                            disabled={adoptingRun}
                            onClick={onAdoptRun}
                            className="rounded-md bg-[var(--accent-primary)] px-2.5 py-1 text-xs font-semibold text-[var(--text-on-accent)] disabled:opacity-50"
                        >
                            {adoptingRun ? 'Attaching…' : 'Attach to BMS Project'}
                        </button>
                    ) : null}
                    {onOpenReport ? (
                        <button
                            type="button"
                            onClick={onOpenReport}
                            className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                        >
                            View Report
                        </button>
                    ) : null}
                </div>
            </div>

            {actionMessage ? (
                <p className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-1.5 text-xs text-[var(--text-primary)]">
                    {actionMessage}
                </p>
            ) : null}

            {showStopPopover ? (
                <OntRunStopPopover
                    stopDataAction={stopDataAction}
                    onChangeAction={setStopDataAction}
                    isPending={stopMutation.isPending}
                    onConfirmStop={() => {
                        if (window.confirm('Stop this sequencing run in MinKNOW? Data collected so far is kept.')) {
                            stopMutation.mutate(stopDataAction);
                        }
                    }}
                    onCancel={() => setShowStopPopover(false)}
                />
            ) : null}

            {showRunUntilEditor ? (
                <OntRunUntilEditorPanel
                    isFetching={runUntilQuery.isFetching}
                    stopDraft={stopDraft}
                    setStopDraft={setStopDraft}
                    pauseDraft={pauseDraft}
                    setPauseDraft={setPauseDraft}
                    isPending={runUntilMutation.isPending}
                    onApply={() => runUntilMutation.mutate()}
                    onCancel={() => setShowRunUntilEditor(false)}
                />
            ) : null}

            <dl className={`grid gap-2 sm:grid-cols-2 ${hasLiveN50 ? 'lg:grid-cols-5' : 'lg:grid-cols-4'}`}>
                <div><dt>Reads</dt><dd className="text-base font-semibold text-[var(--text-primary)]">{count(totals.read_count)}</dd></div>
                <div><dt>Estimated bases</dt><dd className="text-base font-semibold text-[var(--text-primary)]">{bases(totals.estimated_selected_bases)}</dd></div>
                {hasLiveN50 ? (
                    <div data-testid="ont-live-n50"><dt>Read N50 ({liveN50Source})</dt><dd className="text-base font-semibold text-[var(--text-primary)]">{bases(Math.round(liveN50))}</dd></div>
                ) : null}
                {data.basecalling_enabled ? <>
                    <div><dt>Basecalled, passed</dt><dd className="text-base font-semibold text-[var(--text-primary)]">{count(passReads)} reads, {bases(totals.basecalled_pass_bases)}</dd></div>
                    <div><dt>Basecalled, failed</dt><dd className="text-base font-semibold text-[var(--text-primary)]">{count(totals.basecalled_fail_read_count)} reads, {bases(totals.basecalled_fail_bases)}</dd></div>
                </> : <div className="sm:col-span-2"><dt>Basecalling</dt><dd className="text-[var(--text-primary)]">Off for this run.</dd></div>}
            </dl>
            {data.writer_throughput ? (
                <div className="flex flex-wrap items-center gap-x-4 gap-y-1 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-1.5 text-[11px]">
                    <span className="font-semibold text-[var(--text-primary)]">Writer throughput</span>
                    <span>Written: <strong className="text-[var(--text-primary)]">{formatBytes(data.writer_throughput.bytes_written)}</strong></span>
                    <span>Reads written: <strong className="text-[var(--text-primary)]">{count(data.writer_throughput.reads_written)}</strong></span>
                    {typeof data.writer_throughput.bytes_to_write_produced === 'number' ? (
                        <span>Produced: <strong className="text-[var(--text-primary)]">{formatBytes(data.writer_throughput.bytes_to_write_produced)}</strong></span>
                    ) : null}
                    {typeof data.writer_throughput.bytes_to_write_failed === 'number' && data.writer_throughput.bytes_to_write_failed > 0 ? (
                        <span className="text-rose-500">Failed: <strong>{formatBytes(data.writer_throughput.bytes_to_write_failed)}</strong></span>
                    ) : null}
                    {typeof data.writer_throughput.files_written === 'number' ? (
                        <span>Files written: <strong className="text-[var(--text-primary)]">{count(data.writer_throughput.files_written)}</strong></span>
                    ) : null}
                </div>
            ) : null}
            {data.basecalling_enabled && typeof data.fraction_basecalled === 'number'
                ? <p>Basecalling progress: {percent(called)} of reads finished{skipped > 0 ? `, ${percent(skipped)} skipped` : ''}, {percent(waiting)} still waiting.</p> : null}
            {(data.acquisition_count ?? 1) > 1
                ? <p>MinKNOW split this run into {data.acquisition_count} acquisitions. The totals and barcode table cover all of them; basecalling progress and the graphs cover the latest one.</p> : null}
            {data.channels
                ? <p>Channel time in the latest full minute: {percent(data.channels.sequencing_fraction)} sequencing, {percent(data.channels.open_pore_fraction)} open pore, {percent(data.channels.other_fraction)} other.</p> : null}

            <div className="grid gap-3 lg:grid-cols-2" data-testid="ont-run-live-charts">
                {charts?.pore_activity.length ? <PoreActivity rows={charts.pore_activity} /> : null}
                {charts?.cumulative.length ? <CumulativeOutput points={charts.cumulative} /> : null}
                {charts?.read_lengths?.buckets.length ? <ReadLengths lengths={charts.read_lengths} /> : null}
                {barcodes.length ? <BarcodeReads barcodes={barcodes} /> : null}
            </div>

            {hasExtendedCharts && charts ? <OntRunExtendedChartsGrid charts={charts} /> : null}

            {showChannelMap ? (
                data.channel_map?.channels?.length ? (
                    <ChannelPoreMap channelMap={data.channel_map} />
                ) : (
                    <div className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]">
                        {live.isFetching ? 'Loading channel pore map from MinKNOW…' : 'MinKNOW has no channel pore map data for this run.'}
                    </div>
                )
            ) : null}

            {showOutputBrowser ? (
                <OntRunOutputBrowserPanel
                    data={outputFilesQuery.data}
                    isFetching={outputFilesQuery.isFetching}
                    error={outputFilesQuery.error ? errorDetail(outputFilesQuery.error, 'Could not list output files.') : null}
                    onNavigate={(nextSubpath) => setOutputSubpath(nextSubpath)}
                    onRefresh={() => void outputFilesQuery.refetch()}
                />
            ) : null}

            <OntRunLiveSummaryTables data={data} barcodes={barcodes} passReads={passReads} />
        </div>
    );
}
