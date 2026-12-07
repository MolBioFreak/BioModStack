import type { OntProtocolOption } from '../../lib/api';
import type { TriStateMode } from './ontRunSetupHelpers';

type BasecallingChoice = NonNullable<OntProtocolOption['basecalling_choices']>[number];

interface OntRunSetupBasecallingSectionProps {
    showLiveBasecallToggle: boolean;
    basecallingEnabled: boolean;
    onChangeBasecallingEnabled: (enabled: boolean) => void;
    basecallingChoices: BasecallingChoice[];
    activeBasecalling?: BasecallingChoice;
    activeModifications: string[];
    onSelectQuality: (quality: string) => void;
    basecallModelVersion: string;
    onChangeModelVersion: (version: string) => void;
    basecallDuplex: boolean;
    onChangeDuplex: (checked: boolean) => void;
    onToggleModification: (id: string) => void;
    basecallMinQscore: string;
    onChangeMinQscore: (value: string) => void;
    minQscoreError: string;
    basecallMinDuplexQscore: string;
    onChangeMinDuplexQscore: (value: string) => void;
    minDuplexQscoreError: string;
    basecallMinReadLength: string;
    onChangeMinReadLength: (value: string) => void;
    readSplittingMode: TriStateMode;
    onChangeReadSplittingMode: (mode: TriStateMode) => void;
    basecallMinBases: string;
    onChangeMinBases: (value: string) => void;
    basecallMaxBases: string;
    onChangeMaxBases: (value: string) => void;
    readSplittingMinScore: string;
    onChangeReadSplittingMinScore: (value: string) => void;
    estimatePolyA: boolean;
    onChangeEstimatePolyA: (checked: boolean) => void;
}

