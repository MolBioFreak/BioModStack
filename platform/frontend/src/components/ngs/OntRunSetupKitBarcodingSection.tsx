import type {
    OntBarcodeSampleInput,
    OntBarcodeSampleType,
    OntProtocolOptions,
} from '../../lib/api';
import { SAMPLE_TYPE_OPTIONS, type KitCategory } from './ontRunSetupHelpers';

type KitCatalogEntry = NonNullable<OntProtocolOptions['kit_catalog']>[number];
type ExpansionCatalogEntry = NonNullable<OntProtocolOptions['expansion_kit_catalog']>[number];
type AvailableProtocolEntry = NonNullable<OntProtocolOptions['available_protocols']>[number];

interface OntRunSetupKitBarcodingSectionProps {
    kitCategory: KitCategory;
    onChangeKitCategory: (cat: KitCategory) => void;
    kitCatalog: KitCatalogEntry[];
    availableKits: string[];
    filteredKits: string[];
    flowCellPresent?: boolean;
    selectedKit: string;
    onSelectKit: (kit: string) => void;
    selectedProtocolId: string;
    onSelectProtocolId: (protocolId: string) => void;
    visibleExpansionKits: ExpansionCatalogEntry[];
    selectedExpansionKits: string[];
    onToggleExpansionKit: (kitId: string) => void;
    availableProtocols: AvailableProtocolEntry[];
    barcodingKit: boolean;
    csvImportNote: string;
    onCsvSampleSheet: (file: File | null) => Promise<void>;
    barcodeSampleText: string;
    onChangeBarcodeSampleText: (text: string) => void;
    barcodeSampleError: string;
    barcodeSamples: OntBarcodeSampleInput[];
    barcodeSampleTypes: Record<string, OntBarcodeSampleType>;
    onChangeBarcodeSampleType: (barcode: string, sampleType: OntBarcodeSampleType) => void;
    trimBarcodes: boolean;
    onChangeTrimBarcodes: (checked: boolean) => void;
    barcodesBothEnds: boolean;
    onChangeBarcodesBothEnds: (checked: boolean) => void;
    ignoreUnspecifiedBarcodes: boolean;
    onChangeIgnoreUnspecifiedBarcodes: (checked: boolean) => void;
}

