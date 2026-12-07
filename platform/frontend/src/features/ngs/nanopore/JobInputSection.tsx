import { Pod5Upload } from '../../../components/ngs/Pod5Upload';
import { RawSignalPod5Input } from '../../../components/ngs/RawSignalPod5Input';
import { DesktopPathBrowseButton } from '../../../components/ui/DesktopPathBrowseButton';
import { formatPathDisplay } from './helpers';
import {
    TASK_FLOW_CARD,
    TASK_FLOW_LABEL,
    TASK_FLOW_PANEL,
    type InputSource,
    type PathPickerState,
} from './types';

interface GpuOption {
    index: number;
    label: string;
}

interface JobInputSectionProps {
    jobName: string;
    onJobNameChange: (value: string) => void;
    executionTargetId: string | null;
    inputSource: InputSource;
    effectiveDoradoDevice: string;
    pinnedGpus: number[];
    onPinnedGpusChange: (gpus: number[]) => void;
    gpuOptions: GpuOption[];
    inputOptions: Array<{ key: InputSource | 'blow5'; label: string }>;
    selectedInputKey: InputSource | 'blow5';
    rawSignalOrigin: boolean;
    onSelectInputOption: (key: InputSource | 'blow5') => void;
    exactDomainExperimentId: string | null;
    pod5Dir: string;
    onPod5DirChange: (value: string) => void;
    pod5Uploading: boolean;
    onPod5UploadingChange: (busy: boolean) => void;
    bamPath: string;
    onBamPathChange: (value: string) => void;
    fastqPath: string;
    onFastqPathChange: (value: string) => void;
    onOpenPathPicker: (next: PathPickerState) => void;
}

