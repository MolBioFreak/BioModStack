import type { RefObject } from 'react';

import { JobStageProgress } from '../../../components/JobStageProgress';
import ExperimentReferenceLinks from '../../../components/molbio-ngs/ExperimentReferenceLinks';
import { BarcodeUnitsPanel } from '../../../components/ngs/BarcodeUnitsPanel';
import { NativeResultProjectAttach } from '../../../components/ngs/NativeResultProjectAttach';
import { NgsArtifactDownloads } from '../../../components/ngs/NgsArtifactDownloads';
import { OntFastqQcResultPanel } from '../../../components/ngs/OntFastqQcResultPanel';
import { OntReadReportPanel } from '../../../components/ngs/OntReadReportPanel';
import { OntReadSquigglePanel } from '../../../components/ngs/OntReadSquigglePanel';
import { PlasmidSummaryPanel } from '../../../components/ngs/PlasmidSummaryPanel';
import { PooledAssignmentReviewPanel } from '../../../components/ngs/PooledAssignmentReviewPanel';
import { SequenceQcManifestPanel } from '../../../components/ngs/SequenceQcManifestPanel';
import { formatParamValue, stageDisplayName } from './artifactPaths';
import { FastqMultimerQcSection } from './FastqMultimerQcSection';
import { MethylationReportSection } from './MethylationReportSection';
import type { IgvSessionState } from './useIgvSessionState';
import type { useMethylationAnalysis } from './useMethylationAnalysis';
import type { useMultimerAnalysis } from './useMultimerAnalysis';
import type { useNgsJobsAndSelection } from './useNgsJobsAndSelection';

interface RunInspectorPanelProps {
    jobs: ReturnType<typeof useNgsJobsAndSelection>;
    igv: IgvSessionState;
    multimer: ReturnType<typeof useMultimerAnalysis>;
    methylation: ReturnType<typeof useMethylationAnalysis>;
    runInspectorRef: RefObject<HTMLDivElement | null>;
}