export default function OntRunSetupBasecallingSection({
    showLiveBasecallToggle,
    basecallingEnabled,
    onChangeBasecallingEnabled,
    basecallingChoices,
    activeBasecalling,
    activeModifications,
    onSelectQuality,
    basecallModelVersion,
    onChangeModelVersion,
    basecallDuplex,
    onChangeDuplex,
    onToggleModification,
    basecallMinQscore,
    onChangeMinQscore,
    minQscoreError,
    basecallMinDuplexQscore,
    onChangeMinDuplexQscore,
    minDuplexQscoreError,
    basecallMinReadLength,
    onChangeMinReadLength,
    readSplittingMode,
    onChangeReadSplittingMode,
    basecallMinBases,
    onChangeMinBases,
    basecallMaxBases,
    onChangeMaxBases,
    readSplittingMinScore,
    onChangeReadSplittingMinScore,
    estimatePolyA,
    onChangeEstimatePolyA,
}: OntRunSetupBasecallingSectionProps) {
    return (
        <>
            {showLiveBasecallToggle ? (
                <label className="flex items-center justify-between rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-xs">
                    <span className="font-semibold text-[var(--text-primary)]">Live basecalling</span>
                    <span className="flex items-center gap-2 text-[var(--text-secondary)]">
                        <span>{basecallingEnabled ? 'Enabled' : 'Off (POD5 raw signal only)'}</span>
                        <input
                            aria-label="Live basecalling"
                            type="checkbox"
                            checked={basecallingEnabled}
                            onChange={(e) => onChangeBasecallingEnabled(e.target.checked)}
                        />
                    </span>
                </label>
            ) : null}

            {activeBasecalling ? (
                <div className="space-y-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]" data-testid="ont-live-basecalling">
                    <label className="block font-semibold">Basecalling accuracy
                        <select
                            aria-label="Basecalling accuracy"
                            value={activeBasecalling.quality}
                            onChange={(event) => onSelectQuality(event.target.value)}
                            className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-2 text-sm text-[var(--text-primary)]"
                        >
                            {basecallingChoices.map((choice) => (
                                <option key={choice.quality} value={choice.quality}>
                                    {choice.quality.toUpperCase()}{choice.default ? ' (MinKNOW default)' : ''}
                                </option>
                            ))}
                        </select>
                    </label>

                    {activeBasecalling.versions?.length ? (
                        <label className="block font-semibold">Model version
                            <select
                                aria-label="Basecalling model version"
                                value={basecallModelVersion}
                                onChange={(e) => onChangeModelVersion(e.target.value)}
                                className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-1.5 text-xs text-[var(--text-primary)]"
                            >
                                <option value="">MinKNOW default</option>
                                {activeBasecalling.versions.map((ver) => (
                                    <option key={ver} value={ver}>{ver}</option>
                                ))}
                            </select>
                        </label>
                    ) : null}

                    {activeBasecalling.duplex_supported ? (
                        <label className="flex items-center gap-2 font-semibold text-[var(--text-primary)]">
                            <input
                                aria-label="Enable duplex basecalling"
                                type="checkbox"
                                checked={basecallDuplex}
                                onChange={(e) => onChangeDuplex(e.target.checked)}
                            />
                            Enable duplex calling
                        </label>
                    ) : null}

                    {activeBasecalling.modified_bases.length ? (
                        <div role="group" aria-label="Modified bases called during the run" className="space-y-1">
                            <div className="font-semibold">Modified bases (optional)</div>
                            {activeBasecalling.modified_bases.map((item) => (
                                <label key={item.id} className="flex items-center gap-2">
                                    <input
                                        type="checkbox"
                                        aria-label={`Call ${item.id}`}
                                        checked={activeModifications.includes(item.id)}
                                        onChange={() => onToggleModification(item.id)}
                                    />
                                    <span className="text-[var(--text-primary)]">{item.id.replace(/_/g, ' + ')}</span>
                                    <span>
                                        {item.context && item.context !== item.canonical_base
                                            ? `${item.context} context`
                                            : item.canonical_base
                                                ? `all ${item.canonical_base}`
                                                : ''}
                                    </span>
                                </label>
                            ))}
                            <p>One model per base. A run that calls modifications also writes BAM, which carries the calls.</p>
                        </div>
                    ) : (
                        <p>MinKNOW offers no modification models for {activeBasecalling.quality.toUpperCase()} basecalling with this kit.</p>
                    )}

                    <label className="block font-semibold">Minimum read Q-score
                        <input
                            aria-label="Minimum read Q-score"
                            type="number"
                            min={0}
                            max={30}
                            step={1}
                            value={basecallMinQscore}
                            placeholder={activeBasecalling.default_min_qscore == null ? '' : `${activeBasecalling.default_min_qscore} (MinKNOW default)`}
                            onChange={(event) => onChangeMinQscore(event.target.value)}
                            className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-2 text-sm text-[var(--text-primary)]"
                        />
                    </label>
                    {minQscoreError ? (
                        <p role="alert" className="text-[var(--warning)]">{minQscoreError}</p>
                    ) : (
                        <p>Reads below this go to MinKNOW's fail output. Raw signal is kept for every read, so the run can be basecalled again in Data Analysis.</p>
                    )}

                    <details className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2">
                        <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">
                            Advanced basecalling & read filtering
                        </summary>
                        <div className="mt-2 grid grid-cols-2 gap-2 text-[11px]">
                            {basecallDuplex ? (
                                <label className="col-span-2 block">Min duplex Q-score (0–30)
                                    <input
                                        type="number"
                                        min={0}
                                        max={30}
                                        step={1}
                                        value={basecallMinDuplexQscore}
                                        onChange={(e) => onChangeMinDuplexQscore(e.target.value)}
                                        className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                    />
                                    {minDuplexQscoreError ? <span className="text-[var(--warning)]">{minDuplexQscoreError}</span> : null}
                                </label>
                            ) : null}
                            <label className="block">Min read length
                                <select
                                    value={basecallMinReadLength}
                                    onChange={(e) => onChangeMinReadLength(e.target.value)}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                >
                                    <option value="">Default</option>
                                    <option value="20">20 bp</option>
                                    <option value="200">200 bp</option>
                                    <option value="1000">1000 bp</option>
                                </select>
                            </label>
                            <label className="block">Read splitting
                                <select
                                    value={readSplittingMode}
                                    onChange={(e) => onChangeReadSplittingMode(e.target.value as TriStateMode)}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                >
                                    <option value="default">Default</option>
                                    <option value="on">Enabled</option>
                                    <option value="off">Disabled</option>
                                </select>
                            </label>
                            <label className="block">Min bases
                                <input
                                    type="number"
                                    min={0}
                                    value={basecallMinBases}
                                    onChange={(e) => onChangeMinBases(e.target.value)}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                />
                            </label>
                            <label className="block">Max bases
                                <input
                                    type="number"
                                    min={0}
                                    value={basecallMaxBases}
                                    onChange={(e) => onChangeMaxBases(e.target.value)}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                />
                            </label>
                            <label className="col-span-2 block">Read splitting min score (0–20)
                                <input
                                    type="number"
                                    min={0}
                                    max={20}
                                    step={0.5}
                                    value={readSplittingMinScore}
                                    onChange={(e) => onChangeReadSplittingMinScore(e.target.value)}
                                    className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                />
                            </label>
                            <label className="col-span-2 flex items-center gap-2 pt-0.5 text-[var(--text-primary)]">
                                <input
                                    type="checkbox"
                                    checked={estimatePolyA}
                                    onChange={(e) => onChangeEstimatePolyA(e.target.checked)}
                                />
                                Estimate poly(A) tail length
                            </label>
                        </div>
                    </details>
                </div>
            ) : null}
        </>
    );
}
