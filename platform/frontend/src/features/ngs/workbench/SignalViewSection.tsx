import { type Dispatch, type SetStateAction } from 'react';

import {
    type OntSignalMappingArtifact,
    type OntSignalMappingJob,
    type OntSignalMappingMode,
    type OntSignalMappingProfile,
    type OntSignalRenderParams,
    type OntSignalViewerSession,
    type OntSignalViewJob,
    type OntSignalWorkbenchCapabilities,
} from '../../../lib/api';
import { GovernedRawSignalWaveform } from '../../../components/ngs/RawReadInspector';
import { OntSignalIdealComparison } from '../../../components/ngs/OntSignalIdealComparison';
import {
    TERMINAL_STATES,
    VIEW_WORDS,
    integer,
    stateBadge,
    type SquiggleStep,
    type WorkbenchViewMode,
} from './types';

interface SignalViewSectionProps {
    datasetId: string;
    runId: string;
    observedGeneration: number;
    referenceRevisionId: string | null;
    viewerSession: OntSignalViewerSession | null;
    onViewerSessionChange: (session: OntSignalViewerSession) => void;
    identityKey: string;
    activeRawRepresentationId: string | null;
    capabilities: OntSignalWorkbenchCapabilities | null;
    compatibleProfile: OntSignalMappingProfile | null;
    profileBaseShiftValue: number;
    referenceMapping: OntSignalMappingJob | null;
    persistedReferenceMappingJobId: string | null;
    mappingArtifact: OntSignalMappingArtifact | null;
    squiggleStep: SquiggleStep | null;
    mode: WorkbenchViewMode;
    onModeChange: (mode: WorkbenchViewMode) => void;
    renderParams: OntSignalRenderParams;
    setRenderParams: Dispatch<SetStateAction<OntSignalRenderParams>>;
    advancedOpen: boolean;
    onToggleAdvanced: () => void;
    readId: string;
    contig: string;
    start: string;
    end: string;
    busy: boolean;
    viewJob: OntSignalViewJob | null;
    artifactUrl: string | null;
    onStartSquiggleStep: (action: OntSignalMappingMode) => void;
    onRender: () => void;
    onCancelView: (job: OntSignalViewJob) => void;
}