export function RunInspectorPanel({
    jobs,
    igv,
    multimer,
    methylation,
    runInspectorRef,
}: RunInspectorPanelProps) {
    const {
        workspaceId, contextHref, domainExperimentId, stateRevisionId,
        selectedJobId, selectedJobSummary, fullJobQuery, selectedJob,
        stagesLoading, stagePayload, stageOutputs,
        alignmentAccessDenied, alignmentAccessRecoveryPending, alignmentAccessRecoveryError, restoreAlignmentAccess,
        signalDatasetId, rawSignalRunId, rawSignalObservedGeneration,
        isCanonicalFastqQcRun, barcodeSignalJobId,
        sequenceQcManifestState, ontFastqQcResultState,
        shouldShowMethylationInspector, shouldShowMultimerInspector,
        showOntReadReport, multimerArtifacts, methylationArtifacts,
    } = jobs;
    const {
        barcodeSignal, setBarcodeSignal, barcodeSignalRef, openBarcodeSignal,
        openIgvModal, openSignalWorkbench, navigateToLocalIgvRange, navigateToVerifiedLocus,
        igvMissingReason, igvReady, igvReadinessChecks, igvAuxReadinessChecks, igvTrackConfigDownloadHref,
    } = igv;

    return (
        <div
            ref={runInspectorRef}
            data-testid="ngs-run-inspector"
            tabIndex={-1}
            className="bg-[var(--bg-secondary)] rounded-lg border border-[var(--border-primary)] p-4 space-y-4 focus:outline-none focus:ring-2 focus:ring-[var(--accent-secondary)]"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-sm font-semibold text-[var(--text-primary)]">Run Inspector</h3>
                {selectedJobId && (
                    <div className="flex flex-wrap items-center gap-2">
                        {selectedJob && selectedJob.status === 'completed' && (
                            <NativeResultProjectAttach jobId={selectedJob.id} label={selectedJob.name || selectedJob.id} />
                        )}
                        {selectedJob ? (
                            <a
                                href={contextHref('/ngs', { section: 'evidence', job_id: selectedJob.id })}
                                className="px-3 py-1.5 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                            >
                                Evidence
                            </a>
                        ) : (
                            <span className="px-3 py-1.5 text-xs rounded border border-[var(--border-primary)] text-[var(--text-secondary)] opacity-50">Evidence</span>
                        )}
                        <button
                            onClick={() => void openIgvModal()}
                            disabled={!selectedJob || !!igvMissingReason}
                            title={igvMissingReason || 'Open IGV genome viewer'}
                            className="px-3 py-1.5 text-xs rounded border transition-colors text-[var(--text-primary)] border-[var(--border-primary)] hover:bg-[var(--bg-tertiary)] disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            Open IGV
                        </button>
                        <button
                            onClick={() => openSignalWorkbench()}
                            disabled={!selectedJob || !signalDatasetId || !rawSignalRunId || !rawSignalObservedGeneration}
                            title={!signalDatasetId
                                ? 'This job is not bound to an immutable managed dataset.'
                                : !rawSignalRunId || !rawSignalObservedGeneration
                                    ? 'This job is not bound to an immutable ONT run generation.'
                                    : 'Open the dataset-scoped read and signal workbench; reference controls remain gated until alignment is available.'}
                            className="px-3 py-1.5 text-xs rounded border transition-colors text-[var(--text-action)] border-[var(--accent-secondary)]/50 hover:bg-[var(--bg-tertiary)] disabled:opacity-40"
                        >
                            Read &amp; Signal Workbench
                        </button>
                        <span className="text-xs text-[var(--text-secondary)]" title={selectedJobId}>{selectedJob?.name || selectedJobId}</span>
                    </div>
                )}
            </div>

            {!selectedJobId ? (
                <p className="text-sm text-[var(--text-secondary)]">Select a run to inspect.</p>
            ) : fullJobQuery.isLoading ? (
                <p className="text-sm text-[var(--text-secondary)]">Loading full job detail…{selectedJobSummary ? ` List status: ${selectedJobSummary.status}.` : ''}</p>
            ) : fullJobQuery.isError ? (
                <p role="alert" className="rounded border border-[color-mix(in_srgb,var(--error)_40%,transparent)] bg-[color-mix(in_srgb,var(--error)_10%,transparent)] p-3 text-sm text-[var(--error)]">
                    Full job detail failed to load. Inspector, evidence links, artifacts, and parameter reuse remain disabled. {fullJobQuery.error instanceof Error ? fullJobQuery.error.message : String(fullJobQuery.error)}
                </p>
            ) : !selectedJob ? (
                <p role="alert" className="text-sm text-[var(--error)]">Full job detail returned no job record.</p>
            ) : (
                <>
                    {isCanonicalFastqQcRun && (
                        <div className="space-y-2">
                            <h4 className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">FASTQ QC result</h4>
                            <OntFastqQcResultPanel
                                result={ontFastqQcResultState.result}
                                loading={ontFastqQcResultState.loading}
                                error={ontFastqQcResultState.error}
                                projectId={workspaceId}
                                onOpenViewer={(locus) => {
                                    if (locus) navigateToLocalIgvRange(locus, 'verification evidence');
                                    else void openIgvModal();
                                }}
                                onRecoverAccess={ontFastqQcResultState.accessDenied ? restoreAlignmentAccess : undefined}
                                recoveryPending={alignmentAccessRecoveryPending}
                            />
                        </div>
                    )}
                    {!isCanonicalFastqQcRun && selectedJob.status === 'completed' && (
                        <PlasmidSummaryPanel
                            jobId={selectedJob.id}
                            projectId={workspaceId}
                            onOpenIgv={igvMissingReason ? undefined : () => void openIgvModal()}
                            onOpenSignal={barcodeSignalJobId ? () => openBarcodeSignal() : signalDatasetId && rawSignalRunId && rawSignalObservedGeneration ? () => openSignalWorkbench() : undefined}
                        />
                    )}
                    {barcodeSignal && barcodeSignal.jobId === barcodeSignalJobId && (
                        <div ref={barcodeSignalRef} tabIndex={-1}>
                            <button type="button" onClick={() => setBarcodeSignal(null)}>Close squiggles</button>
                            <OntReadSquigglePanel
                                key={`${barcodeSignal.jobId}:${barcodeSignal.opening}`}
                                jobId={barcodeSignal.jobId}
                                requestedReadId={barcodeSignal.readId}
                            />
                        </div>
                    )}
                    {showOntReadReport && (
                        <div className="space-y-2">
                            <h4 className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">Run result</h4>
                            <OntReadReportPanel
                                jobId={selectedJob.id}
                                onOpenSignal={signalDatasetId && rawSignalRunId && rawSignalObservedGeneration ? () => openSignalWorkbench() : undefined}
                            />
                        </div>
                    )}

                    <details className="rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)]/30 p-3" data-testid="ngs-technical-details">
                        <summary className="cursor-pointer text-xs font-medium uppercase tracking-wide text-[var(--text-secondary)]">
                            Technical details (parameters &amp; IGV diagnostics)
                        </summary>
                        <div className="mt-3 space-y-4">
                            <div className="grid grid-cols-1 md:grid-cols-2 gap-3 text-sm">
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)] mb-1">Job</div>
                                    <div className="text-[var(--text-primary)] font-medium">{selectedJob.name}</div>
                                </div>
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)] mb-1">Status</div>
                                    <div className="text-[var(--text-primary)]">{selectedJob.status}</div>
                                </div>
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)] mb-1">Job ID</div>
                                    <div className="text-[var(--text-secondary)] font-mono text-xs break-all">{selectedJob.id}</div>
                                </div>
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)] mb-1">Created</div>
                                    <div className="text-[var(--text-primary)]">{new Date(selectedJob.created_at).toLocaleString()}</div>
                                </div>
                            </div>

                            <ExperimentReferenceLinks
                                domainExperimentId={domainExperimentId}
                                stateRevisionId={stateRevisionId}
                                title="Exact molecular references for this NGS result"
                            />

                            <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
                                {([
                                    ['Input source', selectedJob.params?.pod5_dir ? 'pod5' : selectedJob.params?.bam_path ? 'bam' : selectedJob.params?.fastq_path ? 'fastq' : '—'],
                                    ['Pinned GPU (queue)', selectedJob.pinned_gpu],
                                    ['Pinned GPUs', selectedJob.params?.pinned_gpus],
                                    ['Lock GPUs', selectedJob.params?.lock_gpus],
                                    ['BAM force realign', selectedJob.params?.bam_force_realign],
                                    ['BAM min MAPQ', selectedJob.params?.bam_min_mapq],
                                    ['Dorado model', selectedJob.params?.dorado_model],
                                    ['Modified bases', selectedJob.params?.modified_bases],
                                    ['Min qscore (POD5 basecalling)', selectedJob.params?.min_qscore],
                                    ['Trim adapters', selectedJob.params?.trim_adapters],
                                    ['Run modkit', selectedJob.params?.run_modkit],
                                    ['Run FASTQ QC', selectedJob.params?.run_fastq_qc],
                                    ['Run multimer QC (legacy)', selectedJob.params?.run_multimer_qc],
                                    ['Expected plasmid size', selectedJob.params?.expected_plasmid_size],
                                    ['Min FASTQ read length', selectedJob.params?.min_fastq_read_length],
                                    ['FASTQ minimap2 preset', selectedJob.params?.fastq_minimap2_preset],
                                    ['FASTQ keep secondary', selectedJob.params?.fastq_minimap2_allow_secondary],
                                    ['IGV track window (bp)', selectedJob.params?.igv_track_window_bp],
                                    ['IGV report max sites', selectedJob.params?.igv_report_max_sites],
                                    ['IGV report flanking (bp)', selectedJob.params?.igv_report_flanking_bp],
                                    ['Run assembly', selectedJob.params?.run_assembly],
                                    ['Assembly tool', selectedJob.params?.wf_clone_assembly_tool],
                                    ['Approx size (bp)', selectedJob.params?.wf_clone_approx_size],
                                    ['Assembly coverage', selectedJob.params?.wf_clone_assm_coverage],
                                    ['Assembly trim length', selectedJob.params?.wf_clone_trim_length],
                                    ['Assembly min quality', selectedJob.params?.wf_clone_min_quality],
                                    ['wf-clone sample', selectedJob.params?.wf_clone_sample],
                                    ['Large construct mode', selectedJob.params?.wf_clone_large_construct],
                                ] as [string, unknown][]).map(([label, value]) => (
                                    <div key={label} className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                        <div className="text-xs text-[var(--text-secondary)] mb-1">{label}</div>
                                        <div className="text-[var(--text-primary)] text-sm break-all">{formatParamValue(value)}</div>
                                    </div>
                                ))}
                            </div>
                            <div className="space-y-2">
                                <h4 className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">IGV Readiness</h4>
                                <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                                    {igvReadinessChecks.map((check) => (
                                        <div key={check.label} className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-2">
                                            <div className="flex items-center justify-between gap-2">
                                                <div className="text-sm text-[var(--text-primary)]">{check.label}</div>
                                                <div className={`text-xs px-2 py-0.5 rounded ${check.ok ? 'bg-[color-mix(in_srgb,var(--success)_20%,transparent)] text-[var(--success)]' : 'bg-[color-mix(in_srgb,var(--error)_20%,transparent)] text-[var(--error)]'}`}>
                                                    {check.ok ? 'ready' : 'missing'}
                                                </div>
                                            </div>
                                        </div>
                                    ))}
                                </div>
                                <div className="pt-1">
                                    <div className="text-[11px] text-[var(--text-secondary)] mb-1">Optional analysis tracks</div>
                                    <div className="grid grid-cols-1 md:grid-cols-2 gap-2">
                                        {igvAuxReadinessChecks.map((check) => (
                                            <div key={check.label} className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-2">
                                                <div className="flex items-center justify-between gap-2">
                                                    <div className="text-xs text-[var(--text-primary)]">{check.label}</div>
                                                    <div className={`text-[10px] px-2 py-0.5 rounded ${check.ok ? 'bg-[color-mix(in_srgb,var(--success)_20%,transparent)] text-[var(--success)]' : 'bg-[var(--bg-tertiary)] text-[var(--text-secondary)]'}`}>
                                                        {check.ok ? 'found' : 'missing'}
                                                    </div>
                                                </div>
                                            </div>
                                        ))}
                                    </div>
                                </div>
                                {!igvReady && (
                                    <div className="space-y-2">
                                        <p className="text-xs text-[var(--text-secondary)]">IGV unavailable: {igvMissingReason}</p>
                                        {alignmentAccessDenied && (
                                            <button
                                                type="button"
                                                onClick={() => void restoreAlignmentAccess()}
                                                disabled={alignmentAccessRecoveryPending}
                                                className="px-2.5 py-1 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                                            >
                                                {alignmentAccessRecoveryPending ? 'Restoring access…' : 'Restore this browser’s access'}
                                            </button>
                                        )}
                                        {alignmentAccessRecoveryError && <p role="alert" className="text-xs text-[var(--error)]">{alignmentAccessRecoveryError}</p>}
                                    </div>
                                )}
                                {igvTrackConfigDownloadHref && (
                                    <div className="flex flex-wrap items-center gap-2 pt-1">
                                        <a href={igvTrackConfigDownloadHref} className="px-2 py-1 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors">
                                            Download track config
                                        </a>
                                    </div>
                                )}
                            </div>
                        </div>
                    </details>

                    <SequenceQcManifestPanel
                        status={sequenceQcManifestState.status}
                        manifest={sequenceQcManifestState.manifest}
                        message={sequenceQcManifestState.message}
                        onNavigateLocus={navigateToVerifiedLocus}
                    />

                    <PooledAssignmentReviewPanel
                        key={`pooled-assignment-review-${selectedJob.id}`}
                        barcodeSource={selectedJob.params?.pooled_source_bam}
                        jobId={selectedJob.id}
                        jobStatus={selectedJob.status}
                        mode={selectedJob.mode}
                        ontWorkflowId={selectedJob.params?.ont_workflow_id}
                        stageOutputs={stageOutputs}
                        files={selectedJob.files}
                        results={selectedJob.results}
                    />

                    <BarcodeUnitsPanel
                        key={`barcode-units-${selectedJob.id}`}
                        jobId={selectedJob.id}
                        modifiedBases={typeof selectedJob.params?.modified_bases === 'string' ? selectedJob.params.modified_bases : null}
                        enabled={selectedJob.status === 'completed' && selectedJob.model_id === 'nanopore' && selectedJob.mode === 'basecall_dna' && Boolean(selectedJob.params?.barcode_kit)}
                    />

                    {shouldShowMultimerInspector && (!isCanonicalFastqQcRun || Boolean(ontFastqQcResultState.result?.multimer_summary && ontFastqQcResultState.result.multimer_summary.source_mode !== 'unavailable')) && (
                        <FastqMultimerQcSection multimer={multimer} multimerArtifacts={multimerArtifacts} />
                    )}
                    {shouldShowMethylationInspector && (
                        <MethylationReportSection selectedJob={selectedJob} methylation={methylation} methylationArtifacts={methylationArtifacts} />
                    )}

                    {!isCanonicalFastqQcRun && (
                        <div className="space-y-2">
                            <h4 className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">Stage Progress</h4>
                            {stagesLoading ? (
                                <p className="text-sm text-[var(--text-secondary)]">Loading stage state...</p>
                            ) : (
                                <JobStageProgress job={selectedJob} stagePayload={stagePayload} showState />
                            )}
                        </div>
                    )}

                    {!isCanonicalFastqQcRun && (
                        <div className="space-y-2">
                            <h4 className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">Stage Artifacts</h4>
                            {selectedJob.status === 'completed' && <NgsArtifactDownloads jobId={selectedJob.id} />}
                            {Object.keys(stageOutputs).length === 0 ? (
                                <p className="text-sm text-[var(--text-secondary)]">No stage outputs recorded yet.</p>
                            ) : (
                                <div className="space-y-3">
                                    {Object.entries(stageOutputs).map(([stage, outputs]) => (
                                        <div key={stage} className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded p-3">
                                            <div className="text-sm text-[var(--text-primary)] mb-2">{stageDisplayName(stage)}</div>
                                            {outputs.length === 0 ? (
                                                <div className="text-xs text-[var(--text-secondary)]">No files listed.</div>
                                            ) : (
                                                <ul className="space-y-1">
                                                    {outputs.map((output) => {
                                                        const name = output.split('/').pop() || output;
                                                        return (
                                                            <li key={`${stage}:${output}`} className="text-xs">
                                                                <span className="text-[var(--text-secondary)] break-all">{name}</span>
                                                            </li>
                                                        );
                                                    })}
                                                </ul>
                                            )}
                                        </div>
                                    ))}
                                </div>
                            )}
                        </div>
                    )}
                </>
            )}
        </div>
    );
}
