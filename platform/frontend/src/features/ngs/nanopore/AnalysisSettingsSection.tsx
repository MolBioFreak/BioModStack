import ontConsensusSchema from '../../../../../../schemas/ngs_molbio/ngs-ont-fastq_qc-v1.schema.json';
import { type WorkflowKey } from '../../../components/ngs/NanoporeWorkflowChooser';
import { coerceIntegerInput, normalizeFastqMinimapPreset } from './helpers';
import { AdvancedControlsCard, type AdvancedControlsCardProps } from './AdvancedControlsCard';
import {
    FASTQ_DEFAULT_MIN_READ_LENGTH_BP,
    FASTQ_MAX_EXPECTED_PLASMID_SIZE_BP,
    FASTQ_MAX_MIN_READ_LENGTH_BP,
    FASTQ_MINIMAP_PRESETS,
    TASK_FLOW_CARD,
    TASK_FLOW_LABEL,
    TASK_FLOW_PANEL,
    type DoradoMode,
    type DoradoMolecule,
    type InputSource,
    type MinimapPreset,
} from './types';

interface AnalysisSettingsSectionProps {
    selectedWorkflow: WorkflowKey;
    inputSource: InputSource;
    doradoMolecule: DoradoMolecule;
    doradoMode: DoradoMode;
    allowMultiplePod5Runs: boolean;
    onAllowMultiplePod5RunsChange: (checked: boolean) => void;
    trimAdapters: boolean;
    onTrimAdaptersChange: (checked: boolean) => void;
    estimatePolyA: boolean;
    onEstimatePolyAChange: (checked: boolean) => void;
    polyAContext: 'molecule_end' | 'plasmid';
    onPolyAContextChange: (value: 'molecule_end' | 'plasmid') => void;
    polyAFrontFlank: string;
    onPolyAFrontFlankChange: (value: string) => void;
    polyARearFlank: string;
    onPolyARearFlankChange: (value: string) => void;
    bamForceRealign: boolean;
    onBamForceRealignChange: (checked: boolean) => void;
    runAssembly: boolean;
    onRunAssemblyChange: (checked: boolean) => void;
    usesExpectedPlasmidSize: boolean;
    samtoolsConsensusConfig: string | null;
    onSamtoolsConsensusConfigChange: (value: string | null) => void;
    fastqQcSettingAvailable: boolean;
    runFastqQc: boolean;
    onRunFastqQcChange: (checked: boolean) => void;
    autoExpectedPlasmidSize: boolean;
    onAutoExpectedPlasmidSizeChange: (auto: boolean) => void;
    expectedReferenceLength?: number;
    expectedPlasmidSize: string;
    onExpectedPlasmidSizeChange: (value: string) => void;
    minFastqReadLength: number;
    onMinFastqReadLengthChange: (value: number) => void;
    fastqMinimap2Preset: MinimapPreset;
    onFastqMinimap2PresetChange: (preset: MinimapPreset) => void;
    fastqMinimap2AllowSecondary: boolean;
    onFastqMinimap2AllowSecondaryChange: (checked: boolean) => void;
    advancedProps: AdvancedControlsCardProps;
}

