import type { RunUntilFormDraft, TriStateMode } from './ontRunSetupHelpers';

interface OntRunSetupAdvancedSectionsProps {
    runUntilTab: 'stop' | 'pause';
    onChangeRunUntilTab: (tab: 'stop' | 'pause') => void;
    stopCriteriaForm: RunUntilFormDraft;
    onChangeStopCriteriaForm: (form: RunUntilFormDraft) => void;
    pauseCriteriaForm: RunUntilFormDraft;
    onChangePauseCriteriaForm: (form: RunUntilFormDraft) => void;
    runUntilOverrideCount: number;
    sequencingOverrideCount: number;
    activeChannelSelection: boolean;
    onChangeActiveChannelSelection: (checked: boolean) => void;
    muxScanPeriod: string;
    onChangeMuxScanPeriod: (value: string) => void;
    poreReserveMode: TriStateMode;
    onChangePoreReserveMode: (mode: TriStateMode) => void;
    groupChangePeriod: string;
    onChangeGroupChangePeriod: (value: string) => void;
    startBiasVoltage: string;
    onChangeStartBiasVoltage: (value: string) => void;
    isSimulatedDevice?: boolean;
    onChangeSimulationBulkFile: (file: File | null) => void;
}

export default function OntRunSetupAdvancedSections({
    runUntilTab,
    onChangeRunUntilTab,
    stopCriteriaForm,
    onChangeStopCriteriaForm,
    pauseCriteriaForm,
    onChangePauseCriteriaForm,
    runUntilOverrideCount,
    sequencingOverrideCount,
    activeChannelSelection,
    onChangeActiveChannelSelection,
    muxScanPeriod,
    onChangeMuxScanPeriod,
    poreReserveMode,
    onChangePoreReserveMode,
    groupChangePeriod,
    onChangeGroupChangePeriod,
    startBiasVoltage,
    onChangeStartBiasVoltage,
    isSimulatedDevice,
    onChangeSimulationBulkFile,
}: OntRunSetupAdvancedSectionsProps) {
    const form = runUntilTab === 'stop' ? stopCriteriaForm : pauseCriteriaForm;
    const setForm = runUntilTab === 'stop' ? onChangeStopCriteriaForm : onChangePauseCriteriaForm;

    return (
        <>
            <details className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]">
                <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">
                    Run Limits — Run-Until{runUntilOverrideCount ? ` (${runUntilOverrideCount} active)` : ' (optional)'}
                </summary>
                <div className="mt-2.5 space-y-2.5">
                    <div className="flex gap-1.5">
                        <button
                            type="button"
                            onClick={() => onChangeRunUntilTab('stop')}
                            className={`rounded-md px-2.5 py-1 text-[11px] font-semibold ${
                                runUntilTab === 'stop'
                                    ? 'bg-[var(--accent-primary)] text-[var(--text-on-accent)]'
                                    : 'border border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)]'
                            }`}
                        >
                            Stop Criteria
                        </button>
                        <button
                            type="button"
                            onClick={() => onChangeRunUntilTab('pause')}
                            className={`rounded-md px-2.5 py-1 text-[11px] font-semibold ${
                                runUntilTab === 'pause'
                                    ? 'bg-[var(--accent-primary)] text-[var(--text-on-accent)]'
                                    : 'border border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)]'
                            }`}
                        >
                            Auto-Pause Criteria
                        </button>
                    </div>
                    <div className="grid grid-cols-2 gap-2 text-[11px]">
                        {runUntilTab === 'pause' ? (
                            <label className="col-span-2 block">Pause after runtime (hours)
                                <input type="number" min={0} step={0.5} value={form.runtimeHours}
                                    onChange={(e) => setForm({ ...form, runtimeHours: e.target.value })}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                            </label>
                        ) : null}
                        <label className="block">Estimated bases (Gb)
                            <input type="number" min={0} step={0.1} value={form.estimatedBasesGb}
                                onChange={(e) => setForm({ ...form, estimatedBasesGb: e.target.value })}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                        </label>
                        <label className="block">Passed bases (Gb)
                            <input type="number" min={0} step={0.1} value={form.passedBasesGb}
                                onChange={(e) => setForm({ ...form, passedBasesGb: e.target.value })}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                        </label>
                        <label className="block">Available pores (%)
                            <input type="number" min={0} max={100} step={1} value={form.availablePoresPercent}
                                onChange={(e) => setForm({ ...form, availablePoresPercent: e.target.value })}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                        </label>
                        <label className="block">Available pores (count)
                            <input type="number" min={0} step={1} value={form.numberAvailablePores}
                                onChange={(e) => setForm({ ...form, numberAvailablePores: e.target.value })}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                        </label>
                        <label className="block">Target coverage (X)
                            <input type="number" min={0} step={1} value={form.coverage}
                                onChange={(e) => setForm({ ...form, coverage: e.target.value })}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                        </label>
                        <label className="block">BED coverage (X)
                            <input type="number" min={0} step={1} value={form.bedCoverage}
                                onChange={(e) => setForm({ ...form, bedCoverage: e.target.value })}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                        </label>
                        <label className="block">Barcode coverage (X)
                            <input type="number" min={0} step={1} value={form.barcodeCoverage}
                                onChange={(e) => setForm({ ...form, barcodeCoverage: e.target.value })}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                        </label>
                        <label className="block">BED barcode cov. (X)
                            <input type="number" min={0} step={1} value={form.bedBarcodeCoverage}
                                onChange={(e) => setForm({ ...form, bedBarcodeCoverage: e.target.value })}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                        </label>
                        <label className="block">Read count
                            <input type="number" min={0} step={1000} value={form.readCount}
                                onChange={(e) => setForm({ ...form, readCount: e.target.value })}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                        </label>
                        <label className="block">Barcode read count
                            <input type="number" min={0} step={1000} value={form.barcodeReadCount}
                                onChange={(e) => setForm({ ...form, barcodeReadCount: e.target.value })}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" />
                        </label>
                    </div>
                </div>
            </details>

            <details className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]">
                <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">
                    Sequencing & Hardware Parameters{sequencingOverrideCount ? ` (${sequencingOverrideCount} custom)` : ''}
                </summary>
                <div className="mt-2.5 grid grid-cols-2 gap-2 text-[11px]">
                    <label className="col-span-2 flex items-center gap-2 text-[var(--text-primary)]">
                        <input
                            type="checkbox"
                            checked={activeChannelSelection}
                            onChange={(e) => onChangeActiveChannelSelection(e.target.checked)}
                        />
                        Active channel selection (ACS)
                    </label>
                    <label className="block">Mux scan period (hours, 0–24)
                        <input
                            type="number"
                            min={0}
                            max={24}
                            step={0.5}
                            placeholder="1.5 (default)"
                            value={muxScanPeriod}
                            onChange={(e) => onChangeMuxScanPeriod(e.target.value)}
                            className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                        />
                    </label>
                    <label className="block">Reserve pores
                        <select
                            value={poreReserveMode}
                            onChange={(e) => onChangePoreReserveMode(e.target.value as TriStateMode)}
                            className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                        >
                            <option value="default">MinKNOW default</option>
                            <option value="on">Enabled</option>
                            <option value="off">Disabled</option>
                        </select>
                    </label>
                    {!activeChannelSelection ? (
                        <label className="block">Group change period (h, 0.5–48)
                            <input
                                type="number"
                                min={0.5}
                                max={48}
                                step={0.5}
                                value={groupChangePeriod}
                                onChange={(e) => onChangeGroupChangePeriod(e.target.value)}
                                className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                            />
                        </label>
                    ) : null}
                    <label className={activeChannelSelection ? 'col-span-2 block' : 'block'}>Starting bias voltage (mV, -300 to -100)
                        <input
                            type="number"
                            min={-300}
                            max={-100}
                            step={5}
                            placeholder="Default (-180 mV)"
                            value={startBiasVoltage}
                            onChange={(e) => onChangeStartBiasVoltage(e.target.value)}
                            className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                        />
                    </label>
                    {isSimulatedDevice ? (
                        <label className="col-span-2 block font-semibold">Simulation bulk file (optional)
                            <input
                                aria-label="Simulation bulk file"
                                type="file"
                                accept=".fast5,.pod5"
                                onChange={(e) => onChangeSimulationBulkFile(e.target.files?.[0] ?? null)}
                                className="mt-0.5 block w-full font-normal"
                            />
                        </label>
                    ) : null}
                </div>
            </details>
        </>
    );
}
