import type { OntRunLive, OntStopDataAction } from '../../lib/api';
import {
    BiasVoltageTimeline,
    BoxplotTimeline,
    SimpleHistogram,
    TemperatureTimeline,
} from './OntRunLiveTelemetryCharts';
import {
    CELL_CLASS,
    bases,
    count,
    percent,
    runTime,
    type RunUntilDraft,
} from './ontRunLiveHelpers';

export function OntRunStopPopover({
    stopDataAction,
    onChangeAction,
    isPending,
    onConfirmStop,
    onCancel,
}: {
    stopDataAction: OntStopDataAction;
    onChangeAction: (action: OntStopDataAction) => void;
    isPending: boolean;
    onConfirmStop: () => void;
    onCancel: () => void;
}) {
    return (
        <div className="space-y-2 rounded-lg border border-[color-mix(in_srgb,var(--error)_40%,transparent)] bg-[color-mix(in_srgb,var(--error)_6%,transparent)] p-3">
            <div className="font-semibold text-[var(--error)]">Stop sequencing run</div>
            <label className="block">
                <span className="text-[11px] font-medium text-[var(--text-primary)]">Data action on stop</span>
                <select
                    aria-label="Stop data action"
                    value={stopDataAction}
                    onChange={(e) => onChangeAction(e.target.value as OntStopDataAction)}
                    className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
                >
                    <option value="default">Default (MinKNOW standard stop)</option>
                    <option value="finish_processing">Finish pending processing before closing</option>
                    <option value="keep_all_data">Stop immediately (keep collected data)</option>
                </select>
            </label>
            <div className="flex flex-wrap gap-2">
                <button
                    type="button"
                    disabled={isPending}
                    onClick={onConfirmStop}
                    className="rounded-md bg-[var(--error)] px-3 py-1.5 text-xs font-semibold text-white disabled:opacity-50"
                >
                    {isPending ? 'Stopping…' : 'Confirm Stop'}
                </button>
                <button
                    type="button"
                    onClick={onCancel}
                    className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-1.5 text-xs text-[var(--text-secondary)]"
                >
                    Cancel
                </button>
            </div>
        </div>
    );
}

export function OntRunUntilEditorPanel({
    isFetching,
    stopDraft,
    setStopDraft,
    pauseDraft,
    setPauseDraft,
    isPending,
    onApply,
    onCancel,
}: {
    isFetching: boolean;
    stopDraft: RunUntilDraft;
    setStopDraft: (draft: RunUntilDraft) => void;
    pauseDraft: RunUntilDraft;
    setPauseDraft: (draft: RunUntilDraft) => void;
    isPending: boolean;
    onApply: () => void;
    onCancel: () => void;
}) {
    return (
        <div className="space-y-3 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
            <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-[var(--text-primary)]">Live Run-Until Criteria</span>
                {isFetching ? <span className="text-[11px]">Loading current targets…</span> : null}
            </div>
            <div className="grid gap-3 md:grid-cols-2">
                {([
                    ['Stop Criteria', stopDraft, setStopDraft],
                    ['Auto-Pause Criteria', pauseDraft, setPauseDraft],
                ] as const).map(([sectionLabel, draft, setDraft]) => (
                    <div key={sectionLabel} className="space-y-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2.5">
                        <div className="font-semibold text-[var(--text-primary)]">{sectionLabel}</div>
                        <div className="grid grid-cols-2 gap-2">
                            <label className="block">Runtime (hours)
                                <input type="number" min={0} step={0.5} value={draft.runtimeHours}
                                    onChange={(e) => setDraft({ ...draft, runtimeHours: e.target.value })}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                            </label>
                            <label className="block">Estimated bases (Gb)
                                <input type="number" min={0} step={0.1} value={draft.estimatedBasesGb}
                                    onChange={(e) => setDraft({ ...draft, estimatedBasesGb: e.target.value })}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                            </label>
                            <label className="block">Passed bases (Gb)
                                <input type="number" min={0} step={0.1} value={draft.passedBasesGb}
                                    onChange={(e) => setDraft({ ...draft, passedBasesGb: e.target.value })}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                            </label>
                            <label className="block">Available pores (%)
                                <input type="number" min={0} max={100} step={1} value={draft.availablePoresPercent}
                                    onChange={(e) => setDraft({ ...draft, availablePoresPercent: e.target.value })}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                            </label>
                            <label className="block">Available pores (count)
                                <input type="number" min={0} step={1} value={draft.numberAvailablePores}
                                    onChange={(e) => setDraft({ ...draft, numberAvailablePores: e.target.value })}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                            </label>
                            <label className="block">Read count
                                <input type="number" min={0} step={1000} value={draft.readCount}
                                    onChange={(e) => setDraft({ ...draft, readCount: e.target.value })}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                            </label>
                            <label className="col-span-2 block">Target coverage (X)
                                <input type="number" min={0} step={1} value={draft.coverage}
                                    onChange={(e) => setDraft({ ...draft, coverage: e.target.value })}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                            </label>
                        </div>
                    </div>
                ))}
            </div>
            <div className="flex flex-wrap gap-2">
                <button
                    type="button"
                    disabled={isPending}
                    onClick={onApply}
                    className="rounded-md bg-[var(--accent-primary)] px-3 py-1.5 text-xs font-semibold text-[var(--text-on-accent)] disabled:opacity-50"
                >
                    {isPending ? 'Saving…' : 'Apply Run-Until'}
                </button>
                <button
                    type="button"
                    onClick={onCancel}
                    className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-1.5 text-xs text-[var(--text-secondary)]"
                >
                    Cancel
                </button>
            </div>
        </div>
    );
}

