import {
    type OntExternalMoveBamCandidate,
    type OntMoveTableSource,
    type OntSignalCalibrationJob,
    type OntSignalMappingJob,
    type OntSignalMappingMode,
    type OntSignalMappingProfile,
    type OntSignalViewerSession,
    type OntSignalViewJob,
    type OntSignalWorkbenchCapabilities,
} from '../../../lib/api';
import { type AlignmentSession } from '../../../lib/ngsAlignmentSession';
import { TERMINAL_STATES, stateBadge } from './types';

interface TechnicalDetailsSectionProps {
    datasetId: string;
    runId: string;
    observedGeneration: number;
    alignmentSession: AlignmentSession | null;
    referenceRevisionId: string | null;
    viewerSession: OntSignalViewerSession | null;
    capabilities: OntSignalWorkbenchCapabilities | null;
    activeRawRepresentationId: string | null;
    externalMoveBamCandidates: OntExternalMoveBamCandidate[];
    externalMoveBamCandidateId: string;
    onExternalMoveBamCandidateIdChange: (value: string) => void;
    externalMoveBamMoleculeType: 'dna' | 'rna';
    onExternalMoveBamMoleculeTypeChange: (value: 'dna' | 'rna') => void;
    externalMoveBamAvailability: string | null;
    moveSources: OntMoveTableSource[];
    displayedActiveExternalMoveSource: OntMoveTableSource | null;
    externalMoveSourceHistory: OntMoveTableSource[];
    retryableJobMoveSources: OntMoveTableSource[];
    compatibleSource: OntMoveTableSource | null;
    compatibleProfile: OntSignalMappingProfile | null;
    calibration: OntSignalCalibrationJob | null;
    readMapping: OntSignalMappingJob | null;
    referenceMapping: OntSignalMappingJob | null;
    mappingForMode: OntSignalMappingJob | null;
    viewJob: OntSignalViewJob | null;
    preparationMode: OntSignalMappingMode;
    onPreparationModeChange: (value: OntSignalMappingMode) => void;
    profileBaseShiftValue: number;
    onProfileBaseShiftValueChange: (value: number) => void;
    busy: boolean;
    onRegisterExternalMoveBam: () => void;
    onCreateFreshMoveSourceAttempt: (predecessorMoveSourceId: string) => void;
    onPrepareMapping: (mode: OntSignalMappingMode) => void;
    onCancelMapping: (mapping: OntSignalMappingJob, target: 'read' | 'reference') => void;
    onCancelCalibration: (job: OntSignalCalibrationJob) => void;
}

