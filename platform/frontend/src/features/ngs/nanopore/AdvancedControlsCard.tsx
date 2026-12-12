import { type WorkflowKey } from '../../../components/ngs/NanoporeWorkflowChooser';
import { coerceIntegerInput, coerceNumberInput } from './helpers';
import {
    FASTQ_DEFAULT_IGV_REPORT_FLANKING_BP,
    FASTQ_DEFAULT_IGV_REPORT_MAX_SITES,
    FASTQ_DEFAULT_IGV_TRACK_WINDOW_BP,
    FASTQ_MAX_IGV_REPORT_FLANKING_BP,
    FASTQ_MAX_IGV_REPORT_MAX_SITES,
    FASTQ_MAX_IGV_TRACK_WINDOW_BP,
    TASK_FLOW_CARD,
    type AssemblyTool,
    type BarcodeKit,
    type CloneFileField,
    type DoradoMode,
    type FlyeReadQuality,
    type InputSource,
    type PathField,
    type PathPickerState,
} from './types';

export interface AdvancedControlsCardProps {
    selectedWorkflow: WorkflowKey;
    inputSource: InputSource;
    doradoMode: DoradoMode;
    barcodeKit: BarcodeKit;
    cloneValidationControlsActive: boolean;
    runFastqQc: boolean;
    showAdvanced: boolean;
    onToggleShowAdvanced: () => void;
    batchSizeDraft: string;
    onBatchSizeDraftChange: (value: string) => void;
    validBatchSize: boolean;
    emitSummary: boolean;
    onEmitSummaryChange: (checked: boolean) => void;
    emitMoves: boolean;
    onEmitMovesChange: (checked: boolean) => void;
    igvTrackWindowBp: number;
    onIgvTrackWindowBpChange: (value: number) => void;
    igvReportMaxSites: number;
    onIgvReportMaxSitesChange: (value: number) => void;
    igvReportFlankingBp: number;
    onIgvReportFlankingBpChange: (value: number) => void;
    enableRotatingReferenceFrames: boolean;
    onEnableRotatingReferenceFramesChange: (checked: boolean) => void;
    rotationScanStepBp: number;
    onRotationScanStepBpChange: (value: number) => void;
    singleRefSplitMinMapq: number;
    onSingleRefSplitMinMapqChange: (value: number) => void;
    singleRefSplitMinSegmentBp: number;
    onSingleRefSplitMinSegmentBpChange: (value: number) => void;
    singleRefSplitMaxQueryGapBp: number;
    onSingleRefSplitMaxQueryGapBpChange: (value: number) => void;
    assemblyTool: AssemblyTool;
    onAssemblyToolChange: (tool: AssemblyTool) => void;
    assemblyApproxSize: number;
    onAssemblyApproxSizeChange: (value: number) => void;
    assemblyCoverage: number;
    onAssemblyCoverageChange: (value: number) => void;
    assemblyMinQuality: number;
    onAssemblyMinQualityChange: (value: number) => void;
    assemblyTrimLength: number;
    onAssemblyTrimLengthChange: (value: number) => void;
    wfCloneSample: string;
    onWfCloneSampleChange: (value: string) => void;
    cloneFiles: Record<CloneFileField, string>;
    onSetPathFieldValue: (field: PathField, value: string) => void;
    onOpenPathPicker: (next: PathPickerState) => void;
    wfCloneFlyeQuality: FlyeReadQuality;
    onWfCloneFlyeQualityChange: (value: FlyeReadQuality) => void;
    wfCloneExpectedCoverage: number;
    onWfCloneExpectedCoverageChange: (value: number) => void;
    wfCloneExpectedIdentity: number;
    onWfCloneExpectedIdentityChange: (value: number) => void;
    wfCloneCutsiteMismatch: number;
    onWfCloneCutsiteMismatchChange: (value: number) => void;
    wfClonePrimerMismatch: number;
    onWfClonePrimerMismatchChange: (value: number) => void;
    wfCloneNonUniformCoverage: boolean;
    onWfCloneNonUniformCoverageChange: (checked: boolean) => void;
    wfCloneCanuFast: boolean;
    onWfCloneCanuFastChange: (checked: boolean) => void;
    wfCloneLargeConstruct: boolean;
    onWfCloneLargeConstructChange: (checked: boolean) => void;
}

