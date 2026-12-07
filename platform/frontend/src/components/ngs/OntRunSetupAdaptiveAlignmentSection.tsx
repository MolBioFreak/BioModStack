import { formatLength, type AdaptiveMode, type RefValidationState } from './ontRunSetupHelpers';

interface OntRunSetupAdaptiveAlignmentSectionProps {
    hasActiveBasecalling: boolean;
    basecallingEnabled: boolean;
    barcodingKit: boolean;
    channelCount?: number | null;
    activeAdaptiveMode: AdaptiveMode;
    adaptiveNeedsReference: boolean;
    adaptiveReference: File | null;
    adaptiveBed: File | null;
    adaptiveValidation: RefValidationState;
    adaptiveFirstChannel: string;
    adaptiveLastChannel: string;
    skipRejectedReads: boolean;
    adaptiveError: string;
    balanceBarcodesText: string;
    balanceAfterSeconds: string;
    balanceMinPercent: string;
    onChangeAdaptiveMode: (mode: AdaptiveMode) => void;
    onChangeAdaptiveReference: (file: File | null) => void;
    onChangeAdaptiveBed: (file: File | null) => void;
    onValidateAdaptive: () => void;
    onChangeAdaptiveFirstChannel: (value: string) => void;
    onChangeAdaptiveLastChannel: (value: string) => void;
    onChangeSkipRejectedReads: (checked: boolean) => void;
    onChangeBalanceBarcodesText: (value: string) => void;
    onChangeBalanceAfterSeconds: (value: string) => void;
    onChangeBalanceMinPercent: (value: string) => void;
    alignReference: File | null;
    alignValidation: RefValidationState;
    filterUnaligned: boolean;
    onChangeAlignReference: (file: File | null) => void;
    onChangeAlignBed: (file: File | null) => void;
    onValidateAlignment: () => void;
    onChangeFilterUnaligned: (checked: boolean) => void;
}

function ReferenceValidationStatus({ validation }: { validation: RefValidationState }) {
    if (validation.error) {
        return <p className="text-[11px] text-[var(--warning)]">{validation.error}</p>;
    }
    if (!validation.result) return null;
    return (
        <div className={`rounded border p-2 text-[11px] ${
            validation.result.valid
                ? 'border-[#2e7d32]/40 bg-[#2e7d32]/10 text-[#4ade80]'
                : 'border-[color-mix(in_srgb,var(--warning)_45%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] text-[var(--warning)]'
        }`}>
            <div>
                Reference: {validation.result.reference.valid
                    ? `Valid (${validation.result.reference.sequence_count ?? '?'} seqs, ${formatLength(validation.result.reference.total_length)})`
                    : validation.result.reference.error ?? 'Invalid'}
            </div>
            {validation.result.bed ? (
                <div>
                    BED: {validation.result.bed.valid ? 'Valid' : validation.result.bed.error ?? 'Invalid'}
                </div>
            ) : null}
        </div>
    );
}