export function TechnicalDetailsSection({
    datasetId,
    runId,
    observedGeneration,
    alignmentSession,
    referenceRevisionId,
    viewerSession,
    capabilities,
    activeRawRepresentationId,
    externalMoveBamCandidates,
    externalMoveBamCandidateId,
    onExternalMoveBamCandidateIdChange,
    externalMoveBamMoleculeType,
    onExternalMoveBamMoleculeTypeChange,
    externalMoveBamAvailability,
    moveSources,
    displayedActiveExternalMoveSource,
    externalMoveSourceHistory,
    retryableJobMoveSources,
    compatibleSource,
    compatibleProfile,
    calibration,
    readMapping,
    referenceMapping,
    mappingForMode,
    viewJob,
    preparationMode,
    onPreparationModeChange,
    profileBaseShiftValue,
    onProfileBaseShiftValueChange,
    busy,
    onRegisterExternalMoveBam,
    onCreateFreshMoveSourceAttempt,
    onPrepareMapping,
    onCancelMapping,
    onCancelCalibration,
}: TechnicalDetailsSectionProps) {
    return (
        <details data-signal-diagnostics className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)]/40 p-2 text-xs">
            <summary className="cursor-pointer font-semibold text-[var(--text-secondary)]">Technical details</summary>
            <div className="mt-2 space-y-2">
                <div className="grid grid-cols-2 md:grid-cols-5 gap-1">
                    {(['igv', 'raw_waveform', 'signal_to_read', 'signal_to_reference', 'signal_pileup'] as const).map((name) => {
                        const capability = capabilities?.modes[name];
                        return (
                            <div key={name} title={capability?.reason_code || 'loading'} className="rounded border border-[var(--border-primary)] px-1.5 py-1">
                                <div className="truncate text-[var(--text-secondary)]">{name.replaceAll('_', ' ')}</div>
                                <span className={`inline-block rounded px-1 ${stateBadge(capability?.state || 'loading')}`}>{capability?.state || 'loading'}</span>
                            </div>
                        );
                    })}
                </div>

                <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)]/40 p-2 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                        <h3 className="text-xs font-semibold">External move BAM</h3>
                        <span className="text-xs text-[var(--text-secondary)]">Server candidates</span>
                    </div>
                    <div className="grid grid-cols-1 md:grid-cols-[1fr_80px_auto] gap-1 text-xs">
                        <select
                            aria-label="External move BAM candidate"
                            value={externalMoveBamCandidateId}
                            onChange={(event) => onExternalMoveBamCandidateIdChange(event.target.value)}
                            disabled={busy || externalMoveBamCandidates.length === 0}
                            className="min-w-0 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 disabled:opacity-40"
                        >
                            {externalMoveBamCandidates.length === 0 && <option value="">No candidates</option>}
                            {externalMoveBamCandidates.map((candidate) => (
                                <option key={candidate.candidate_id} value={candidate.candidate_id}>
                                    {candidate.display_name} ({(candidate.size_bytes / 1e6).toFixed(1)} MB)
                                </option>
                            ))}
                        </select>
                        <select
                            aria-label="External move BAM molecule type"
                            value={externalMoveBamMoleculeType}
                            onChange={(event) => onExternalMoveBamMoleculeTypeChange(event.target.value as 'dna' | 'rna')}
                            disabled={busy}
                            className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 disabled:opacity-40"
                        >
                            <option value="dna">DNA</option>
                            <option value="rna">RNA</option>
                        </select>
                        <button
                            type="button"
                            onClick={onRegisterExternalMoveBam}
                            disabled={busy || !activeRawRepresentationId || !externalMoveBamCandidateId}
                            className="rounded border border-[var(--border-primary)] px-2 py-1 disabled:opacity-40"
                        >
                            Register external move BAM
                        </button>
                    </div>
                    <div className="text-xs text-[var(--text-secondary)]">
                        {externalMoveBamAvailability || 'Selection binds immutable bytes to this exact run, generation, and raw representation before independent move-tag validation.'}
                    </div>
                    {displayedActiveExternalMoveSource && (
                        <div data-active-external-move-source className="flex flex-wrap items-center gap-1 break-all text-xs text-[var(--text-secondary)]">
                            <span>Active external source <code>{displayedActiveExternalMoveSource.move_source_id}</code> · <span className={`rounded px-1 ${stateBadge(displayedActiveExternalMoveSource.state)}`}>{displayedActiveExternalMoveSource.state}</span> · {displayedActiveExternalMoveSource.reason_code}</span>
                        </div>
                    )}
                    {externalMoveSourceHistory.length > 0 && (
                        <details className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs text-[var(--text-secondary)]">
                            <summary className="cursor-pointer">Attempt history ({externalMoveSourceHistory.length})</summary>
                            <div className="mt-1 space-y-1">
                                {externalMoveSourceHistory.map((item) => (
                                    <div key={item.move_source_id} className="flex flex-wrap items-center gap-1 break-all">
                                        <span>External source <code>{item.move_source_id}</code> · <span className={`rounded px-1 ${stateBadge(item.state)}`}>{item.state}</span> · {item.reason_code}</span>
                                        {item.state === 'failed'
                                            && item.attempt_number < 3
                                            && !moveSources.some((candidate) => candidate.predecessor_move_source_id === item.move_source_id)
                                            && (
                                                <button
                                                    type="button"
                                                    onClick={() => onCreateFreshMoveSourceAttempt(item.move_source_id)}
                                                    disabled={busy}
                                                    className="rounded border border-[var(--border-primary)] px-2 py-1 disabled:opacity-40"
                                                >
                                                    Create fresh attempt
                                                </button>
                                            )}
                                    </div>
                                ))}
                            </div>
                        </details>
                    )}
                    {retryableJobMoveSources.map((item) => (
                        <div key={item.move_source_id} data-retryable-job-move-source className="flex flex-wrap items-center gap-1 break-all text-xs text-[var(--text-secondary)]">
                            <span>Basecall move table <code>{item.move_source_id}</code> · <span className={`rounded px-1 ${stateBadge(item.state)}`}>{item.state}</span> · {item.reason_code}</span>
                            <button
                                type="button"
                                onClick={() => onCreateFreshMoveSourceAttempt(item.move_source_id)}
                                disabled={busy}
                                className="rounded border border-[var(--border-primary)] px-2 py-1 disabled:opacity-40"
                            >
                                Re-validate
                            </button>
                        </div>
                    ))}
                </section>

                <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)]/40 p-2 space-y-2">
                    <div className="flex items-center justify-between gap-2">
                        <h3 className="text-xs font-semibold">Signal mappings</h3>
                        <span className="text-xs text-[var(--text-secondary)]">Reusable across bounded views</span>
                    </div>
                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-xs">
                        <div className="rounded border border-[var(--border-primary)] p-2">
                            <div className="flex items-center justify-between"><span>Signal to read</span><span className={`rounded px-1 ${stateBadge(readMapping?.state || capabilities?.modes.signal_to_read.state || 'loading')}`}>{readMapping?.state || capabilities?.modes.signal_to_read.state || 'loading'}</span></div>
                            <div className="mt-1 break-all text-[var(--text-secondary)]">{readMapping?.reason_code || capabilities?.modes.signal_to_read.reason_code}</div>
                            {readMapping && !TERMINAL_STATES.has(readMapping.state) && <button type="button" onClick={() => onCancelMapping(readMapping, 'read')} className="mt-2 rounded border border-[var(--border-primary)] px-2 py-1">Cancel</button>}
                        </div>
                        <div className="rounded border border-[var(--border-primary)] p-2">
                            <div className="flex items-center justify-between"><span>Signal to reference</span><span className={`rounded px-1 ${stateBadge(referenceMapping?.state || capabilities?.modes.signal_to_reference.state || 'loading')}`}>{referenceMapping?.state || capabilities?.modes.signal_to_reference.state || 'loading'}</span></div>
                            <div className="mt-1 break-all text-[var(--text-secondary)]">{referenceMapping?.reason_code || capabilities?.modes.signal_to_reference.reason_code}</div>
                            {referenceMapping && !TERMINAL_STATES.has(referenceMapping.state) && <button type="button" onClick={() => onCancelMapping(referenceMapping, 'reference')} className="mt-2 rounded border border-[var(--border-primary)] px-2 py-1">Cancel</button>}
                        </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2 text-xs">
                        <select value={preparationMode} onChange={(event) => onPreparationModeChange(event.target.value as OntSignalMappingMode)} className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1">
                            <option value="signal_to_read">signal to read</option>
                            <option value="signal_to_reference">signal to reference</option>
                        </select>
                        <label className="flex items-center gap-1">profile base shift<input aria-label="Mapping profile base shift" type="number" min={-64} max={64} disabled={compatibleProfile !== null} value={compatibleProfile?.base_shift_value ?? profileBaseShiftValue} onChange={(event) => onProfileBaseShiftValueChange(Number(event.target.value))} className="w-16 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] disabled:opacity-40" /></label>
                        <button type="button" onClick={() => onPrepareMapping(preparationMode)} disabled={busy || (!!calibration && !TERMINAL_STATES.has(calibration.state)) || (preparationMode === 'signal_to_reference' && (!referenceRevisionId || !alignmentSession?.ready || readMapping?.state !== 'ready'))} className="rounded border border-[var(--border-primary)] px-2 py-1 disabled:opacity-40">Prepare aligned signal</button>
                        {calibration && !TERMINAL_STATES.has(calibration.state) && <button type="button" onClick={() => onCancelCalibration(calibration)} className="rounded border border-[var(--border-primary)] px-2 py-1">Cancel calibration</button>}
                    </div>
                    <div className="rounded border border-[var(--border-primary)] p-2 text-xs space-y-1">
                        <div>Calibration <span className={`rounded px-1 ${stateBadge(calibration?.state || (compatibleProfile ? 'ready' : 'unavailable'))}`}>{calibration?.state || (compatibleProfile ? 'approved profile ready' : 'not requested')}</span></div>
                        <div className="break-all text-[var(--text-secondary)]">{calibration?.reason_code || (compatibleProfile ? 'exact approved profile available' : 'fresh click will request deterministic calibration')}</div>
                        {calibration?.failure_message && <div className="text-[var(--error)]">{calibration.failure_code}: {calibration.failure_message}</div>}
                        {calibration?.artifact && (
                            <div data-testid="ont-signal-calibration-read-count">
                                Calibrated on {calibration.artifact.sample_selection.selected_count.toLocaleString()} read{calibration.artifact.sample_selection.selected_count === 1 ? '' : 's'}
                                {calibration.artifact.sample_selection.selected_count < calibration.artifact.sample_selection.requested_count
                                    ? ` (${calibration.artifact.sample_selection.requested_count.toLocaleString()} requested; the run has ${calibration.artifact.sample_selection.intersection_count.toLocaleString()} with signal and moves)`
                                    : ''}.
                            </div>
                        )}
                        {calibration?.artifact && <pre className="max-h-52 overflow-auto whitespace-pre-wrap break-all rounded bg-[var(--bg-secondary)] p-1 text-[11px]">{JSON.stringify({
                            artifact_id: calibration.artifact.calibration_artifact_id,
                            artifact_sha256: calibration.artifact.artifact_sha256,
                            selection: calibration.artifact.sample_selection,
                            recommendation: { kmer_length: calibration.artifact.recommended_kmer_length, signal_move_offset: calibration.artifact.recommended_signal_move_offset },
                            score_evidence: calibration.artifact.score_evidence,
                            parent_sha256s: calibration.artifact.parent_sha256s,
                            runtime_identity: calibration.artifact.runtime_identity,
                        }, null, 2)}</pre>}
                    </div>
                    <div className="text-xs text-[var(--text-secondary)] break-all">BLOW5 {activeRawRepresentationId || 'unresolved'} · move source {compatibleSource?.move_source_id || 'unresolved'} · profile {compatibleProfile?.mapping_profile_id || 'unresolved'} ({compatibleProfile?.name || 'no exact approved profile'}) · profile base shift {compatibleProfile?.base_shift_value ?? profileBaseShiftValue} · reference {referenceRevisionId || 'not bound'} · alignment {alignmentSession?.session_id || 'not bound'}</div>
                </section>

                <details className="rounded border border-[var(--border-primary)] px-2 py-1">
                    <summary className="cursor-pointer">Raw records</summary>
                    <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap break-all rounded bg-[var(--bg-primary)] p-2 text-[11px] text-[var(--text-secondary)]">{JSON.stringify({
                        viewer_session_id: viewerSession?.viewer_session_id || null,
                        dataset_id: datasetId,
                        run_id: runId,
                        observed_generation: observedGeneration,
                        alignment_session_id: alignmentSession?.session_id || null,
                        reference_revision_id: referenceRevisionId,
                        raw_representation_id: activeRawRepresentationId,
                        move_source: compatibleSource,
                        mapping_profile: compatibleProfile,
                        mapping: mappingForMode,
                        render: viewJob,
                    }, null, 2)}</pre>
                </details>
            </div>
        </details>
    );
}
