import type {
    Job,
    OntSignalViewerAlignmentColorBy,
    OntSignalViewerAlignmentDisplayMode,
    OntSignalViewerAlignmentGroupBy,
} from '../../../lib/api';
import { useState } from 'react';
import { alignmentReadIgvLocus, fetchAlignmentRead, type AlignmentSession } from '../../../lib/ngsAlignmentSession';
import { formatFastaRecord, stageAlignmentsFastaHandoff, stageMolBioAlignmentHandoff } from '../../../lib/ngsResultRouting';
import type { useNgsArtifacts } from '../../../lib/ngsArtifacts';
import type { useGlobalExperimentContext } from '../../../components/experiments/GlobalExperimentContext';
import { AlignmentPresentationStatus } from '../../../components/ngs/AlignmentPresentationStatus';
import { RawReadInspector } from '../../../components/ngs/RawReadInspector';
import { ReadAndSignalWorkbench } from '../../../components/ngs/ReadAndSignalWorkbench';
import {
    IGV_ALIGNMENT_COLOR_OPTIONS,
    IGV_ALIGNMENT_DISPLAY_OPTIONS,
    IGV_ALIGNMENT_GROUP_OPTIONS,
} from './types';
import type { IgvSessionState } from './useIgvSessionState';

interface IgvViewerModalProps {
    igv: IgvSessionState;
    selectedJob: Job | null;
    alignmentSessions: AlignmentSession[];
    artifactIgvConfigs: NonNullable<ReturnType<typeof useNgsArtifacts>['data']>['igv'] | undefined;
    signalWorkbenchRequested: boolean;
    signalDatasetId: string;
    signalReferenceRevisionId: string | null;
    rawSignalRunId: string;
    rawSignalObservedGeneration: number | null;
    barcodeSignalJobId: string | null;
    updateQueryParams: ReturnType<typeof useGlobalExperimentContext>['updateQueryParams'];
    onLoadReadsTrack: () => Promise<void>;
    onLoadLocusSlice: () => Promise<void>;
}