export default function OntRunSetupAdaptiveAlignmentSection({
    hasActiveBasecalling,
    basecallingEnabled,
    barcodingKit,
    channelCount,
    activeAdaptiveMode,
    adaptiveNeedsReference,
    adaptiveReference,
    adaptiveValidation,
    adaptiveFirstChannel,
    adaptiveLastChannel,
    skipRejectedReads,
    adaptiveError,
    balanceBarcodesText,
    balanceAfterSeconds,
    balanceMinPercent,
    onChangeAdaptiveMode,
    onChangeAdaptiveReference,
    onChangeAdaptiveBed,
    onValidateAdaptive,
    onChangeAdaptiveFirstChannel,
    onChangeAdaptiveLastChannel,
    onChangeSkipRejectedReads,
    onChangeBalanceBarcodesText,
    onChangeBalanceAfterSeconds,
    onChangeBalanceMinPercent,
    alignReference,
    alignValidation,
    filterUnaligned,
    onChangeAlignReference,
    onChangeAlignBed,
    onValidateAlignment,
    onChangeFilterUnaligned,
}: OntRunSetupAdaptiveAlignmentSectionProps) {
    return (
        <>
            {hasActiveBasecalling ? (
                <div className="space-y-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]" data-testid="ont-adaptive-sampling">
                    <label className="block font-semibold">Adaptive sampling
                        <select
                            aria-label="Adaptive sampling"
                            value={activeAdaptiveMode}
                            onChange={(event) => onChangeAdaptiveMode(event.target.value as AdaptiveMode)}
                            className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-2 text-sm text-[var(--text-primary)]"
                        >
                            <option value="">Off</option>
                            <option value="enrich">Enrich targets</option>
                            <option value="deplete">Deplete targets</option>
                            {barcodingKit ? <option value="barcode_balance">Balance barcodes</option> : null}
                        </select>
                    </label>
                    {adaptiveNeedsReference ? (
                        <>
                            <label className="block font-semibold">Reference FASTA
                                <input
                                    aria-label="Adaptive sampling reference"
                                    type="file"
                                    accept=".fasta,.fa,.fna,.mmi"
                                    onChange={(event) => onChangeAdaptiveReference(event.target.files?.[0] ?? null)}
                                    className="mt-1 block w-full font-normal"
                                />
                            </label>
                            <label className="block font-semibold">Target regions, BED (optional)
                                <input
                                    aria-label="Adaptive sampling target regions"
                                    type="file"
                                    accept=".bed"
                                    onChange={(event) => onChangeAdaptiveBed(event.target.files?.[0] ?? null)}
                                    className="mt-1 block w-full font-normal"
                                />
                            </label>
                            {adaptiveReference ? (
                                <div className="space-y-1">
                                    <button
                                        type="button"
                                        disabled={adaptiveValidation.loading}
                                        onClick={onValidateAdaptive}
                                        className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-[11px] font-semibold text-[var(--accent-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                                    >
                                        {adaptiveValidation.loading ? 'Validating…' : 'Validate Reference / BED'}
                                    </button>
                                    <ReferenceValidationStatus validation={adaptiveValidation} />
                                </div>
                            ) : null}
                            <div className="grid grid-cols-2 gap-2 pt-1 text-[11px]">
                                <label className="block">First channel
                                    <input
                                        type="number"
                                        min={1}
                                        max={channelCount ?? 3000}
                                        placeholder="1"
                                        value={adaptiveFirstChannel}
                                        onChange={(e) => onChangeAdaptiveFirstChannel(e.target.value)}
                                        className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                    />
                                </label>
                                <label className="block">Last channel
                                    <input
                                        type="number"
                                        min={1}
                                        max={channelCount ?? 3000}
                                        placeholder={String(channelCount ?? 512)}
                                        value={adaptiveLastChannel}
                                        onChange={(e) => onChangeAdaptiveLastChannel(e.target.value)}
                                        className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                    />
                                </label>
                            </div>
                            <label className="flex items-center gap-2 text-[11px] text-[var(--text-primary)]">
                                <input
                                    type="checkbox"
                                    checked={skipRejectedReads}
                                    onChange={(e) => onChangeSkipRejectedReads(e.target.checked)}
                                />
                                Skip basecalling rejected reads
                            </label>
                            <p>MinKNOW basecalls the start of each strand and aligns it to this reference. Enrich keeps strands that match the targets and ejects the rest; deplete does the reverse. Without a BED file the whole reference is the target.</p>
                            {adaptiveError ? <p role="alert" className="text-[var(--warning)]">{adaptiveError}</p> : null}
                        </>
                    ) : null}
                    {activeAdaptiveMode === 'barcode_balance' ? (
                        <div className="space-y-2">
                            <p>MinKNOW ejects every strand whose barcode it cannot identify, from the start of the run. After 30 minutes it also ejects strands from barcodes that are ahead of the others. There is no coverage target. Leave this off to keep every strand.</p>
                            <div className="grid grid-cols-2 gap-2 text-[11px]">
                                <label className="col-span-2 block">Target barcodes subset (optional, comma-separated)
                                    <input
                                        type="text"
                                        placeholder="e.g. barcode01, barcode02"
                                        value={balanceBarcodesText}
                                        onChange={(e) => onChangeBalanceBarcodesText(e.target.value)}
                                        className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 font-mono text-xs text-[var(--text-primary)]"
                                    />
                                </label>
                                <label className="block">Start delay (seconds)
                                    <input
                                        type="number"
                                        min={0}
                                        max={86400}
                                        placeholder="1800"
                                        value={balanceAfterSeconds}
                                        onChange={(e) => onChangeBalanceAfterSeconds(e.target.value)}
                                        className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                    />
                                </label>
                                <label className="block">Min percent (0–100)
                                    <input
                                        type="number"
                                        min={0}
                                        max={100}
                                        placeholder="Default"
                                        value={balanceMinPercent}
                                        onChange={(e) => onChangeBalanceMinPercent(e.target.value)}
                                        className="mt-0.5 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                    />
                                </label>
                                <label className="col-span-2 flex items-center gap-2 text-[var(--text-primary)]">
                                    <input
                                        type="checkbox"
                                        checked={skipRejectedReads}
                                        onChange={(e) => onChangeSkipRejectedReads(e.target.checked)}
                                    />
                                    Skip basecalling rejected reads
                                </label>
                            </div>
                        </div>
                    ) : null}
                </div>
            ) : null}

            {basecallingEnabled ? (
                <details className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]">
                    <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">
                        Live Alignment{alignReference ? ' (1 reference)' : ' (optional)'}
                    </summary>
                    <div className="mt-2.5 space-y-2">
                        <label className="block font-semibold">Alignment Reference (FASTA / MMI)
                            <input
                                aria-label="Live alignment reference"
                                type="file"
                                accept=".fasta,.fa,.fna,.mmi"
                                onChange={(e) => onChangeAlignReference(e.target.files?.[0] ?? null)}
                                className="mt-1 block w-full font-normal"
                            />
                        </label>
                        <label className="block font-semibold">Alignment BED regions (optional)
                            <input
                                aria-label="Live alignment BED"
                                type="file"
                                accept=".bed"
                                onChange={(e) => onChangeAlignBed(e.target.files?.[0] ?? null)}
                                className="mt-1 block w-full font-normal"
                            />
                        </label>
                        {alignReference ? (
                            <div className="space-y-1.5">
                                <button
                                    type="button"
                                    disabled={alignValidation.loading}
                                    onClick={onValidateAlignment}
                                    className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-[11px] font-semibold text-[var(--accent-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                                >
                                    {alignValidation.loading ? 'Validating…' : 'Validate Reference / BED'}
                                </button>
                                <ReferenceValidationStatus validation={alignValidation} />
                                <label className="flex items-center gap-2 text-[11px] text-[var(--text-primary)]">
                                    <input
                                        type="checkbox"
                                        checked={filterUnaligned}
                                        onChange={(e) => onChangeFilterUnaligned(e.target.checked)}
                                    />
                                    Filter unaligned reads
                                </label>
                            </div>
                        ) : null}
                    </div>
                </details>
            ) : null}
        </>
    );
}