export function AnalysisSettingsSection({
    selectedWorkflow,
    inputSource,
    doradoMolecule,
    doradoMode,
    allowMultiplePod5Runs,
    onAllowMultiplePod5RunsChange,
    trimAdapters,
    onTrimAdaptersChange,
    estimatePolyA,
    onEstimatePolyAChange,
    polyAContext,
    onPolyAContextChange,
    polyAFrontFlank,
    onPolyAFrontFlankChange,
    polyARearFlank,
    onPolyARearFlankChange,
    bamForceRealign,
    onBamForceRealignChange,
    runAssembly,
    onRunAssemblyChange,
    usesExpectedPlasmidSize,
    samtoolsConsensusConfig,
    onSamtoolsConsensusConfigChange,
    fastqQcSettingAvailable,
    runFastqQc,
    onRunFastqQcChange,
    autoExpectedPlasmidSize,
    onAutoExpectedPlasmidSizeChange,
    expectedReferenceLength,
    expectedPlasmidSize,
    onExpectedPlasmidSizeChange,
    minFastqReadLength,
    onMinFastqReadLengthChange,
    fastqMinimap2Preset,
    onFastqMinimap2PresetChange,
    fastqMinimap2AllowSecondary,
    onFastqMinimap2AllowSecondaryChange,
    advancedProps,
}: AnalysisSettingsSectionProps) {
    return (
        <section className={TASK_FLOW_PANEL} data-testid="ngs-analysis-section" aria-labelledby="ngs-analysis-heading">
            <h2 id="ngs-analysis-heading" className={`${TASK_FLOW_LABEL} mb-3`}>Analysis settings</h2>
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                {/* Analysis Toggles — mode-aware: only relevant options shown */}
                <div className={`${TASK_FLOW_CARD} space-y-3`}>
                    <div className="text-sm font-semibold text-[var(--text-primary)]">Analysis options</div>
                    {inputSource === 'pod5' && (
                        <label className="flex items-center gap-3 cursor-pointer">
                            <input
                                type="checkbox"
                                aria-label="Allow POD5 from more than one run"
                                checked={allowMultiplePod5Runs}
                                onChange={(e) => onAllowMultiplePod5RunsChange(e.target.checked)}
                                className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)]"
                            />
                            <div>
                                <span className="text-sm text-[var(--text-primary)]">Allow POD5 from more than one run</span>
                                <p className="text-xs text-[var(--text-secondary)]">For a restarted flow cell or merged vendor files. Leave off when the same barcode means different samples in different runs.</p>
                            </div>
                        </label>
                    )}

                    {/* Trim adapters — POD5 only */}
                    {inputSource === 'pod5' && (
                        <label className="flex items-center gap-3 cursor-pointer">
                            <input
                                type="checkbox"
                                checked={trimAdapters}
                                onChange={(e) => onTrimAdaptersChange(e.target.checked)}
                                disabled={doradoMolecule === 'rna' || doradoMode === 'duplex'}
                                className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)]"
                            />
                            <div>
                                <span className="text-sm text-[var(--text-primary)]">Trim adapters{doradoMolecule === 'rna' ? ' (required for RNA)' : doradoMode === 'duplex' ? ' (fixed by duplex mode)' : ''}</span>
                            </div>
                        </label>
                    )}

                    {/* Poly(A) tail length — estimated by Dorado while basecalling */}
                    {inputSource === 'pod5' && doradoMode === 'simplex' && (
                        <div className="space-y-2" data-testid="ngs-poly-a">
                            <label className="flex items-center gap-3 cursor-pointer">
                                <input
                                    type="checkbox"
                                    aria-label="Estimate poly(A) tail length"
                                    checked={estimatePolyA}
                                    onChange={(e) => onEstimatePolyAChange(e.target.checked)}
                                    className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)]"
                                />
                                <div>
                                    <span className="text-sm text-[var(--text-primary)]">Estimate poly(A) tail length</span>
                                    <p className="text-xs text-[var(--text-secondary)]">One value per read, from Dorado.</p>
                                </div>
                            </label>
                            {estimatePolyA && doradoMolecule === 'dna' && (
                                <div className="ml-7 space-y-2">
                                    <label className="block text-xs text-[var(--text-secondary)]">Where the tail is
                                        <select aria-label="Where the tail is" value={polyAContext} onChange={(e) => onPolyAContextChange(e.target.value as 'molecule_end' | 'plasmid')} className="mt-1 block w-full bg-[var(--bg-tertiary)] rounded p-2 text-sm text-[var(--text-primary)]">
                                            <option value="molecule_end">End of the molecule (RNA, cDNA)</option>
                                            <option value="plasmid">Inside a plasmid</option>
                                        </select>
                                    </label>
                                    {polyAContext === 'plasmid' && (
                                        <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                                            <label className="block text-xs text-[var(--text-secondary)]">Sequence just before the tail
                                                <input aria-label="Sequence just before the tail" value={polyAFrontFlank} onChange={(e) => onPolyAFrontFlankChange(e.target.value)} placeholder="Paste sequence" spellCheck={false} className="mt-1 block w-full bg-[var(--bg-tertiary)] rounded p-2 font-mono text-sm text-[var(--text-primary)]" />
                                            </label>
                                            <label className="block text-xs text-[var(--text-secondary)]">Sequence just after the tail
                                                <input aria-label="Sequence just after the tail" value={polyARearFlank} onChange={(e) => onPolyARearFlankChange(e.target.value)} placeholder="Paste sequence" spellCheck={false} className="mt-1 block w-full bg-[var(--bg-tertiary)] rounded p-2 font-mono text-sm text-[var(--text-primary)]" />
                                            </label>
                                        </div>
                                    )}
                                </div>
                            )}
                        </div>
                    )}

                    {/* BAM realignment toggle */}
                    {inputSource === 'bam' && (
                        <label className="flex items-center gap-3 cursor-pointer">
                            <input
                                type="checkbox"
                                checked={bamForceRealign}
                                onChange={(e) => onBamForceRealignChange(e.target.checked)}
                                className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)]"
                            />
                            <div>
                                <span className="text-sm text-[var(--text-primary)]">Force BAM realignment (Dorado aligner)</span>
                                <p className="text-xs text-[var(--text-secondary)]">Default: pass-through.</p>
                            </div>
                        </label>
                    )}

                    {/* Assembly is required by clone validation and optional for construct screening. */}
                    {(selectedWorkflow === 'clone' || selectedWorkflow === 'constructScreening') && (
                        <label className={`flex items-center gap-3 ${selectedWorkflow === 'clone' ? 'cursor-not-allowed opacity-75' : 'cursor-pointer'}`}>
                            <input
                                type="checkbox"
                                checked={selectedWorkflow === 'clone' || runAssembly}
                                onChange={(e) => {
                                    if (selectedWorkflow === 'constructScreening') onRunAssemblyChange(e.target.checked);
                                }}
                                disabled={selectedWorkflow === 'clone'}
                                className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)] disabled:cursor-not-allowed"
                            />
                            <div>
                                <span className="text-sm text-[var(--text-primary)]">Consensus assembly (wf-clone-validation)</span>
                                <p className="text-xs text-[var(--text-secondary)]">
                                    {selectedWorkflow === 'clone' ? 'Required by the selected clone-validation workflow.' : 'Optional for construct screening.'}
                                </p>
                            </div>
                        </label>
                    )}

                    {usesExpectedPlasmidSize && (
                        <label className="text-sm text-[var(--text-primary)]">
                            Samtools consensus preset
                            <select aria-label="Samtools consensus preset" value={samtoolsConsensusConfig ?? ''}
                                onChange={(event) => onSamtoolsConsensusConfigChange(event.target.value || null)}
                                className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5">
                                {ontConsensusSchema.properties.samtools_consensus_config.enum.map((preset) => (
                                    <option key={preset ?? ''} value={preset ?? ''}>{preset ?? 'Unchanged — native Bayesian defaults'}</option>
                                ))}
                            </select>
                            <p className="text-xs text-[var(--text-secondary)]">{ontConsensusSchema.properties.samtools_consensus_config.description}</p>
                        </label>
                    )}

                    {/* FASTQ/plasmid QC is an executable optional stage. */}
                    {fastqQcSettingAvailable && (
                        <label className="flex items-center gap-3 cursor-pointer">
                            <input
                                type="checkbox"
                                checked={runFastqQc}
                                onChange={(e) => onRunFastqQcChange(e.target.checked)}
                                className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)]"
                            />
                            <div>
                                <span className="text-sm text-[var(--text-primary)]">FASTQ plasmid QC</span>
                                <p className="text-xs text-[var(--text-secondary)]">Runs the optional alignment, coverage, consensus, and multimer evidence stage when this input supports it.</p>
                            </div>
                        </label>
                    )}

                    {usesExpectedPlasmidSize && runFastqQc && (
                        <div className="text-xs text-[var(--text-secondary)]">
                            <label>
                                Expected plasmid size mode
                                <select aria-label="Expected plasmid size mode" value={autoExpectedPlasmidSize ? 'auto' : 'override'}
                                    onChange={(event) => onAutoExpectedPlasmidSizeChange(event.target.value === 'auto')}
                                    className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5">
                                    <option value="auto">Auto — selected reference</option>
                                    <option value="override">Explicit size</option>
                                </select>
                            </label>
                            {autoExpectedPlasmidSize ? <p role="status">{expectedReferenceLength
                                ? `Auto: ${expectedReferenceLength.toLocaleString()} bp from selected reference`
                                : 'Auto: resolved from selected reference at launch'}</p> : <label>
                                Expected plasmid size (bp)
                                <input aria-label="Expected plasmid size (bp)" type="number" min={1} max={FASTQ_MAX_EXPECTED_PLASMID_SIZE_BP}
                                    value={expectedPlasmidSize} onChange={(event) => onExpectedPlasmidSizeChange(event.target.value)}
                                    className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm" />
                            </label>}
                            <p>Read-length / plasmid-length estimate; not biological copy number. Explicit range: 1–100,000,000 bp.</p>
                        </div>
                    )}

                    {inputSource === 'fastq' && runFastqQc && (
                        <div className="space-y-3 border-t border-[var(--border-primary)] pt-3">
                            <div className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">FASTQ QC core controls</div>
                            <div className="grid grid-cols-1 md:grid-cols-3 gap-3">
                                <label className="text-xs text-[var(--text-secondary)]">
                                    Min read length (bp)
                                    <input
                                        type="number"
                                        min={0}
                                        max={FASTQ_MAX_MIN_READ_LENGTH_BP}
                                        value={minFastqReadLength}
                                        onChange={(e) => onMinFastqReadLengthChange(coerceIntegerInput(
                                            e.target.value,
                                            FASTQ_DEFAULT_MIN_READ_LENGTH_BP,
                                            0,
                                            FASTQ_MAX_MIN_READ_LENGTH_BP,
                                        ))}
                                        className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                                    />
                                </label>

                                <label className="text-xs text-[var(--text-secondary)]">
                                    Alignment preset (`minimap2 -x`)
                                    <select
                                        value={fastqMinimap2Preset}
                                        onChange={(e) => onFastqMinimap2PresetChange(normalizeFastqMinimapPreset(e.target.value))}
                                        className="mt-1 w-full bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                                    >
                                        {Object.entries(FASTQ_MINIMAP_PRESETS).map(([preset, label]) => (
                                            <option key={preset} value={preset}>{label}</option>
                                        ))}
                                    </select>
                                </label>
                            </div>

                            <label className="flex items-center gap-2 cursor-pointer">
                                <input
                                    type="checkbox"
                                    checked={fastqMinimap2AllowSecondary}
                                    onChange={(e) => onFastqMinimap2AllowSecondaryChange(e.target.checked)}
                                    className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)]"
                                />
                                <span className="text-xs text-[var(--text-secondary)]">Keep secondary alignments</span>
                            </label>
                        </div>
                    )}
                </div>

                <AdvancedControlsCard {...advancedProps} />
            </div>
        </section>
    );
}
