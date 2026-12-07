import doradoLock from '../../../../../../config/ngs/dorado_v2.1.2.lock.json';
import ontCloneSchema from '../../../../../../schemas/ngs_molbio/ngs-ont-clone_validation-v1.schema.json';
import {
    describeModification,
    modificationCatalog,
    modificationModelIds,
    toggleModification,
} from '../../../lib/doradoModifiedBases';
import { BarcodeSampleSheet } from '../../../components/ngs/BarcodeSampleSheet';
import { type WorkflowKey } from '../../../components/ngs/NanoporeWorkflowChooser';
import { DesktopPathBrowseButton } from '../../../components/ui/DesktopPathBrowseButton';
import { getQscoreLabel } from './helpers';
import {
    DORADO_MODELS,
    TASK_FLOW_CARD,
    TASK_FLOW_LABEL,
    TASK_FLOW_PANEL,
    type BarcodeKit,
    type DoradoMode,
    type DoradoModel,
    type DoradoMolecule,
    type InputSource,
} from './types';

interface BasecallingSectionProps {
    selectedWorkflow: WorkflowKey;
    inputSource: InputSource;
    cloneValidationControlsActive: boolean;
    doradoMolecule: DoradoMolecule;
    doradoMode: DoradoMode;
    onDoradoModeChange: (mode: DoradoMode) => void;
    doradoModel: DoradoModel;
    onDoradoModelChange: (model: DoradoModel) => void;
    duplexPairs: string;
    onDuplexPairsChange: (value: string) => void;
    barcodeKit: BarcodeKit;
    onBarcodeKitChange: (kit: BarcodeKit) => void;
    nativeBarcodeKit: boolean;
    barcodeBothEnds: boolean;
    onBarcodeBothEndsChange: (checked: boolean) => void;
    sampleSheet: string;
    onSampleSheetChange: (path: string) => void;
    onSampleSheetBlockerChange: (blocker: string) => void;
    selectedModifications: string[];
    onSelectedModificationsChange: (updater: (current: string[]) => string[]) => void;
    modifiedBases: string;
    canRunModkit: boolean;
    runModkit: boolean;
    onRunModkitChange: (checked: boolean) => void;
    modkitFilterThreshold: number | null;
    onModkitFilterThresholdChange: (value: number | null) => void;
    wfCloneBasecallerModel: string | undefined;
    declaredCloneModel: string;
    onWfCloneBasecallerModelChange: (model: string) => void;
    pinnedBasecallerModel: string;
    minQscore: number;
    onMinQscoreChange: (value: number) => void;
    bamMinMapq: number;
    onBamMinMapqChange: (value: number) => void;
}

