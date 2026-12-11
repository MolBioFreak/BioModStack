import { useState } from 'react';
import { BULK_CONTENT_OPTIONS } from './ontRunSetupHelpers';

interface OntRunSetupOutputSectionProps {
    outputOverrideCount: number;
    outputPod5: boolean;
    onChangeOutputPod5: (checked: boolean) => void;
    outputFastq: boolean;
    onChangeOutputFastq: (checked: boolean) => void;
    outputFastqCompress: boolean;
    onChangeOutputFastqCompress: (checked: boolean) => void;
    outputBam: boolean;
    onChangeOutputBam: (checked: boolean) => void;
    outputBamPrimaryOnly: boolean;
    onChangeOutputBamPrimaryOnly: (checked: boolean) => void;
    splitFilesByBarcode: boolean;
    onChangeSplitFilesByBarcode: (checked: boolean) => void;
    splitPod5ByBarcode: boolean;
    onChangeSplitPod5ByBarcode: (checked: boolean) => void;
    pod5ReadsPerFile: string;
    onChangePod5ReadsPerFile: (value: string) => void;
    pod5BasesPerBatch: string;
    onChangePod5BasesPerBatch: (value: string) => void;
    pod5BatchDuration: string;
    onChangePod5BatchDuration: (value: string) => void;
    fastqReadsPerFile: string;
    onChangeFastqReadsPerFile: (value: string) => void;
    fastqBasesPerBatch: string;
    onChangeFastqBasesPerBatch: (value: string) => void;
    fastqBatchDuration: string;
    onChangeFastqBatchDuration: (value: string) => void;
    bamReadsPerFile: string;
    onChangeBamReadsPerFile: (value: string) => void;
    bamBasesPerBatch: string;
    onChangeBamBasesPerBatch: (value: string) => void;
    bamBatchDuration: string;
    onChangeBamBatchDuration: (value: string) => void;
    generateBulkFile: boolean;
    onChangeGenerateBulkFile: (checked: boolean) => void;
    bulkFileContent: string[];
    onToggleBulkContent: (item: string) => void;
    outputSubdirectories: string[];
    outputSubdirectory: string;
    onChangeOutputSubdirectory: (value: string) => void;
    subdirError: string;
}