export function OntRunExtendedChartsGrid({ charts }: { charts: NonNullable<OntRunLive['charts']> }) {
    return (
        <div className="grid gap-3 lg:grid-cols-2" data-testid="ont-run-extended-charts">
            {charts.q_scores?.buckets?.length ? (
                <SimpleHistogram
                    title="Q-Score distribution"
                    label="Q-score histogram"
                    histogram={charts.q_scores}
                    color="#38bdf8"
                    xFormat={(v) => `Q${Math.round(v)}`}
                />
            ) : null}
            {charts.q_accuracy?.buckets?.length ? (
                <SimpleHistogram
                    title="Q-Accuracy distribution"
                    label="Q-accuracy histogram"
                    histogram={charts.q_accuracy}
                    color="#a78bfa"
                    xFormat={(v) => `${(v <= 1 ? v * 100 : v).toFixed(0)}%`}
                />
            ) : null}
            {charts.q_score_boxplots?.length ? (
                <BoxplotTimeline
                    title="Q-Score over time"
                    label="Q-score boxplot over time"
                    points={charts.q_score_boxplots}
                    unit=""
                    color="#38bdf8"
                />
            ) : null}
            {charts.speed_boxplots?.length ? (
                <BoxplotTimeline
                    title="Translocation speed over time"
                    label="Translocation speed boxplot over time"
                    points={charts.speed_boxplots}
                    unit=" bp/s"
                    color="#34d399"
                />
            ) : null}
            {charts.temperature?.length ? <TemperatureTimeline points={charts.temperature} /> : null}
            {charts.bias_voltages?.length ? <BiasVoltageTimeline points={charts.bias_voltages} /> : null}
        </div>
    );
}