export function JobInputSection({
    jobName,
    onJobNameChange,
    executionTargetId,
    inputSource,
    effectiveDoradoDevice,
    pinnedGpus,
    onPinnedGpusChange,
    gpuOptions,
    inputOptions,
    selectedInputKey,
    rawSignalOrigin,
    onSelectInputOption,
    exactDomainExperimentId,
    pod5Dir,
    onPod5DirChange,
    pod5Uploading,
    onPod5UploadingChange,
    bamPath,
    onBamPathChange,
    fastqPath,
    onFastqPathChange,
    onOpenPathPicker,
}: JobInputSectionProps) {
    return (
        <section className={TASK_FLOW_PANEL} data-testid="ngs-job-input-section" aria-labelledby="ngs-job-input-heading">
            <h2 id="ngs-job-input-heading" className={`${TASK_FLOW_LABEL} mb-3`}>Job and input</h2>
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                <div className={TASK_FLOW_CARD}>
                    <label className="block text-sm font-medium text-[var(--text-secondary)] mb-2">Job Name *</label>
                    <input
                        type="text"
                        value={jobName}
                        onChange={(e) => onJobNameChange(e.target.value)}
                        placeholder="my_nanopore_run"
                        className="w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-2 text-[var(--text-primary)]"
                    />
                    {executionTargetId ? (
                        <p className="mt-4 text-xs text-[var(--text-secondary)]">Worker scheduler owns GPU assignment; controller GPU pins are not sent. Existing POD5, FASTQ and supported BAM computations can run on the selected worker. Instrument acquisition and control remain local.</p>
                    ) : inputSource === 'fastq' || effectiveDoradoDevice === 'cpu' ? (
                        <div className="mt-4 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)]/60 px-3 py-2" data-testid="ngs-gpu-cpu-only">
                            <div className="text-sm font-medium text-[var(--text-secondary)]">GPU assignment</div>
                            <p className="mt-1 text-xs text-[var(--text-secondary)]">CPU execution selected. GPU pinning is not applicable.</p>
                        </div>
                    ) : (
                        <label className="mt-4 block text-sm font-medium text-[var(--text-secondary)]">
                            GPU assignment
                            <select
                                aria-label="GPU assignment"
                                data-testid="ngs-gpu-assignment"
                                value={pinnedGpus.length === 1 ? String(pinnedGpus[0]) : ''}
                                onChange={(event) => onPinnedGpusChange(event.target.value ? [Number(event.target.value)] : [])}
                                className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-2 text-[var(--text-primary)]"
                            >
                                <option value="">Scheduler auto</option>
                                {gpuOptions.map((gpu) => <option key={gpu.index} value={gpu.index}>{gpu.label}</option>)}
                            </select>
                        </label>
                    )}
                    {effectiveDoradoDevice !== 'cpu' && !executionTargetId && inputSource !== 'fastq' && pinnedGpus.length > 1 && <p role="alert" className="mt-2 text-xs text-[var(--warning)]">This saved job contains multiple GPU pins. Select one GPU or Scheduler auto before submitting this NGS job.</p>}
                </div>

                {/* Data Source */}
                <div className={TASK_FLOW_CARD}>
                    <p className="block text-sm font-medium text-[var(--text-secondary)] mb-2">Primary input *</p>
                    <p className="mb-3 text-xs text-[var(--text-secondary)]">BLOW5/SLOW5 is validated, indexed and restored to POD5 here before Dorado basecalling. FASTQ contains bases and quality scores, not MM/ML modification probabilities; tandem modkit needs tagged BAM or modified-base calls from POD5.</p>
                    <div className="flex flex-wrap gap-2 mb-3">
                        {inputOptions.length === 1 ? <p className="text-sm text-[var(--text-primary)]">{inputOptions[0].label}</p> : inputOptions.map((source) => (
                            <button
                                key={source.key}
                                type="button"
                                onClick={() => onSelectInputOption(source.key)}
                                aria-pressed={selectedInputKey === source.key}
                                className={`min-w-0 flex-1 basis-32 px-3 py-2 rounded border text-sm text-left transition-colors ${selectedInputKey === source.key
                                    ? ''
                                    : 'border-[var(--border-primary)] bg-[var(--bg-tertiary)] text-[var(--text-secondary)]'
                                    }`}
                                style={selectedInputKey === source.key ? {
                                    borderColor: 'var(--accent-secondary)',
                                    backgroundColor: 'color-mix(in srgb, var(--accent-secondary) 12%, transparent)',
                                    color: 'var(--text-primary)',
                                } : undefined}
                            >
                                {source.label}
                            </button>
                        ))}
                    </div>

                    {inputSource === 'pod5' && rawSignalOrigin && (
                        <>
                            {pod5Dir && <p className="text-xs text-[var(--text-secondary)]">Restored POD5: <span className="font-mono break-all text-[var(--text-primary)]">{formatPathDisplay(pod5Dir)}</span></p>}
                            <RawSignalPod5Input domainExperimentId={exactDomainExperimentId} onPod5Directory={onPod5DirChange} onBusyChange={onPod5UploadingChange} />
                        </>
                    )}

                    {inputSource === 'pod5' && !rawSignalOrigin && (
                        <>
                            <div className="flex flex-wrap items-center gap-2">
                                <div className="min-w-0 flex-1 basis-40 bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-2 min-h-10">
                                    {pod5Dir ? (
                                        <span className="text-[var(--text-primary)] font-mono text-sm break-all">{formatPathDisplay(pod5Dir)}</span>
                                    ) : (
                                        <span className="text-[var(--text-secondary)] text-sm">Select POD5 directory</span>
                                    )}
                                </div>
                                <button
                                    type="button"
                                    disabled={pod5Uploading}
                                    aria-label="Browse POD5 folder"
                                    onClick={() => onOpenPathPicker({ field: 'pod5Dir', title: 'Select POD5 Directory', mode: 'directory', filter: 'unknown' })}
                                    className="px-3 py-2 rounded border border-[var(--border-primary)] text-[var(--text-primary)] text-sm hover:bg-[var(--bg-tertiary)] transition-colors"
                                >
                                    Browse folder
                                </button>
                                <DesktopPathBrowseButton
                                    directory
                                    title="Select POD5 Directory"
                                    defaultPath={pod5Dir || undefined}
                                    label="Browse Host…"
                                    ariaLabel="Browse host POD5 folder"
                                    disabled={pod5Uploading}
                                    onSelect={(paths) => {
                                        if (paths[0]) {
                                            onPod5DirChange(paths[0]);
                                        }
                                    }}
                                />
                                {pod5Dir && (
                                    <button
                                        type="button"
                                        disabled={pod5Uploading}
                                        onClick={() => onPod5DirChange('')}
                                        className="px-3 py-2 rounded border border-[var(--border-primary)] text-[var(--text-secondary)] text-sm hover:text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors"
                                    >
                                        Clear
                                    </button>
                                )}
                            </div>
                            <Pod5Upload selectedDirectory={pod5Dir} onSelectDirectory={onPod5DirChange} onBusyChange={onPod5UploadingChange} />
                        </>
                    )}

                    {inputSource === 'bam' && (
                        <>
                            <div className="flex items-center gap-2">
                                <div className="flex-1 bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-2 min-h-10">
                                    {bamPath ? (
                                        <span className="text-[var(--text-primary)] font-mono text-sm break-all">{formatPathDisplay(bamPath)}</span>
                                    ) : (
                                        <span className="text-[var(--text-secondary)] text-sm">Select BAM file</span>
                                    )}
                                </div>
                                <button
                                    type="button"
                                    onClick={() => onOpenPathPicker({ field: 'bamPath', title: 'Select BAM File', mode: 'file', filter: 'bam' })}
                                    className="px-3 py-2 rounded border border-[var(--border-primary)] text-[var(--text-primary)] text-sm hover:bg-[var(--bg-tertiary)] transition-colors"
                                >
                                    Browse
                                </button>
                                <DesktopPathBrowseButton
                                    title="Select BAM File"
                                    defaultPath={bamPath || undefined}
                                    filters={[{ name: 'BAM Files', extensions: ['bam'] }]}
                                    label="Browse Host…"
                                    ariaLabel="Browse host BAM file"
                                    onSelect={(paths) => {
                                        if (paths[0]) {
                                            onBamPathChange(paths[0]);
                                        }
                                    }}
                                />
                                {bamPath && (
                                    <button
                                        onClick={() => onBamPathChange('')}
                                        className="px-3 py-2 rounded border border-[var(--border-primary)] text-[var(--text-secondary)] text-sm hover:text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors"
                                    >
                                        Clear
                                    </button>
                                )}
                            </div>
                            <p className="text-xs text-[var(--text-secondary)] mt-1">
                                BAM pass-through by default; realign only when needed.
                            </p>
                        </>
                    )}

                    {inputSource === 'fastq' && (
                        <div className="flex items-center gap-2">
                            <div className="flex-1 bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-2 min-h-10">
                                {fastqPath ? (
                                    <span className="text-[var(--text-primary)] font-mono text-sm break-all">{formatPathDisplay(fastqPath)}</span>
                                ) : (
                                    <span className="text-[var(--text-secondary)] text-sm">Select FASTQ file</span>
                                )}
                            </div>
                            <button
                                type="button"
                                onClick={() => onOpenPathPicker({ field: 'fastqPath', title: 'Select FASTQ File', mode: 'file', filter: 'fastq' })}
                                className="px-3 py-2 rounded border border-[var(--border-primary)] text-[var(--text-primary)] text-sm hover:bg-[var(--bg-tertiary)] transition-colors"
                            >
                                Browse
                            </button>
                            <DesktopPathBrowseButton
                                title="Select FASTQ File"
                                defaultPath={fastqPath || undefined}
                                filters={[{ name: 'FASTQ Files', extensions: ['fastq', 'fq', 'gz'] }]}
                                label="Browse Host…"
                                ariaLabel="Browse host FASTQ file"
                                onSelect={(paths) => {
                                    if (paths[0]) {
                                        onFastqPathChange(paths[0]);
                                    }
                                }}
                            />
                            {fastqPath && (
                                <button
                                    onClick={() => onFastqPathChange('')}
                                    className="px-3 py-2 rounded border border-[var(--border-primary)] text-[var(--text-secondary)] text-sm hover:text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors"
                                >
                                    Clear
                                </button>
                            )}
                        </div>
                    )}
                </div>
            </div>
        </section>
    );
}