export function AdvancedControlsCard(props: AdvancedControlsCardProps) {
    const {
        selectedWorkflow, inputSource, doradoMode, barcodeKit, cloneValidationControlsActive,
        runFastqQc, showAdvanced, onToggleShowAdvanced, batchSizeDraft, onBatchSizeDraftChange,
        validBatchSize, emitSummary, onEmitSummaryChange, emitMoves, onEmitMovesChange,
        igvTrackWindowBp, onIgvTrackWindowBpChange, igvReportMaxSites, onIgvReportMaxSitesChange,
        igvReportFlankingBp, onIgvReportFlankingBpChange, enableRotatingReferenceFrames,
        onEnableRotatingReferenceFramesChange, rotationScanStepBp, onRotationScanStepBpChange,
        singleRefSplitMinMapq, onSingleRefSplitMinMapqChange, singleRefSplitMinSegmentBp,
        onSingleRefSplitMinSegmentBpChange, singleRefSplitMaxQueryGapBp, onSingleRefSplitMaxQueryGapBpChange,
        assemblyTool, onAssemblyToolChange, assemblyApproxSize, onAssemblyApproxSizeChange,
        assemblyCoverage, onAssemblyCoverageChange, assemblyMinQuality, onAssemblyMinQualityChange,
        assemblyTrimLength, onAssemblyTrimLengthChange, wfCloneSample, onWfCloneSampleChange,
        cloneFiles, onSetPathFieldValue, onOpenPathPicker, wfCloneFlyeQuality, onWfCloneFlyeQualityChange,
        wfCloneExpectedCoverage, onWfCloneExpectedCoverageChange, wfCloneExpectedIdentity,
        onWfCloneExpectedIdentityChange, wfCloneCutsiteMismatch, onWfCloneCutsiteMismatchChange,
        wfClonePrimerMismatch, onWfClonePrimerMismatchChange, wfCloneNonUniformCoverage,
        onWfCloneNonUniformCoverageChange, wfCloneCanuFast, onWfCloneCanuFastChange,
        wfCloneLargeConstruct, onWfCloneLargeConstructChange,
    } = props;

    return (
        <div className={`${TASK_FLOW_CARD} ${cloneValidationControlsActive && !barcodeKit ? 'xl:col-span-2' : 'xl:col-span-1'}`}>
            <button
                type="button"
                onClick={onToggleShowAdvanced}
                className="flex w-full items-center gap-2 text-sm text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)]"
                aria-expanded={showAdvanced}
                aria-controls="ngs-advanced-controls"
            >
                <svg className={`h-4 w-4 transition-transform ${showAdvanced ? 'rotate-90' : ''}`} viewBox="0 0 20 20" fill="currentColor">
                    <path fillRule="evenodd" d="M7.21 14.77a.75.75 0 01.02-1.06L11.168 10 7.23 6.29a.75.75 0 111.04-1.08l4.5 4.25a.75.75 0 01-1.06-.02z" clipRule="evenodd" />
                </svg>
                <span className="font-medium">{showAdvanced ? 'Hide advanced controls' : 'Show advanced controls'}</span>
            </button>
            {showAdvanced && (
                <div id="ngs-advanced-controls" className="mt-4 space-y-4 pl-6 border-l-2 border-[var(--border-primary)]">
                    {inputSource === 'pod5' && (
                        <div>
                            <label className="text-xs text-[var(--text-secondary)] mb-1 block">Dorado batch size (0 = native auto; positive integer)</label>
                            <input
                                type="number"
                                value={batchSizeDraft}
                                aria-label="Dorado batch size"
                                aria-invalid={!validBatchSize}
                                min={0}
                                step={1}
                                onChange={(e) => onBatchSizeDraftChange(e.target.value)}
                                placeholder={doradoMode === 'duplex' ? '32 (default)' : '64 (default)'}
                                className="w-32 bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-1.5 text-[var(--text-primary)] text-sm"
                            />
                        </div>
                    )}
                    {inputSource === 'pod5' && (
                        <label className="flex items-center gap-2 cursor-pointer">
                            <input
                                type="checkbox"
                                checked={emitSummary}
                                onChange={(e) => onEmitSummaryChange(e.target.checked)}
                                className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)]"
                            />
                            <span className="text-sm text-[var(--text-primary)]">Emit sequencing summary TSV</span>
                        </label>
                    )}
                    {inputSource === 'pod5' && (
                        <label
                            className={`flex items-center gap-2 ${doradoMode === 'duplex' ? 'cursor-not-allowed opacity-60' : 'cursor-pointer'}`}
                            title={doradoMode === 'duplex' ? 'Move-tag emission is unavailable for duplex until its move semantics are qualified.' : 'Persist mv, ts, and ns move-table evidence for aligned signal views.'}
                        >
                            <input
                                type="checkbox"
                                checked={doradoMode === 'simplex' && emitMoves}
                                disabled={doradoMode === 'duplex'}
                                onChange={(e) => onEmitMovesChange(e.target.checked)}
                                className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)]"
                            />
                            <span className="text-sm text-[var(--text-primary)]">Emit move tags for aligned signal views</span>
                        </label>
                    )}
                    {inputSource === 'fastq' && runFastqQc && (
                        <div className="space-y-3 border-t border-[var(--border-primary)] pt-3">
                            <div className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">IGV track/report tuning</div>
                            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                                <label className="text-xs text-[var(--text-secondary)]">
                                    IGV track window (bp)
                                    <input
                                        type="number"
                                        min={1}
                                        max={FASTQ_MAX_IGV_TRACK_WINDOW_BP}
                                        value={igvTrackWindowBp}
                                        onChange={(e) => onIgvTrackWindowBpChange(coerceIntegerInput(e.target.value, FASTQ_DEFAULT_IGV_TRACK_WINDOW_BP, 1, FASTQ_MAX_IGV_TRACK_WINDOW_BP))}
                                        className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                                    />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">
                                    IGV report max sites
                                    <input
                                        type="number"
                                        min={1}
                                        max={FASTQ_MAX_IGV_REPORT_MAX_SITES}
                                        value={igvReportMaxSites}
                                        onChange={(e) => onIgvReportMaxSitesChange(coerceIntegerInput(e.target.value, FASTQ_DEFAULT_IGV_REPORT_MAX_SITES, 1, FASTQ_MAX_IGV_REPORT_MAX_SITES))}
                                        className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                                    />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">
                                    IGV report flanking (bp)
                                    <input
                                        type="number"
                                        min={0}
                                        max={FASTQ_MAX_IGV_REPORT_FLANKING_BP}
                                        value={igvReportFlankingBp}
                                        onChange={(e) => onIgvReportFlankingBpChange(coerceIntegerInput(e.target.value, FASTQ_DEFAULT_IGV_REPORT_FLANKING_BP, 0, FASTQ_MAX_IGV_REPORT_FLANKING_BP))}
                                        className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                                    />
                                </label>
                            </div>
                        </div>
                    )}
                    {(selectedWorkflow === 'dna' || selectedWorkflow === 'clone' || selectedWorkflow === 'plasmidQc') && (
                        <div className="space-y-3 border-t border-[var(--border-primary)] pt-3">
                            <div className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">Plasmid dimer QC</div>
                            <label className="flex items-center gap-2 cursor-pointer">
                                <input type="checkbox" checked={enableRotatingReferenceFrames} onChange={(e) => onEnableRotatingReferenceFramesChange(e.target.checked)} className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)]" />
                                <span className="text-xs text-[var(--text-secondary)]">Evaluate circular-reference rotations</span>
                            </label>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3">
                                <label className="text-xs text-[var(--text-secondary)]">Rotation scan step (bp)
                                    <input type="number" min={1} max={10000} value={rotationScanStepBp} onChange={(e) => onRotationScanStepBpChange(coerceIntegerInput(e.target.value, 1, 1, 10000))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">Minimum split MAPQ
                                    <input type="number" min={0} max={60} value={singleRefSplitMinMapq} onChange={(e) => onSingleRefSplitMinMapqChange(coerceIntegerInput(e.target.value, 20, 0, 60))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">Minimum split segment (bp)
                                    <input type="number" min={1} max={1000000} value={singleRefSplitMinSegmentBp} onChange={(e) => onSingleRefSplitMinSegmentBpChange(coerceIntegerInput(e.target.value, 250, 1, 1000000))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">Maximum split query gap (bp)
                                    <input type="number" min={0} max={1000000} value={singleRefSplitMaxQueryGapBp} onChange={(e) => onSingleRefSplitMaxQueryGapBpChange(coerceIntegerInput(e.target.value, 500, 0, 1000000))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                            </div>
                        </div>
                    )}
                    {cloneValidationControlsActive && (
                        <div className="space-y-3 border-t border-[var(--border-primary)] pt-3">
                            <div className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">wf-clone-validation</div>
                            <div className="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-4 gap-3">
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Assembly tool
                                    <select value={assemblyTool} onChange={(e) => onAssemblyToolChange(e.target.value as AssemblyTool)} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm">
                                        <option value="flye">Flye (default)</option>
                                        <option value="canu">Canu</option>
                                    </select>
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Approx plasmid size (bp)
                                    <input type="number" min={1} value={assemblyApproxSize} onChange={(e) => onAssemblyApproxSizeChange(Math.max(1, parseInt(e.target.value || '7000', 10)))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Assembly coverage
                                    <input type="number" min={1} value={assemblyCoverage} onChange={(e) => onAssemblyCoverageChange(Math.max(1, parseInt(e.target.value || '60', 10)))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Min quality
                                    <input type="number" min={0} value={assemblyMinQuality} onChange={(e) => onAssemblyMinQualityChange(Math.max(0, parseInt(e.target.value || '9', 10)))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)] md:col-span-2">
                                    Trim length (bp)
                                    <input type="number" min={0} value={assemblyTrimLength} onChange={(e) => onAssemblyTrimLengthChange(Math.max(0, parseInt(e.target.value || '0', 10)))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Sample name override
                                    <input type="text" value={wfCloneSample} onChange={(e) => onWfCloneSampleChange(e.target.value)} placeholder="auto from job name" className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                {([
                                    ['wfClonePrimers', 'Primers FASTA'],
                                    ['wfCloneInsertReference', 'Insert reference FASTA'],
                                    ['wfCloneHostReference', 'Host reference FASTA'],
                                    ['wfCloneRegionsBedfile', 'Regions BED file'],
                                ] as const).map(([field, label]) => (
                                    <div key={field} className="text-xs text-[var(--text-secondary)]">
                                        <label>{label} (optional)
                                            <input aria-label={label} value={cloneFiles[field]} onChange={(event) => onSetPathFieldValue(field, event.target.value)} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5" />
                                        </label>
                                        <button type="button" onClick={() => onOpenPathPicker({ field, title: `Select ${label}`, mode: 'file', filter: 'unknown' })}>Browse {label}</button>
                                    </div>
                                ))}
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Flye read quality
                                    <select value={wfCloneFlyeQuality} onChange={(e) => onWfCloneFlyeQualityChange(e.target.value as FlyeReadQuality)} disabled={assemblyTool !== 'flye'} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm disabled:opacity-40">
                                        <option value="nano-hq">nano-hq — Guppy5+/SUP or Q20 (default)</option>
                                        <option value="nano-corr">nano-corr — corrected reads</option>
                                        <option value="nano-raw">nano-raw — legacy/high-error reads</option>
                                    </select>
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Expected reference coverage (%)
                                    <input type="number" min={0} max={100} step="0.01" value={wfCloneExpectedCoverage} onChange={(e) => onWfCloneExpectedCoverageChange(coerceNumberInput(e.target.value, 95, 0, 100))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Expected reference identity (%)
                                    <input type="number" min={0} max={100} step="0.01" value={wfCloneExpectedIdentity} onChange={(e) => onWfCloneExpectedIdentityChange(coerceNumberInput(e.target.value, 99, 0, 100))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Cut-site mismatch allowance
                                    <input type="number" min={0} max={10} value={wfCloneCutsiteMismatch} onChange={(e) => onWfCloneCutsiteMismatchChange(coerceIntegerInput(e.target.value, 1, 0, 10))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Primer mismatch allowance
                                    <input type="number" min={0} max={10} value={wfClonePrimerMismatch} onChange={(e) => onWfClonePrimerMismatchChange(coerceIntegerInput(e.target.value, 2, 0, 10))} className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                                </label>
                                <label className="flex items-center gap-2 cursor-pointer">
                                    <input type="checkbox" checked={wfCloneNonUniformCoverage} onChange={(e) => onWfCloneNonUniformCoverageChange(e.target.checked)} disabled={assemblyTool !== 'flye'} className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)] disabled:opacity-40" />
                                    <span className="text-xs text-[var(--text-secondary)]">Non-uniform coverage / Flye metagenome mode</span>
                                </label>
                                <label className="flex items-center gap-2 cursor-pointer">
                                    <input type="checkbox" checked={wfCloneCanuFast} onChange={(e) => onWfCloneCanuFastChange(e.target.checked)} disabled={assemblyTool !== 'canu'} className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)] disabled:opacity-40" />
                                    <span className="text-xs text-[var(--text-secondary)]">Canu fast mode (may reduce contiguity)</span>
                                </label>
                                <label className="flex items-center gap-2 cursor-pointer md:col-span-2">
                                    <input type="checkbox" checked={wfCloneLargeConstruct} onChange={(e) => onWfCloneLargeConstructChange(e.target.checked)} className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)]" />
                                    <span className="text-xs text-[var(--text-secondary)]">Enable large construct mode</span>
                                </label>
                            </div>
                        </div>
                    )}
                </div>
            )}
        </div>
    );
}