export function IgvViewerModal({
    igv,
    selectedJob,
    alignmentSessions,
    artifactIgvConfigs,
    signalWorkbenchRequested,
    signalDatasetId,
    signalReferenceRevisionId,
    rawSignalRunId,
    rawSignalObservedGeneration,
    barcodeSignalJobId,
    updateQueryParams,
    onLoadReadsTrack,
    onLoadLocusSlice,
}: IgvViewerModalProps) {
    const {
        igvIsFullscreen, igvLoading, igvError, igvRangeInput, setIgvRangeInput, igvRangeError, setIgvRangeError,
        igvInspectorOpen, setIgvInspectorOpen, igvAuxTrackFailures,
        igvAlignmentDisplayMode, setIgvAlignmentDisplayMode,
        igvAlignmentColorBy, setIgvAlignmentColorBy,
        igvAlignmentGroupBy, setIgvAlignmentGroupBy,
        setSelectedAlignmentSessionId, setNativeIgvName,
        igvContainerRef, setIgvContainerNode, igvFullscreenShellRef,
        igvCurrentLocus, igvReadsTrackLoaded, igvReadsTrackLoading, igvLocusSlice, igvLocusSliceLoading, previewBusy,
        clickedBarcodeRead, openBarcodeSignal, rawSignalRepresentationId,
        selectedAlignmentSession, nativeIgv, browserAlignmentTrack, igvAlignmentLoadDisposition,
        compatibleSignalViewerSession, requestedViewerSessionCompatibilityPending, requestedViewerSessionReopenFailed,
        closeIgvModal, toggleIgvFullscreen, acceptSignalViewerSession, openSignalWorkbench, openSignalWorkbenchForRead,
        navigateFromSignalWorkbench, navigateToLocalIgvRange, focusReadableIgvRange, missingIgvAuxTracks,
    } = igv;
    const [readHandoffBusy, setReadHandoffBusy] = useState<'msa' | 'molbio' | null>(null);
    const [readHandoffError, setReadHandoffError] = useState<string | null>(null);

    const handleClickedReadHandoff = async (target: 'msa' | 'molbio') => {
        if (!selectedJob || !selectedAlignmentSession?.ready || !clickedBarcodeRead) return;
        setReadHandoffBusy(target);
        setReadHandoffError(null);
        try {
            const read = await fetchAlignmentRead(
                selectedJob.id,
                selectedAlignmentSession.session_id,
                clickedBarcodeRead,
            );
            const seq = (read.sequence || '').trim();
            if (!seq || seq === '*') {
                setReadHandoffError('Selected alignment record does not carry base sequence.');
                return;
            }
            if (target === 'msa') {
                const href = stageAlignmentsFastaHandoff({
                    fasta: formatFastaRecord(read.read_id, seq),
                    molecule: 'dna',
                    sourceLabel: `IGV read ${read.read_id}`,
                    jobId: selectedJob.id,
                });
                window.location.assign(href);
                return;
            }
            const href = stageMolBioAlignmentHandoff({
                queryName: read.read_id,
                querySequence: seq,
                sourceJobId: selectedJob.id,
                sourceLabel: `IGV read ${read.read_id}`,
            });
            window.location.assign(href);
        } catch (err) {
            setReadHandoffError(err instanceof Error ? err.message : 'Could not load read sequence for handoff.');
        } finally {
            setReadHandoffBusy(null);
        }
    };

    return (
        <div className={`fixed inset-0 z-50 flex items-center justify-center bg-black/80 backdrop-blur-sm ${igvIsFullscreen ? 'p-0' : 'p-4'}`}>
            <div
                ref={igvFullscreenShellRef}
                data-ngs-igv-fullscreen-shell
                className={`bg-[var(--bg-secondary)] border border-[var(--border-primary)] shadow-2xl flex flex-col ${igvIsFullscreen ? 'w-screen h-screen max-w-none max-h-none rounded-none border-0' : 'w-[min(96vw,1180px)] h-[min(84vh,760px)] rounded-2xl'}`}
            >
                <div className="ngs-igv-toolbar flex flex-wrap items-center gap-2 px-3 py-2 border-b border-[var(--border-primary)]">
                    <div className="min-w-0 flex-1 flex items-center gap-2 text-[11px] text-[var(--text-secondary)]">
                        <span className="text-xs font-semibold text-[var(--text-primary)]">IGV</span>
                        {selectedJob && (
                            <span className="truncate max-w-[40vw]" title={selectedJob.name}>{selectedJob.name}</span>
                        )}
                    </div>
                    <div className="flex flex-wrap items-center gap-1">
                        <select
                            value={selectedAlignmentSession?.session_id || nativeIgv?.name || ''}
                            onChange={(event) => nativeIgv ? setNativeIgvName(event.target.value) : setSelectedAlignmentSessionId(event.target.value)}
                            disabled={igvLoading || igvReadsTrackLoading || (alignmentSessions.length === 0 && !nativeIgv)}
                            title="Choose alignment"
                            className="max-w-[250px] bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded px-1.5 py-0.5 text-[11px] text-[var(--text-primary)]"
                        >
                            {alignmentSessions.length === 0 && !nativeIgv && <option value="">No validated sessions</option>}
                            {nativeIgv && artifactIgvConfigs?.map((config) => (
                                <option key={config.name} value={config.name}>{config.name} · native published alignment</option>
                            ))}
                            {alignmentSessions.map((session) => (
                                <option key={session.session_id} value={session.session_id}>
                                    {session.mode === 'primary' ? 'Primary alignment' : 'Dimer candidates'} · {session.ready ? 'ready' : 'unavailable'}
                                </option>
                            ))}
                        </select>
                        <form
                            className="flex items-center gap-1"
                            onSubmit={(event) => {
                                event.preventDefault();
                                navigateToLocalIgvRange(igvRangeInput, 'Range control');
                            }}
                        >
                            <input
                                aria-label="Range"
                                value={igvRangeInput}
                                onChange={(event) => {
                                    setIgvRangeInput(event.target.value);
                                    setIgvRangeError(null);
                                }}
                                placeholder={selectedAlignmentSession?.reference?.contig
                                    ? `${selectedAlignmentSession.reference.contig}:start-end`
                                    : 'contig:start-end'}
                                className="w-[210px] rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1.5 py-0.5 font-mono text-[11px] text-[var(--text-primary)]"
                            />
                            <button
                                type="submit"
                                disabled={igvLoading || !selectedAlignmentSession?.ready}
                                className="rounded border border-[var(--border-primary)] px-2 py-0.5 text-[11px] text-[var(--text-primary)] disabled:opacity-50"
                            >
                                Go
                            </button>
                            <button
                                type="button"
                                onClick={focusReadableIgvRange}
                                disabled={igvLoading || !selectedAlignmentSession?.ready}
                                title="Show a 100-base window so reference bases are readable"
                                className="rounded border border-[var(--accent-primary)]/60 px-2 py-0.5 text-[11px] text-[var(--accent-primary)] disabled:opacity-50"
                            >
                                Read bases
                            </button>
                        </form>
                        <details data-igv-view-options className="relative">
                            <summary className="cursor-pointer list-none rounded border border-[var(--border-primary)] px-2 py-0.5 text-[11px] text-[var(--text-primary)]">View options</summary>
                            <div className="absolute right-0 top-full z-40 mt-1 flex w-[min(520px,90vw)] flex-wrap gap-1 rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-2 shadow-xl">
                                <select
                                    value={igvAlignmentDisplayMode}
                                    onChange={(event) => setIgvAlignmentDisplayMode(event.target.value as OntSignalViewerAlignmentDisplayMode)}
                                    disabled={igvLoading || igvReadsTrackLoading || igvLocusSliceLoading}
                                    className="bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded px-1.5 py-0.5 text-[11px] text-[var(--text-primary)]"
                                >
                                    {IGV_ALIGNMENT_DISPLAY_OPTIONS.map((option) => (
                                        <option key={option.value} value={option.value}>{option.label}</option>
                                    ))}
                                </select>
                                <select
                                    value={igvAlignmentColorBy}
                                    onChange={(event) => setIgvAlignmentColorBy(event.target.value as OntSignalViewerAlignmentColorBy)}
                                    disabled={igvLoading || igvReadsTrackLoading || igvLocusSliceLoading}
                                    className="bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded px-1.5 py-0.5 text-[11px] text-[var(--text-primary)]"
                                >
                                    {IGV_ALIGNMENT_COLOR_OPTIONS.map((option) => (
                                        <option key={option.value} value={option.value}>{option.label}</option>
                                    ))}
                                </select>
                                <select
                                    value={igvAlignmentGroupBy}
                                    onChange={(event) => setIgvAlignmentGroupBy(event.target.value as OntSignalViewerAlignmentGroupBy)}
                                    disabled={igvLoading || igvReadsTrackLoading || igvLocusSliceLoading}
                                    className="bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded px-1.5 py-0.5 text-[11px] text-[var(--text-primary)]"
                                >
                                    {IGV_ALIGNMENT_GROUP_OPTIONS.map((option) => (
                                        <option key={option.value} value={option.value}>{option.label}</option>
                                    ))}
                                </select>
                                <button
                                    type="button"
                                    onClick={() => void onLoadReadsTrack()}
                                    disabled={igvLoading || igvReadsTrackLoading || igvLocusSliceLoading || !browserAlignmentTrack}
                                    className="px-2 py-0.5 text-[11px] rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors disabled:opacity-50 disabled:cursor-not-allowed"
                                >
                                    {igvReadsTrackLoading ? 'Loading tracks...' : igvReadsTrackLoaded ? 'Reload tracks' : 'Load tracks'}
                                </button>
                                {(selectedAlignmentSession?.artifacts.alignment?.url || browserAlignmentTrack?.fullSourceDownload.url) && (
                                    <a
                                        href={selectedAlignmentSession?.artifacts.alignment?.url || browserAlignmentTrack?.fullSourceDownload.url}
                                        download
                                        className="px-2 py-0.5 text-[11px] rounded border border-[var(--border-primary)] text-[var(--text-primary)]"
                                    >
                                        Download BAM
                                    </a>
                                )}
                                {igvReadsTrackLoaded && (missingIgvAuxTracks.length > 0 || igvAuxTrackFailures.length > 0) && (
                                    <div data-igv-optional-track-status className="basis-full text-[10px] text-[var(--warning)]">
                                        Optional tracks unavailable
                                    </div>
                                )}
                            </div>
                        </details>
                    </div>
                    <button
                        type="button"
                        onClick={() => void onLoadLocusSlice()}
                        disabled={igvLoading || igvLocusSliceLoading || igvReadsTrackLoading || !igvCurrentLocus || !selectedAlignmentSession?.ready}
                        className="px-2 py-0.5 text-[11px] rounded border border-[var(--accent-primary)]/60 text-[var(--accent-primary)] disabled:opacity-50"
                    >
                        {igvLocusSliceLoading ? 'Loading reads...' : 'Load locus reads'}
                    </button>
                    <button
                        type="button"
                        onClick={() => {
                            if (barcodeSignalJobId) openBarcodeSignal(clickedBarcodeRead);
                            else if (signalWorkbenchRequested) updateQueryParams({ view: null }, { replace: true });
                            else openSignalWorkbench();
                        }}
                        disabled={!barcodeSignalJobId && (!signalDatasetId || !rawSignalRunId || !rawSignalObservedGeneration)}
                        className="px-2 py-0.5 text-[11px] rounded border border-[var(--accent-secondary)]/50 text-[var(--text-action)] hover:bg-[var(--bg-tertiary)] disabled:opacity-40"
                    >
                        {barcodeSignalJobId ? `Open squiggles${clickedBarcodeRead ? ` for ${clickedBarcodeRead}` : ''}` : signalWorkbenchRequested ? 'Hide signal' : 'Signal'}
                    </button>
                    <button
                        type="button"
                        onClick={() => void toggleIgvFullscreen()}
                        className="px-2 py-0.5 text-[11px] rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                    >
                        {igvIsFullscreen ? 'Exit fullscreen' : 'Fullscreen'}
                    </button>
                    <button
                        type="button"
                        onClick={() => setIgvInspectorOpen((current) => !current)}
                        disabled={!selectedJob || !selectedAlignmentSession?.ready}
                        className="px-2 py-0.5 text-[11px] rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                    >
                        {igvInspectorOpen ? 'Hide reads' : 'Reads'}
                    </button>
                    <button
                        aria-label="Close IGV"
                        onClick={() => void closeIgvModal()}
                        className="text-[var(--text-secondary)] hover:text-[var(--text-primary)] text-lg leading-none px-1.5 py-0.5 transition-colors"
                    >
                        ×
                    </button>
                </div>

                {previewBusy && <div role="status" className="px-3 py-1 text-xs">Preparing read preview…</div>}
                {browserAlignmentTrack && (
                    <AlignmentPresentationStatus status={{
                        kind: browserAlignmentTrack.kind,
                        sourceSizeBytes: browserAlignmentTrack.fullSourceDownload.sizeBytes,
                        selectedReadCount: browserAlignmentTrack.selectedReadCount,
                        availableReadCount: browserAlignmentTrack.availableReadCount,
                        byteSize: browserAlignmentTrack.byteSize,
                        policyVersion: browserAlignmentTrack.policyVersion,
                        capped: browserAlignmentTrack.capped,
                    }} />
                )}
                {igvRangeError && (
                    <div role="alert" className="border-b border-[color-mix(in_srgb,var(--warning)_30%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] px-3 py-1 text-[11px] text-[var(--warning)]">
                        {igvRangeError}
                    </div>
                )}
                {nativeIgv && !igvAlignmentLoadDisposition.autoLoad && !igvReadsTrackLoaded && (
                    <div role="status" className="flex items-center justify-between gap-2 border-b border-[color-mix(in_srgb,var(--warning)_30%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] px-3 py-1 text-[11px] text-[var(--warning)]">
                        <span>{igvAlignmentLoadDisposition.reason}</span>
                        {browserAlignmentTrack && (
                            <button
                                type="button"
                                onClick={() => void onLoadReadsTrack()}
                                disabled={igvLoading || igvReadsTrackLoading}
                                className="rounded border border-[var(--warning)]/50 px-2 py-0.5 text-[11px] font-medium hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                            >
                                {igvReadsTrackLoading ? 'Loading BAM...' : 'Load full BAM anyway'}
                            </button>
                        )}
                    </div>
                )}
                {clickedBarcodeRead && (
                    <div role="status" className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-1 text-[11px] text-[var(--text-secondary)]">
                        <span>Selected read: <span className="font-mono text-[var(--text-primary)]">{clickedBarcodeRead}</span></span>
                        {selectedAlignmentSession?.ready && selectedJob && (
                            <span className="flex flex-wrap items-center gap-1.5">
                                <button
                                    type="button"
                                    disabled={readHandoffBusy !== null}
                                    onClick={() => void handleClickedReadHandoff('msa')}
                                    className="rounded border border-[var(--border-primary)] px-2 py-0.5 text-[10px] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                                >
                                    {readHandoffBusy === 'msa' ? 'Sending…' : 'Send read to Alignments'}
                                </button>
                                <button
                                    type="button"
                                    disabled={readHandoffBusy !== null}
                                    onClick={() => void handleClickedReadHandoff('molbio')}
                                    className="rounded border border-[var(--border-primary)] px-2 py-0.5 text-[10px] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                                >
                                    {readHandoffBusy === 'molbio' ? 'Opening…' : 'Compare read in MolBio'}
                                </button>
                            </span>
                        )}
                    </div>
                )}
                {readHandoffError && (
                    <div role="alert" className="border-b border-[var(--error)]/40 bg-[var(--bg-primary)] px-3 py-1 text-[11px] text-[var(--error)]">
                        {readHandoffError}
                    </div>
                )}

                <div className="flex-1 overflow-hidden min-h-0">
                    <div className="relative w-full h-full">
                        <div
                            ref={(node) => { igvContainerRef.current = node; setIgvContainerNode(node); }}
                            className={`ngs-readable-igv absolute inset-y-0 left-0 bg-[var(--bg-primary)] ${signalWorkbenchRequested ? 'right-0 lg:right-[560px]' : igvInspectorOpen ? 'right-0 lg:right-[600px]' : 'right-0'}`}
                        />
                        {igvLoading && (
                            <div className="absolute inset-0 flex items-center justify-center bg-[var(--bg-primary)]/65 text-[var(--text-secondary)] text-xs">
                                Loading IGV viewer...
                            </div>
                        )}
                        {!igvLoading && igvError && (
                            <div className="absolute top-2 left-2 right-2 rounded border border-[color-mix(in_srgb,var(--error)_40%,transparent)] bg-[color-mix(in_srgb,var(--error)_10%,transparent)] text-[var(--error)] text-xs px-2 py-1.5">
                                {igvError}
                            </div>
                        )}
                        {!igvLoading && !igvError && !browserAlignmentTrack && (
                            <div className="absolute bottom-2 left-2 rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)]/85 text-[var(--text-secondary)] text-xs px-2 py-1.5">
                                {nativeIgv ? 'Native published reference and alignment tracks.' : igvAlignmentLoadDisposition.reason || 'Reference loaded; tracks autoload or use Load tracks.'}
                            </div>
                        )}

                        {signalWorkbenchRequested ? (
                            requestedViewerSessionReopenFailed ? (
                                <div role="alert" className="absolute right-2 top-2 z-20 max-w-md rounded border border-[color-mix(in_srgb,var(--error)_40%,transparent)] bg-[color-mix(in_srgb,var(--error)_10%,transparent)] px-3 py-2 text-xs text-[var(--error)]">
                                    Requested viewer session could not be reopened. No replacement session was created.
                                </div>
                            ) : requestedViewerSessionCompatibilityPending ? (
                                <div role="status" className="absolute right-2 top-2 z-20 max-w-md rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-xs text-[var(--text-secondary)]">
                                    Viewer session compatibility is still being verified.
                                </div>
                            ) : selectedJob && signalDatasetId && rawSignalRunId && rawSignalObservedGeneration ? (
                                <ReadAndSignalWorkbench
                                    datasetId={signalDatasetId}
                                    runId={rawSignalRunId}
                                    observedGeneration={rawSignalObservedGeneration}
                                    alignmentJobId={selectedJob.id}
                                    alignmentSession={selectedAlignmentSession}
                                    referenceRevisionId={signalReferenceRevisionId}
                                    currentLocus={igvCurrentLocus}
                                    viewerSession={compatibleSignalViewerSession}
                                    igvState={{
                                        alignment_display_mode: igvAlignmentDisplayMode,
                                        alignment_color_by: igvAlignmentColorBy,
                                        alignment_group_by: igvAlignmentGroupBy,
                                        reads_track_loaded: igvReadsTrackLoaded,
                                    }}
                                    onViewerSessionChange={acceptSignalViewerSession}
                                    onNavigateIgv={navigateFromSignalWorkbench}
                                />
                            ) : (
                                <div role="alert" className="absolute right-2 top-2 z-20 max-w-md rounded border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] px-3 py-2 text-xs text-[var(--warning)]">
                                    The selected job is not bound to both an immutable managed dataset and an immutable ONT run generation, so its signal workbench cannot open.
                                </div>
                            )
                        ) : igvInspectorOpen && selectedJob && selectedAlignmentSession?.ready && (
                            <RawReadInspector
                                jobId={selectedJob.id}
                                sessionId={selectedAlignmentSession.session_id}
                                currentLocus={igvCurrentLocus}
                                locusSlice={igvLocusSlice}
                                rawSignalBinding={rawSignalRunId && rawSignalObservedGeneration && rawSignalRepresentationId ? {
                                    runId: rawSignalRunId,
                                    observedGeneration: rawSignalObservedGeneration,
                                    representationId: rawSignalRepresentationId,
                                } : null}
                                onNavigateIgv={(read) => {
                                    const locus = alignmentReadIgvLocus(read);
                                    if (locus) navigateFromSignalWorkbench(locus.contig, locus.start, locus.end, 'sortable read table');
                                }}
                                onOpenRawSignal={barcodeSignalJobId ? (read) => openBarcodeSignal(read.read_id)
                                    : signalDatasetId && rawSignalRunId && rawSignalObservedGeneration ? (read) => void openSignalWorkbenchForRead(read) : undefined}
                            />
                        )}
                    </div>
                </div>
            </div>
        </div>
    );
}