export default function OntRunSetupKitBarcodingSection({
    kitCategory,
    onChangeKitCategory,
    kitCatalog,
    availableKits,
    filteredKits,
    flowCellPresent,
    selectedKit,
    onSelectKit,
    selectedProtocolId,
    onSelectProtocolId,
    visibleExpansionKits,
    selectedExpansionKits,
    onToggleExpansionKit,
    availableProtocols,
    barcodingKit,
    csvImportNote,
    onCsvSampleSheet,
    barcodeSampleText,
    onChangeBarcodeSampleText,
    barcodeSampleError,
    barcodeSamples,
    barcodeSampleTypes,
    onChangeBarcodeSampleType,
    trimBarcodes,
    onChangeTrimBarcodes,
    barcodesBothEnds,
    onChangeBarcodesBothEnds,
    ignoreUnspecifiedBarcodes,
    onChangeIgnoreUnspecifiedBarcodes,
}: OntRunSetupKitBarcodingSectionProps) {
    return (
        <>
            <div className="space-y-2">
                {kitCatalog.length > 0 ? (
                    <div className="flex flex-wrap gap-1" role="group" aria-label="Kit category filter">
                        {([
                            ['all', 'All'],
                            ['dna', 'DNA'],
                            ['rna', 'RNA'],
                            ['multiplexing', 'Multiplexing'],
                        ] as const).map(([key, label]) => (
                            <button
                                key={key}
                                type="button"
                                onClick={() => onChangeKitCategory(key)}
                                className={`rounded-full px-2.5 py-0.5 text-[11px] font-medium transition ${
                                    kitCategory === key
                                        ? 'bg-[var(--accent-primary)] text-[var(--text-on-accent)]'
                                        : 'border border-[var(--border-primary)] bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                }`}
                            >
                                {label}
                            </button>
                        ))}
                    </div>
                ) : null}

                <label className="block text-xs font-semibold text-[var(--text-secondary)]">Sequencing kit
                    <select
                        aria-label="Sequencing kit"
                        value={selectedKit}
                        onChange={(event) => {
                            onSelectKit(event.target.value);
                            onSelectProtocolId('');
                        }}
                        className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-primary)]"
                    >
                        <option value="">
                            {availableKits.length
                                ? 'Select the kit used for this library…'
                                : flowCellPresent
                                    ? 'No compatible sequencing kits reported'
                                    : 'Insert a flow cell to list kits'}
                        </option>
                        {filteredKits.map((kit) => {
                            const meta = kitCatalog.find((k) => k.id === kit);
                            return (
                                <option key={kit} value={kit}>
                                    {kit}{meta?.barcode_count ? ` (${meta.barcode_count} barcodes)` : ''}
                                </option>
                            );
                        })}
                    </select>
                </label>

                {visibleExpansionKits.length > 0 ? (
                    <details className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-2.5 text-xs text-[var(--text-secondary)]">
                        <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">
                            Expansion kits{selectedExpansionKits.length ? ` (${selectedExpansionKits.length} selected)` : ' (optional)'}
                        </summary>
                        <div className="mt-2 grid max-h-36 gap-1.5 overflow-y-auto sm:grid-cols-2">
                            {visibleExpansionKits.map((ek) => (
                                <label key={ek.id} className="flex items-center gap-1.5 text-[11px]">
                                    <input
                                        type="checkbox"
                                        checked={selectedExpansionKits.includes(ek.id)}
                                        onChange={() => onToggleExpansionKit(ek.id)}
                                    />
                                    <span className="font-mono text-[var(--text-primary)]">{ek.id}</span>
                                    {ek.is_barcoding ? <span className="text-[10px]">({ek.barcode_count ?? 'BC'})</span> : null}
                                </label>
                            ))}
                        </div>
                    </details>
                ) : null}

                {availableProtocols.length > 1 ? (
                    <label className="block text-xs font-semibold text-[var(--text-secondary)]">Protocol variant
                        <select
                            aria-label="Protocol variant"
                            value={selectedProtocolId}
                            onChange={(e) => onSelectProtocolId(e.target.value)}
                            className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-1.5 text-xs text-[var(--text-primary)]"
                        >
                            <option value="">MinKNOW recommended default</option>
                            {availableProtocols.map((p) => (
                                <option key={p.identifier} value={p.identifier}>
                                    {p.name}{p.speed ? ` · ${p.speed} bps` : ''}{p.sample_rate ? ` · ${p.sample_rate} Hz` : ''}
                                </option>
                            ))}
                        </select>
                    </label>
                ) : null}
            </div>

            {barcodingKit ? (
                <div className="space-y-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-[var(--text-primary)]">Barcoding & Sample Sheet</span>
                        <label className="cursor-pointer rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-0.5 text-[11px] font-medium text-[var(--accent-primary)] hover:bg-[var(--bg-tertiary)]">
                            Upload CSV Sample Sheet
                            <input
                                aria-label="Upload barcode CSV sample sheet"
                                type="file"
                                accept=".csv,.tsv,.txt"
                                className="hidden"
                                onChange={(e) => {
                                    void onCsvSampleSheet(e.target.files?.[0] ?? null);
                                    e.target.value = '';
                                }}
                            />
                        </label>
                    </div>
                    {csvImportNote ? <p className="text-[11px] text-[var(--text-primary)]">{csvImportNote}</p> : null}

                    <label className="block text-xs font-semibold text-[var(--text-secondary)]">Barcode sample names (optional)
                        <textarea
                            aria-label="Barcode sample names"
                            rows={4}
                            value={barcodeSampleText}
                            onChange={(event) => onChangeBarcodeSampleText(event.target.value)}
                            placeholder={'barcode01\tplasmid_A\nbarcode02\tplasmid_B'}
                            className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-2 font-mono text-sm text-[var(--text-primary)]"
                        />
                        <span className="mt-1 block font-normal">
                            MinKNOW demultiplexes this kit as it basecalls. Names entered here label its output and are filled in when you basecall the run in BMS.
                        </span>
                        {barcodeSampleError ? <span role="alert" className="mt-1 block font-normal text-[var(--warning)]">{barcodeSampleError}</span> : null}
                    </label>

                    {barcodeSamples.length > 0 && !barcodeSampleError ? (
                        <details className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2">
                            <summary className="cursor-pointer text-[11px] font-semibold text-[var(--text-primary)]">
                                Per-barcode sample types ({barcodeSamples.length})
                            </summary>
                            <div className="mt-2 max-h-36 space-y-1.5 overflow-y-auto">
                                {barcodeSamples.map((entry) => (
                                    <div key={entry.barcode} className="flex items-center justify-between gap-2 text-[11px]">
                                        <span className="font-mono text-[var(--text-primary)]">
                                            {entry.barcode} ({entry.alias})
                                        </span>
                                        <select
                                            aria-label={`Sample type for ${entry.barcode}`}
                                            value={barcodeSampleTypes[entry.barcode] ?? 'test_sample'}
                                            onChange={(e) => onChangeBarcodeSampleType(entry.barcode, e.target.value as OntBarcodeSampleType)}
                                            className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-1.5 py-0.5 text-[11px] text-[var(--text-primary)]"
                                        >
                                            {SAMPLE_TYPE_OPTIONS.map((opt) => (
                                                <option key={opt.value} value={opt.value}>{opt.label}</option>
                                            ))}
                                        </select>
                                    </div>
                                ))}
                            </div>
                        </details>
                    ) : null}

                    <div className="flex flex-wrap gap-x-4 gap-y-1 pt-1 text-[11px]">
                        <label className="flex items-center gap-1.5">
                            <input type="checkbox" checked={trimBarcodes} onChange={(e) => onChangeTrimBarcodes(e.target.checked)} />
                            Trim barcodes
                        </label>
                        <label className="flex items-center gap-1.5">
                            <input type="checkbox" checked={barcodesBothEnds} onChange={(e) => onChangeBarcodesBothEnds(e.target.checked)} />
                            Require both ends
                        </label>
                        <label className="flex items-center gap-1.5">
                            <input type="checkbox" checked={ignoreUnspecifiedBarcodes} onChange={(e) => onChangeIgnoreUnspecifiedBarcodes(e.target.checked)} />
                            Ignore unspecified
                        </label>
                    </div>
                </div>
            ) : null}

            {flowCellPresent && !availableKits.length ? (
                <p role="status" className="text-xs text-[var(--text-secondary)]">
                    MinKNOW detects this cell but offers no sequencing kits for it. Test cells are used for hardware checks in MinKNOW. DNA and RNA sequencing kits appear with their matching sequencing cell.
                </p>
            ) : null}
        </>
    );
}