export function BasecallingSection({
    selectedWorkflow,
    inputSource,
    cloneValidationControlsActive,
    doradoMolecule,
    doradoMode,
    onDoradoModeChange,
    doradoModel,
    onDoradoModelChange,
    duplexPairs,
    onDuplexPairsChange,
    barcodeKit,
    onBarcodeKitChange,
    nativeBarcodeKit,
    barcodeBothEnds,
    onBarcodeBothEndsChange,
    sampleSheet,
    onSampleSheetChange,
    onSampleSheetBlockerChange,
    selectedModifications,
    onSelectedModificationsChange,
    modifiedBases,
    canRunModkit,
    runModkit,
    onRunModkitChange,
    modkitFilterThreshold,
    onModkitFilterThresholdChange,
    wfCloneBasecallerModel,
    declaredCloneModel,
    onWfCloneBasecallerModelChange,
    pinnedBasecallerModel,
    minQscore,
    onMinQscoreChange,
    bamMinMapq,
    onBamMinMapqChange,
}: BasecallingSectionProps) {
    const cloneModelSchema = ontCloneSchema.properties.wf_clone_basecaller_model;
    const modificationOptions = modificationCatalog(doradoMolecule, doradoModel);

    return (
        <section className={TASK_FLOW_PANEL} data-testid="ngs-basecalling-section" aria-labelledby="ngs-basecalling-heading">
            <h2 id="ngs-basecalling-heading" className={`${TASK_FLOW_LABEL} mb-3`}>
                {inputSource === 'pod5' ? 'Basecalling and quality' : inputSource === 'bam' ? 'Alignment quality' : 'Consensus profile'}
            </h2>
            <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                {/* Locked P4 molecule, mode, and multiplexing controls */}
                {inputSource === 'pod5' && (
                    <div className={`${TASK_FLOW_CARD} space-y-3`}>
                        <div className="text-sm font-semibold text-[var(--text-primary)]">Read setup</div>
                        <div className="grid grid-cols-2 gap-3">
                            <div className="text-sm text-[var(--text-secondary)]">Molecule
                                <p className="mt-2 text-[var(--text-primary)]">{doradoMolecule === 'rna' ? 'RNA004 · 4 kHz' : 'DNA · R10.4.1 E8.2 · 5 kHz'}</p>
                            </div>
                            {doradoMolecule === 'dna' ? <label className="text-sm text-[var(--text-secondary)]">Strand mode
                                <select aria-label="Strand mode" value={doradoMode} onChange={(event) => onDoradoModeChange(event.target.value as DoradoMode)} className="block w-full mt-1 bg-[var(--bg-tertiary)] rounded p-2">
                                    <option value="simplex">One strand (simplex)</option>
                                    <option value="duplex" disabled={modifiedBases !== 'none' || Boolean(barcodeKit)}>Paired strands (duplex)</option>
                                </select>
                            </label> : <div className="text-sm text-[var(--text-secondary)]">Strand mode<p className="mt-2 text-[var(--text-primary)]">One strand (simplex)</p></div>}
                        </div>
                        {doradoMode === 'duplex' && (
                            <div className="block text-sm text-[var(--text-secondary)]">
                                <label htmlFor="ngs-duplex-pairs-input" className="block">Read pairs file</label>
                                <div className="mt-1 flex items-center gap-2">
                                    <input
                                        id="ngs-duplex-pairs-input"
                                        aria-label="Read pairs file"
                                        value={duplexPairs}
                                        onChange={(event) => onDuplexPairsChange(event.target.value)}
                                        placeholder="Select the file matching template and complement reads"
                                        className="min-w-0 flex-1 bg-[var(--bg-tertiary)] rounded p-2 text-[var(--text-primary)]"
                                    />
                                    <DesktopPathBrowseButton
                                        title="Select Read Pairs File"
                                        defaultPath={duplexPairs || undefined}
                                        label="Browse…"
                                        ariaLabel="Browse host read pairs file"
                                        onSelect={(paths) => {
                                            if (paths[0]) {
                                                onDuplexPairsChange(paths[0]);
                                            }
                                        }}
                                    />
                                </div>
                            </div>
                        )}
                        {selectedWorkflow === 'dna' && doradoMolecule === 'dna' && doradoMode === 'simplex' && (
                            <div className="grid grid-cols-2 gap-3">
                                <label className="text-sm text-[var(--text-secondary)]">Barcoding<select aria-label="Barcoding" value={barcodeKit} onChange={(event) => onBarcodeKitChange(event.target.value as BarcodeKit)} className="mt-1 block w-full bg-[var(--bg-tertiary)] rounded p-2 disabled:opacity-40">
                                    <option value="">No barcoding</option>
                                    <optgroup label="Rapid barcoding">
                                        <option value="SQK-RBK114-24">SQK-RBK114-24</option>
                                        <option value="SQK-RBK114-96">SQK-RBK114-96</option>
                                    </optgroup>
                                    <optgroup label="Native barcoding">
                                        <option value="SQK-NBD114-24">SQK-NBD114-24</option>
                                        <option value="SQK-NBD114-96">SQK-NBD114-96</option>
                                    </optgroup>
                                </select></label>
                                {nativeBarcodeKit && (
                                    <label className="flex items-center gap-2 self-end pb-2 text-sm text-[var(--text-primary)]">
                                        <input type="checkbox" aria-label="Require a barcode on both ends" checked={barcodeBothEnds} onChange={(event) => onBarcodeBothEndsChange(event.target.checked)} className="w-4 h-4 rounded border-[var(--border-primary)]" />
                                        Require a barcode on both ends
                                    </label>
                                )}
                                {barcodeKit && <div className="col-span-2"><BarcodeSampleSheet path={sampleSheet} kit={barcodeKit} onChange={onSampleSheetChange} onBlocker={onSampleSheetBlockerChange} /></div>}
                            </div>
                        )}
                        {(modifiedBases !== 'none' || barcodeKit) && <p className="text-xs text-[var(--text-secondary)]">Paired-strand calling cannot be combined with modification calling or barcoding in this installation.</p>}
                        <details className="text-xs text-[var(--text-secondary)]"><summary className="cursor-pointer">Model and runtime details</summary><div className="mt-2">Dorado {doradoLock.dorado.version}; model <code>{pinnedBasecallerModel}</code>.
                            {doradoMode === 'duplex' && <> Stereo model: <code>{doradoLock.models.stereo.id}</code>.</>}
                            {selectedModifications.length > 0 && <> Modification models: {modificationModelIds(selectedModifications, doradoMolecule, doradoModel).map((id) => <code key={id} className="mr-1">{id}</code>)}.</>}</div></details>
                    </div>
                )}

                {/* Basecalling Model */}
                {inputSource === 'pod5' && (
                    <div className={TASK_FLOW_CARD}>
                        <label className="block text-sm font-medium text-[var(--text-secondary)] mb-3">Basecalling quality</label>
                        <div className="grid grid-cols-3 gap-3">
                            {(Object.entries(DORADO_MODELS) as [DoradoModel, typeof DORADO_MODELS[DoradoModel]][]).map(([key, model]) => (
                                <button
                                    key={key}
                                    onClick={() => onDoradoModelChange(key)}
                                    aria-label={model.label}
                                    aria-pressed={doradoModel === key}
                                    className={`p-3 rounded-lg border-2 transition-all text-left disabled:opacity-40 disabled:cursor-not-allowed ${doradoModel === key
                                        ? ''
                                        : 'border-[var(--border-primary)] hover:border-[var(--border-secondary)] bg-[var(--bg-tertiary)]/60'
                                        }`}
                                    style={doradoModel === key ? {
                                        borderColor: 'var(--accent-secondary)',
                                        backgroundColor: 'color-mix(in srgb, var(--accent-secondary) 12%, transparent)',
                                    } : undefined}
                                >
                                    <div className="font-medium text-[var(--text-primary)] text-sm">{model.label}</div>
                                    <div className="text-xs text-[var(--text-secondary)] mt-1">{model.description}</div>
                                </button>
                            ))}
                        </div>
                    </div>
                )}

                {/* Modification calling: every pinned Dorado model for the selected basecaller */}
                {inputSource === 'pod5' && (
                    <div className={TASK_FLOW_CARD}>
                        <label className="block text-sm font-medium text-[var(--text-secondary)] mb-3">Modification calling</label>
                        <p className="mb-3 text-xs text-[var(--text-secondary)]">{selectedWorkflow === 'modified' ? 'Choose which modifications to call before analysis.' : 'Optional. Call modified bases while basecalling; turn on Generate methylation tables below for per-site results.'}</p>
                        {modificationOptions.length === 0 ? (
                            <p className="text-xs text-[var(--text-secondary)]">No modification models exist for {doradoMolecule.toUpperCase()} {DORADO_MODELS[doradoModel].label} basecalling. Choose High Accuracy or Super Accurate.</p>
                        ) : (
                            <div className="grid grid-cols-2 gap-2" role="group" aria-label="Modification models">
                                {modificationOptions.map((option) => {
                                    const checked = selectedModifications.includes(option.modification);
                                    const unavailable = doradoMode !== 'simplex';
                                    return (
                                        <label key={option.id} className={`flex items-start gap-2 p-2 rounded-lg border text-left ${checked ? 'border-[var(--accent-secondary)]' : 'border-[var(--border-primary)]'} ${unavailable ? 'opacity-40' : 'cursor-pointer'}`}>
                                            <input
                                                type="checkbox"
                                                aria-label={option.modification}
                                                checked={checked}
                                                disabled={unavailable}
                                                onChange={() => {
                                                    onSelectedModificationsChange((current) => toggleModification(current, modificationOptions, option.modification));
                                                }}
                                                className="mt-0.5"
                                            />
                                            <span>
                                                <span className="block text-sm font-medium text-[var(--text-primary)]">{option.modification.replace(/_/g, ' + ')}</span>
                                                <span className="block text-xs text-[var(--text-secondary)]">{describeModification(option)}</span>
                                            </span>
                                        </label>
                                    );
                                })}
                            </div>
                        )}
                        <p className="mt-3 text-xs text-[var(--text-secondary)]">Dorado runs one modification model per canonical base; choosing another model for the same base replaces it. Modification calling requires one-strand calling. On a barcoded run the calls stay in each barcode's reads.</p>
                    </div>
                )}

                {/* Methylation tables (modkit) — every DNA and plasmid method, from POD5/BLOW5 or tagged BAM */}
                {canRunModkit && Boolean(barcodeKit) && (
                    <div className={`${TASK_FLOW_CARD} space-y-2`} data-testid="ngs-methylation-barcoded-note">
                        <div className="text-sm font-semibold text-[var(--text-primary)]">Methylation</div>
                        <p className="text-xs text-[var(--text-secondary)]">Barcoded run: set per barcode under Runs → Demultiplexed barcode units.</p>
                    </div>
                )}
                {canRunModkit && !barcodeKit && (
                    <div className={`${TASK_FLOW_CARD} space-y-3`} data-testid="ngs-methylation-card">
                        <div className="text-sm font-semibold text-[var(--text-primary)]">{doradoMolecule === 'rna' ? 'RNA modifications' : 'Methylation'}</div>
                        <label className="flex items-center gap-3 cursor-pointer">
                            <input
                                type="checkbox"
                                checked={runModkit}
                                onChange={(e) => onRunModkitChange(e.target.checked)}
                                className="w-4 h-4 rounded border-[var(--border-primary)] text-[var(--text-action)] focus:ring-[var(--accent-secondary)]"
                            />
                            <div>
                                <span className="text-sm text-[var(--text-primary)]">{doradoMolecule === 'rna' ? 'Generate modification tables' : 'Generate methylation tables'}</span>
                                <p className="text-xs text-[var(--text-secondary)]">
                                    {inputSource === 'fastq' ? 'FASTQ cannot supply modification probabilities; use tagged BAM or POD5, or disable this stage.' : inputSource === 'bam' ? 'Summarize the existing modification calls.' : 'Align and summarize the newly called modifications.'}
                                </p>
                            </div>
                        </label>

                        {runModkit && (
                            <div className="space-y-2">
                                <label className="text-xs text-[var(--text-secondary)] mb-1 block">
                                    modkit filter threshold ({modkitFilterThreshold != null ? modkitFilterThreshold.toFixed(2) : 'auto'})
                                </label>
                                <div className="flex flex-wrap gap-2">
                                    {[
                                        { key: 'auto', label: 'Auto (Recommended)', value: null },
                                        { key: 'balanced', label: 'Balanced 0.50', value: 0.5 },
                                        { key: 'strict', label: 'Strict 0.70', value: 0.7 },
                                        { key: 'very-strict', label: 'Very strict 0.85', value: 0.85 },
                                    ].map((opt) => (
                                        <button
                                            key={opt.key}
                                            type="button"
                                            onClick={() => onModkitFilterThresholdChange(opt.value)}
                                            className={`px-2 py-1 rounded border text-xs transition-colors ${modkitFilterThreshold === opt.value
                                                ? 'text-[var(--text-primary)]'
                                                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                                }`}
                                            style={{
                                                borderColor: 'var(--border-primary)',
                                                backgroundColor: modkitFilterThreshold === opt.value ? 'var(--bg-secondary)' : 'transparent',
                                            }}
                                        >
                                            {opt.label}
                                        </button>
                                    ))}
                                </div>
                                <div className="flex items-center gap-2">
                                    <label className="text-[10px] text-[var(--text-secondary)]">Custom:</label>
                                    <input
                                        type="number"
                                        min="0"
                                        max="1"
                                        step="0.01"
                                        value={modkitFilterThreshold ?? ''}
                                        onChange={(e) => {
                                            if (e.target.value === '') {
                                                onModkitFilterThresholdChange(null);
                                                return;
                                            }
                                            const value = Number.parseFloat(e.target.value);
                                            if (Number.isFinite(value)) {
                                                onModkitFilterThresholdChange(Math.max(0, Math.min(1, value)));
                                            }
                                        }}
                                        placeholder="auto"
                                        className="w-24 bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-2 py-1 text-[var(--text-primary)] text-xs"
                                    />
                                </div>
                                <div className="text-[10px] text-[var(--text-secondary)]">
                                    Auto threshold; strict lowers false positives.
                                </div>
                            </div>
                        )}
                    </div>
                )}

                {cloneValidationControlsActive && (
                    <div className={TASK_FLOW_CARD}>
                        <label className="block text-sm text-[var(--text-secondary)]">
                            Declared clone consensus profile
                            <select aria-label="Declared clone consensus profile" value={declaredCloneModel}
                                onChange={(event) => onWfCloneBasecallerModelChange(event.target.value)}
                                className="mt-1 w-full bg-[var(--bg-tertiary)] rounded p-2">
                                {!cloneModelSchema.enum.includes(declaredCloneModel) && <option value={declaredCloneModel}>{declaredCloneModel} (retained declaration)</option>}
                                {cloneModelSchema.enum.map((model) => <option key={model} value={model}>{model}</option>)}
                            </select>
                        </label>
                        <div className="mt-2 text-xs text-[var(--text-secondary)]">
                            {cloneModelSchema['x-bms-supported-runtime-range']}. {cloneModelSchema['x-bms-scientific-meaning']}
                            {' '}{wfCloneBasecallerModel !== undefined ? 'Explicit declaration retained; changing basecalling quality does not replace it.'
                                : inputSource === 'pod5' && cloneModelSchema.enum.includes(pinnedBasecallerModel)
                                    ? 'Recommended default matches the current POD5 basecaller; edit to declare another profile.'
                                    : 'Schema default is an independent polisher declaration, not an inferred read-origin model.'}
                            {inputSource === 'pod5' && doradoModel === 'fast' && ' FAST has no native Medaka mapping; this separate declaration does not establish FAST compatibility.'}
                        </div>
                    </div>
                )}

                {/* POD5 basecall quality filter */}
                {inputSource === 'pod5' && (
                    <div className={TASK_FLOW_CARD}>
                        <label className="block text-sm font-medium text-[var(--text-secondary)] mb-1">
                            Basecall Quality Filter — <span className="text-[var(--text-action)] font-semibold">Q{minQscore}</span>
                            <span className="ml-2 text-xs font-normal text-[var(--text-secondary)]">{getQscoreLabel(minQscore)}</span>
                        </label>
                        <input
                            type="range"
                            min={0}
                            max={30}
                            step={1}
                            value={minQscore}
                            onChange={(e) => onMinQscoreChange(parseInt(e.target.value))}
                            className="w-full mt-2 accent-[var(--accent-secondary)]"
                        />
                        <div className="flex justify-between text-[10px] text-[var(--text-secondary)] mt-1">
                            <span>Q0 (no filter)</span>
                            <span>Q10</span>
                            <span>Q15</span>
                            <span>Q20</span>
                            <span>Q30 (ultra-strict)</span>
                        </div>
                    </div>
                )}

                {/* BAM alignment quality filter */}
                {inputSource === 'bam' && (
                    <div className={TASK_FLOW_CARD}>
                        <label className="block text-sm font-medium text-[var(--text-secondary)] mb-1">
                            Alignment Quality Filter — <span className="text-[var(--text-action)] font-semibold">MAPQ {'>='} {bamMinMapq}</span>
                        </label>
                        <input
                            type="range"
                            min={0}
                            max={60}
                            step={1}
                            value={bamMinMapq}
                            onChange={(e) => onBamMinMapqChange(Math.max(0, Math.min(60, parseInt(e.target.value, 10))))}
                            className="w-full mt-2 accent-[var(--accent-secondary)]"
                        />
                        <div className="flex justify-between text-[10px] text-[var(--text-secondary)] mt-1">
                            <span>0 (off)</span>
                            <span>10</span>
                            <span>20</span>
                            <span>30</span>
                            <span>60</span>
                        </div>
                    </div>
                )}
            </div>
        </section>
    );
}