export function SignalViewSection({
    datasetId,
    runId,
    observedGeneration,
    referenceRevisionId,
    viewerSession,
    onViewerSessionChange,
    identityKey,
    activeRawRepresentationId,
    capabilities,
    compatibleProfile,
    profileBaseShiftValue,
    referenceMapping,
    persistedReferenceMappingJobId,
    mappingArtifact,
    squiggleStep,
    mode,
    onModeChange,
    renderParams,
    setRenderParams,
    advancedOpen,
    onToggleAdvanced,
    readId,
    contig,
    start,
    end,
    busy,
    viewJob,
    artifactUrl,
    onStartSquiggleStep,
    onRender,
    onCancelView,
}: SignalViewSectionProps) {
    return (
        <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)]/40 p-2 space-y-2">
            {squiggleStep ? (
                <div data-testid="ont-squiggle-prepare" className="flex flex-wrap items-center justify-between gap-2 rounded border border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] px-2 py-1.5 text-xs">
                    <span className="text-[var(--text-secondary)]">{squiggleStep.text}</span>
                    {squiggleStep.action ? (
                        <button type="button" disabled={busy} onClick={() => onStartSquiggleStep(squiggleStep.action!)}
                            className="rounded bg-[var(--accent-primary)] px-3 py-1 text-xs text-[var(--text-on-accent)] disabled:opacity-40">{squiggleStep.button}</button>
                    ) : null}
                </div>
            ) : null}
            <div className="flex flex-wrap items-center gap-1">
                {([
                    { value: 'raw_waveform', label: 'Raw waveform', disabled: capabilities?.modes.raw_waveform.state !== 'ready' },
                    { value: 'read', label: 'Single read', disabled: false },
                    { value: 'reference', label: 'Reference', disabled: capabilities?.modes.signal_to_reference.state !== 'ready' },
                    { value: 'pileup', label: 'Pileup', disabled: capabilities?.modes.signal_pileup.state !== 'ready' },
                    { value: 'ideal_comparison', label: 'Ideal comparison', disabled: !viewerSession || !readId.trim() || !referenceRevisionId },
                ] as const).map((candidate) => (
                    <button key={candidate.value} type="button" onClick={() => {
                        onModeChange(candidate.value);
                        if (candidate.value === 'pileup') {
                            setRenderParams((current) => ({ ...current, loose_bound: false }));
                        }
                    }} disabled={candidate.disabled} className={`rounded border px-2 py-1 text-xs disabled:opacity-40 ${mode === candidate.value ? 'border-[var(--accent-secondary)] text-[var(--text-action)]' : 'border-[var(--border-primary)]'}`}>{candidate.label}</button>
                ))}
                {mode !== 'raw_waveform' && mode !== 'ideal_comparison' && <button type="button" onClick={onToggleAdvanced} className="ml-auto rounded border border-[var(--border-primary)] px-2 py-1 text-xs">{advancedOpen ? 'Hide' : 'Render settings'}</button>}
            </div>
            {mode === 'raw_waveform' && activeRawRepresentationId ? (
                <GovernedRawSignalWaveform
                    key={identityKey}
                    runId={runId}
                    observedGeneration={observedGeneration}
                    representationId={activeRawRepresentationId}
                    readId={readId}
                />
            ) : null}
            {mode === 'ideal_comparison' && viewerSession ? (
                <OntSignalIdealComparison
                    datasetId={datasetId}
                    viewerSession={viewerSession}
                    selectedReadId={readId.trim()}
                    contig={contig.trim()}
                    start={integer(start)}
                    end={integer(end)}
                    mappingJobId={referenceMapping?.mapping_job_id || persistedReferenceMappingJobId}
                    mappingArtifactId={referenceMapping?.artifacts.find((item) => item.kind === 'realign_paf')?.mapping_artifact_id || null}
                    renderParams={renderParams}
                    onViewerSessionChange={onViewerSessionChange}
                />
            ) : null}
            {mode !== 'raw_waveform' && mode !== 'ideal_comparison' && advancedOpen && (
                <div className="grid grid-cols-2 gap-x-4 gap-y-2 text-[11px]">
                    <label className="flex items-center gap-1">Strand<select value={renderParams.strand} onChange={(event) => setRenderParams((current) => ({ ...current, strand: event.target.value as OntSignalRenderParams['strand'] }))} className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1 py-1"><option value="forward">forward</option><option value="reverse">reverse</option></select></label>
                    <label className="flex items-center gap-1">Units<select value={renderParams.signal_units} onChange={(event) => setRenderParams((current) => ({ ...current, signal_units: event.target.value as OntSignalRenderParams['signal_units'] }))} className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1 py-1"><option value="pA">pA</option><option value="raw_adc">raw ADC</option></select></label>
                    <label className="flex items-center gap-1">Scale<select value={renderParams.scale} onChange={(event) => setRenderParams((current) => ({ ...current, scale: event.target.value as OntSignalRenderParams['scale'] }))} className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1 py-1"><option value="none">no scaling</option><option value="medmad">medmad</option><option value="znorm">znorm</option><option value="scaledpA">scaledpA</option></select></label>
                    <label className="flex items-center gap-1">base shift source<select aria-label="Base shift source" value={renderParams.base_shift_source} onChange={(event) => setRenderParams((current) => ({ ...current, base_shift_source: event.target.value as OntSignalRenderParams['base_shift_source'] }))} className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1 py-1"><option value="profile">profile</option><option value="explicit">explicit</option></select></label>
                    <label className="flex items-center gap-1">base shift<input aria-label="Base shift value" type="number" min={-64} max={64} disabled={renderParams.base_shift_source !== 'explicit'} value={renderParams.base_shift_source === 'profile' ? compatibleProfile?.base_shift_value ?? profileBaseShiftValue : renderParams.base_shift_value} onChange={(event) => setRenderParams((current) => ({ ...current, base_shift_value: Number(event.target.value) }))} className="w-16 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] disabled:opacity-40" /></label>
                    <label className="flex items-center gap-1"><input type="checkbox" checked={renderParams.fixed_width} onChange={(event) => setRenderParams((current) => ({ ...current, fixed_width: event.target.checked }))} /> fixed width</label>
                    <label className="flex items-center gap-1">base width<input type="number" min={1} max={100} disabled={!renderParams.fixed_width} value={renderParams.base_width} onChange={(event) => setRenderParams((current) => ({ ...current, base_width: Number(event.target.value) }))} className="w-16 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] disabled:opacity-40" /></label>
                    <label className="flex items-center gap-1">point size<input aria-label="Point size" type="number" min={0.5} max={10} step={0.5} value={renderParams.point_size} onChange={(event) => {
                        const value = Number(event.target.value);
                        if (value === 0.5 || (Number.isInteger(value) && value >= 1 && value <= 10)) {
                            setRenderParams((current) => ({ ...current, point_size: value }));
                        }
                    }} className="w-16 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)]" /></label>
                    <label className="flex items-center gap-1">base limit<input type="number" min={1} max={100000} value={renderParams.base_limit} onChange={(event) => setRenderParams((current) => ({ ...current, base_limit: Number(event.target.value) }))} className="w-20 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)]" /></label>
                    <label className="flex items-center gap-1">samples<input type="number" min={1} max={2000000} value={renderParams.signal_sample_limit} onChange={(event) => setRenderParams((current) => ({ ...current, signal_sample_limit: Number(event.target.value) }))} className="w-24 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)]" /></label>
                    {mode === 'pileup' && <label className="flex items-center gap-1">pileup reads<input type="number" min={1} max={100} value={renderParams.pileup_read_limit} onChange={(event) => setRenderParams((current) => ({ ...current, pileup_read_limit: Number(event.target.value) }))} className="w-14 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)]" /></label>}
                    <label className="flex items-center gap-1"><input type="checkbox" checked={renderParams.show_samples} onChange={(event) => setRenderParams((current) => ({ ...current, show_samples: event.target.checked }))} /> samples</label>
                    <label className="flex items-center gap-1"><input type="checkbox" checked={renderParams.show_base_colours} onChange={(event) => setRenderParams((current) => ({ ...current, show_base_colours: event.target.checked }))} /> base colours</label>
                    {mode !== 'pileup' && <label className="flex items-center gap-1"><input aria-label="Loose bound" type="checkbox" checked={renderParams.loose_bound} onChange={(event) => setRenderParams((current) => ({ ...current, loose_bound: event.target.checked }))} /> loose bound</label>}
                    <label className="flex items-center gap-1"><input type="checkbox" checked={renderParams.remove_signal_outliers} onChange={(event) => setRenderParams((current) => ({ ...current, remove_signal_outliers: event.target.checked }))} /> remove outliers</label>
                    {(mode === 'reference' || mode === 'pileup') && <label className="col-span-2 flex items-center gap-1">managed BED artifact<input aria-label="Managed BED artifact ID" type="text" value={renderParams.managed_bed_artifact_id || ''} onChange={(event) => setRenderParams((current) => ({ ...current, managed_bed_artifact_id: event.target.value.trim() || null }))} placeholder="Opaque managed artifact ID" className="min-w-56 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1 py-1 font-mono" /></label>}
                </div>
            )}
            {mode !== 'raw_waveform' && mode !== 'ideal_comparison' && <div className="flex items-center gap-2">
                <button type="button" onClick={onRender} disabled={busy || !mappingArtifact} className="rounded bg-[var(--accent-primary)] px-3 py-1.5 text-xs text-[var(--text-on-accent)] disabled:opacity-40">{busy ? 'Working…' : `Render ${mode}`}</button>
                {viewJob && <span data-view-state={viewJob.state} title={viewJob.reason_code} className={`rounded px-1.5 py-0.5 text-xs ${stateBadge(viewJob.state)}`}>{VIEW_WORDS[viewJob.state] ?? viewJob.state}</span>}
                {viewJob && !TERMINAL_STATES.has(viewJob.state) && <button type="button" onClick={() => onCancelView(viewJob)} className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs">Cancel render</button>}
            </div>}
            {mode !== 'raw_waveform' && mode !== 'ideal_comparison' && viewJob?.failure_message && <div className="text-xs text-[var(--error)]">{viewJob.failure_message}</div>}
            {mode !== 'raw_waveform' && mode !== 'ideal_comparison' && (artifactUrl ? (
                <iframe
                    title="Bounded Squigualiser artifact"
                    src={artifactUrl}
                    sandbox="allow-scripts"
                    referrerPolicy="no-referrer"
                    className="h-[360px] w-full rounded border border-[var(--border-primary)] bg-white"
                />
            ) : (
                <div className="flex h-40 items-center justify-center rounded border border-dashed border-[var(--border-primary)] text-xs text-[var(--text-secondary)]">{mappingArtifact ? `Pick a read, then press Render ${mode}.` : 'Prepare squiggle views above to draw this view.'}</div>
            ))}
        </section>
    );
}