export default function OntRunSetupOutputSection({
    outputOverrideCount,
    outputPod5,
    onChangeOutputPod5,
    outputFastq,
    onChangeOutputFastq,
    outputFastqCompress,
    onChangeOutputFastqCompress,
    outputBam,
    onChangeOutputBam,
    outputBamPrimaryOnly,
    onChangeOutputBamPrimaryOnly,
    splitFilesByBarcode,
    onChangeSplitFilesByBarcode,
    splitPod5ByBarcode,
    onChangeSplitPod5ByBarcode,
    pod5ReadsPerFile,
    onChangePod5ReadsPerFile,
    pod5BasesPerBatch,
    onChangePod5BasesPerBatch,
    pod5BatchDuration,
    onChangePod5BatchDuration,
    fastqReadsPerFile,
    onChangeFastqReadsPerFile,
    fastqBasesPerBatch,
    onChangeFastqBasesPerBatch,
    fastqBatchDuration,
    onChangeFastqBatchDuration,
    bamReadsPerFile,
    onChangeBamReadsPerFile,
    bamBasesPerBatch,
    onChangeBamBasesPerBatch,
    bamBatchDuration,
    onChangeBamBatchDuration,
    generateBulkFile,
    onChangeGenerateBulkFile,
    bulkFileContent,
    onToggleBulkContent,
    outputSubdirectories,
    outputSubdirectory,
    onChangeOutputSubdirectory,
    subdirError,
}: OntRunSetupOutputSectionProps) {
    const [batchModes, setBatchModes] = useState<Record<'POD5' | 'FASTQ' | 'BAM', 'reads' | 'bases'>>({
        POD5: pod5BasesPerBatch && !pod5ReadsPerFile ? 'bases' : 'reads',
        FASTQ: fastqBasesPerBatch && !fastqReadsPerFile ? 'bases' : 'reads',
        BAM: bamBasesPerBatch && !bamReadsPerFile ? 'bases' : 'reads',
    });
    return (
        <details className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]">
            <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">
                Output & Storage{outputOverrideCount ? ` (${outputOverrideCount} custom)` : ''}
            </summary>
            <div className="mt-2.5 space-y-2.5 text-[11px]">
                <div className="flex flex-wrap gap-x-4 gap-y-1.5 text-[var(--text-primary)]">
                    <label className="flex items-center gap-1.5">
                        <input type="checkbox" checked={outputPod5} onChange={(e) => onChangeOutputPod5(e.target.checked)} />
                        POD5
                    </label>
                    <label className="flex items-center gap-1.5">
                        <input type="checkbox" checked={outputFastq} onChange={(e) => onChangeOutputFastq(e.target.checked)} />
                        FASTQ
                    </label>
                    {outputFastq ? (
                        <label className="flex items-center gap-1.5 text-[var(--text-secondary)]">
                            <input type="checkbox" checked={outputFastqCompress} onChange={(e) => onChangeOutputFastqCompress(e.target.checked)} />
                            Gzip FASTQ
                        </label>
                    ) : null}
                    <label className="flex items-center gap-1.5">
                        <input type="checkbox" checked={outputBam} onChange={(e) => onChangeOutputBam(e.target.checked)} />
                        BAM
                    </label>
                    {outputBam ? (
                        <label className="flex items-center gap-1.5 text-[var(--text-secondary)]">
                            <input type="checkbox" checked={outputBamPrimaryOnly} onChange={(e) => onChangeOutputBamPrimaryOnly(e.target.checked)} />
                            Primary alignment only
                        </label>
                    ) : null}
                </div>

                <div className="flex flex-wrap gap-x-4 gap-y-1">
                    <label className="flex items-center gap-1.5">
                        <input type="checkbox" checked={splitFilesByBarcode} onChange={(e) => onChangeSplitFilesByBarcode(e.target.checked)} />
                        Split FASTQ/BAM by barcode
                    </label>
                    <label className="flex items-center gap-1.5">
                        <input type="checkbox" checked={splitPod5ByBarcode} onChange={(e) => onChangeSplitPod5ByBarcode(e.target.checked)} />
                        Split POD5 by barcode
                    </label>
                </div>

                <div className="space-y-1.5 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2">
                    <div className="font-semibold text-[var(--text-primary)]">Per-format batching (optional — reads/file OR bases/batch)</div>
                    <div className="grid grid-cols-4 items-center gap-1.5 text-[10px]">
                        <span />
                        <span>Size mode</span>
                        <span>Target</span>
                        <span>Duration (s)</span>

                        {([
                            ['POD5', pod5ReadsPerFile, onChangePod5ReadsPerFile, pod5BasesPerBatch, onChangePod5BasesPerBatch, pod5BatchDuration, onChangePod5BatchDuration],
                            ['FASTQ', fastqReadsPerFile, onChangeFastqReadsPerFile, fastqBasesPerBatch, onChangeFastqBasesPerBatch, fastqBatchDuration, onChangeFastqBatchDuration],
                            ['BAM', bamReadsPerFile, onChangeBamReadsPerFile, bamBasesPerBatch, onChangeBamBasesPerBatch, bamBatchDuration, onChangeBamBatchDuration],
                        ] as const).map(([label, readsVal, setReads, basesVal, setBases, durVal, setDur]) => {
                            const mode = batchModes[label];
                            const targetVal = mode === 'bases' ? basesVal : readsVal;
                            return (
                                <div key={label} className="contents">
                                    <span className="font-semibold text-[var(--text-primary)]">{label}</span>
                                    <select
                                        aria-label={`${label} batch size mode`}
                                        value={mode}
                                        onChange={(e) => {
                                            const next = e.target.value as 'reads' | 'bases';
                                            setBatchModes((prev) => ({ ...prev, [label]: next }));
                                            if (next === 'bases') {
                                                setBases(readsVal || basesVal || '');
                                                setReads('');
                                            } else {
                                                setReads(basesVal || readsVal || '');
                                                setBases('');
                                            }
                                        }}
                                        className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-1 py-0.5 text-[var(--text-primary)]"
                                    >
                                        <option value="reads">Reads/file</option>
                                        <option value="bases">Bases/batch</option>
                                    </select>
                                    <input
                                        aria-label={`${label} ${mode === 'bases' ? 'bases per batch' : 'reads per file'}`}
                                        type="number"
                                        min={0}
                                        value={targetVal}
                                        onChange={(e) => {
                                            if (mode === 'bases') {
                                                setBases(e.target.value);
                                                if (readsVal) setReads('');
                                            } else {
                                                setReads(e.target.value);
                                                if (basesVal) setBases('');
                                            }
                                        }}
                                        className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-1.5 py-0.5 text-[var(--text-primary)]"
                                    />
                                    <input
                                        aria-label={`${label} batch duration (s)`}
                                        type="number"
                                        min={0}
                                        value={durVal}
                                        onChange={(e) => setDur(e.target.value)}
                                        className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-1.5 py-0.5 text-[var(--text-primary)]"
                                    />
                                </div>
                            );
                        })}
                    </div>
                </div>

                <div className="space-y-1.5">
                    <label className="flex items-center gap-1.5 font-semibold text-[var(--text-primary)]">
                        <input type="checkbox" checked={generateBulkFile} onChange={(e) => onChangeGenerateBulkFile(e.target.checked)} />
                        Record Bulk FAST5 file
                    </label>
                    {generateBulkFile ? (
                        <div className="flex flex-wrap gap-x-3 gap-y-1 pl-4">
                            {BULK_CONTENT_OPTIONS.map((item) => (
                                <label key={item} className="flex items-center gap-1 font-mono text-[10px]">
                                    <input
                                        type="checkbox"
                                        checked={bulkFileContent.includes(item)}
                                        onChange={() => onToggleBulkContent(item)}
                                    />
                                    {item}
                                </label>
                            ))}
                        </div>
                    ) : null}
                </div>

                <div className="space-y-1">
                    <label className="block font-semibold text-[var(--text-primary)]">Output subdirectory (optional)
                        <div className="mt-1 flex gap-1.5">
                            {outputSubdirectories.length > 0 ? (
                                <select
                                    aria-label="Existing output subdirectory"
                                    value={outputSubdirectories.includes(outputSubdirectory) ? outputSubdirectory : ''}
                                    onChange={(e) => onChangeOutputSubdirectory(e.target.value)}
                                    className="w-1/2 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                                >
                                    <option value="">Default folder</option>
                                    {outputSubdirectories.map((dir) => (
                                        <option key={dir} value={dir}>{dir}</option>
                                    ))}
                                </select>
                            ) : null}
                            <input
                                aria-label="Output subdirectory name"
                                type="text"
                                placeholder="New or existing folder name"
                                value={outputSubdirectory}
                                onChange={(e) => onChangeOutputSubdirectory(e.target.value)}
                                className={`${outputSubdirectories.length > 0 ? 'w-1/2' : 'w-full'} rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 font-mono text-xs text-[var(--text-primary)]`}
                            />
                        </div>
                    </label>
                    {subdirError ? <p className="text-[var(--warning)]">{subdirError}</p> : null}
                </div>
            </div>
        </details>
    );
}