export function OntRunLiveSummaryTables({
    data,
    barcodes,
    passReads,
}: {
    data: OntRunLive;
    barcodes: NonNullable<OntRunLive['barcodes']>;
    passReads: number;
}) {
    const hasMuxScans = Boolean(data.mux_scans?.length);
    const hasAlignments = Boolean(data.alignment_summary?.length);

    return (
        <>
            {barcodes.length ? (
                <table aria-label="Reads per barcode" className="w-full border-collapse text-left">
                    <thead><tr className="border-b border-[var(--border-primary)]">
                        <th className="px-2 py-1">Barcode</th><th className="px-2 py-1">Sample</th>
                        <th className={CELL_CLASS}>Passed reads</th><th className={CELL_CLASS}>Passed bases</th><th className={CELL_CLASS}>Failed reads</th><th className={CELL_CLASS}>Share of passed reads</th>
                    </tr></thead>
                    <tbody>
                        {barcodes.map((item) => (
                            <tr key={item.barcode} className="border-b border-[var(--border-primary)] text-[var(--text-primary)]">
                                <td className="px-2 py-1 font-mono">{item.barcode}</td>
                                <td className="px-2 py-1">{item.alias ?? ''}</td>
                                <td className={CELL_CLASS}>{count(item.basecalled_pass_read_count)}</td>
                                <td className={CELL_CLASS}>{bases(item.basecalled_pass_bases)}</td>
                                <td className={CELL_CLASS}>{count(item.basecalled_fail_read_count)}</td>
                                <td className={CELL_CLASS}>{passReads ? percent(item.basecalled_pass_read_count / passReads) : ''}</td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            ) : !data.basecalling_enabled || data.barcoding_enabled === false ? null
                : data.barcodes_available === false
                    ? <p role="status">MinKNOW did not return per-barcode numbers on this reading. This is not a count of zero.</p>
                    : <p>No reads have been assigned to a barcode yet.</p>}

            {hasMuxScans ? (
                <div className="space-y-1.5 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                    <div className="font-semibold text-[var(--text-primary)]">Mux Scan Pore Health</div>
                    <div className="overflow-x-auto">
                        <table aria-label="Mux scan pore health" className="w-full border-collapse text-left">
                            <thead>
                                <tr className="border-b border-[var(--border-primary)]">
                                    <th className="px-2 py-1">Time</th>
                                    <th className={CELL_CLASS}>Single pore</th>
                                    <th className={CELL_CLASS}>Reserved pore</th>
                                    <th className={CELL_CLASS}>Unavailable</th>
                                    <th className={CELL_CLASS}>Saturated</th>
                                    <th className={CELL_CLASS}>Dead / Other</th>
                                </tr>
                            </thead>
                            <tbody>
                                {(data.mux_scans ?? []).map((scan, idx) => {
                                    const c = scan.counts ?? {};
                                    const deadOther = (c.other ?? 0) + (c.dead ?? 0) + (c.zero ?? 0) + (c.multiple ?? 0);
                                    return (
                                        <tr key={`${scan.timestamp_seconds}-${idx}`} className="border-b border-[var(--border-primary)] text-[var(--text-primary)]">
                                            <td className="px-2 py-1 font-mono">{runTime(scan.timestamp_seconds)}</td>
                                            <td className={CELL_CLASS}>{count(c.single_pore ?? 0)}</td>
                                            <td className={CELL_CLASS}>{count(c.reserved_pore ?? 0)}</td>
                                            <td className={CELL_CLASS}>{count(c.unavailable ?? 0)}</td>
                                            <td className={CELL_CLASS}>{count(c.saturated ?? 0)}</td>
                                            <td className={CELL_CLASS}>{count(deadOther)}</td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </div>
                </div>
            ) : null}

            {hasAlignments ? (
                <div className="space-y-1.5 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                    <div className="font-semibold text-[var(--text-primary)]">Live Alignment Summary</div>
                    <div className="overflow-x-auto">
                        <table aria-label="Live alignment summary" className="w-full border-collapse text-left">
                            <thead>
                                <tr className="border-b border-[var(--border-primary)]">
                                    <th className="px-2 py-1">Reference</th>
                                    {data.alignment_summary?.some((row) => Boolean(row.barcode)) ? (
                                        <th className="px-2 py-1">Group</th>
                                    ) : null}
                                    <th className={CELL_CLASS}>Total reads</th>
                                    <th className={CELL_CLASS}>Passed reads</th>
                                    <th className={CELL_CLASS}>Passed bases</th>
                                </tr>
                            </thead>
                            <tbody>
                                {(data.alignment_summary ?? []).map((row, idx) => (
                                    <tr key={`${row.reference}-${row.barcode ?? 'all'}-${idx}`} className="border-b border-[var(--border-primary)] text-[var(--text-primary)]">
                                        <td className="px-2 py-1 font-mono">{row.reference}</td>
                                        {data.alignment_summary?.some((item) => Boolean(item.barcode)) ? (
                                            <td className="px-2 py-1 font-mono">{row.barcode ?? ''}</td>
                                        ) : null}
                                        <td className={CELL_CLASS}>{count(row.read_count)}</td>
                                        <td className={CELL_CLASS}>{count(row.pass_reads)}</td>
                                        <td className={CELL_CLASS}>{bases(row.pass_bases)}</td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>
            ) : null}
        </>
    );
}
