import { NanoporeTemplate } from '../../../components/NanoporeTemplate';
import NgsMolBioProjectHub from '../../../components/molbio-ngs/NgsMolBioProjectHub';
import { OntInstrumentPanel } from '../../../components/ngs/OntInstrumentPanel';
import { OntRawSignalPanel } from '../../../components/ngs/OntRawSignalPanel';
import { AlignmentAccessPageLifetime } from './AlignmentAccessPageLifetime';
import { IgvViewerModal } from './IgvViewerModal';
import { NgsJobsTableSection } from './NgsJobsTableSection';
import { RunInspectorPanel } from './RunInspectorPanel';
import { RunLogsModal } from './RunLogsModal';
import { NANOPORE_DOC_LINKS, NANOPORE_LICENSE_LINKS } from './types';
import { useIgvBrowserInit } from './useIgvBrowserInit';
import { useIgvSessionState } from './useIgvSessionState';
import { useIgvTrackActions } from './useIgvTrackActions';
import { useMethylationAnalysis } from './useMethylationAnalysis';
import { useMultimerAnalysis } from './useMultimerAnalysis';
import { useNgsJobsAndSelection } from './useNgsJobsAndSelection';

export { AlignmentAccessPageLifetime };

export function NGSToolkit() {
    const jobs = useNgsJobsAndSelection();
    const igv = useIgvSessionState({
        selectedJob: jobs.selectedJob,
        isCanonicalFastqQcRun: jobs.isCanonicalFastqQcRun,
        alignmentSessions: jobs.alignmentSessions,
        alignmentSessionsError: jobs.alignmentSessionsError,
        alignmentSessionsFetched: jobs.alignmentSessionsFetched,
        artifactIgvConfigs: jobs.artifactQuery.data?.igv,
        signalDatasetId: jobs.signalDatasetId,
        signalReferenceRevisionId: jobs.signalReferenceRevisionId,
        rawSignalRunId: jobs.rawSignalRunId,
        rawSignalObservedGeneration: jobs.rawSignalObservedGeneration,
        barcodeSignalJobId: jobs.barcodeSignalJobId,
        requestedViewerSessionId: jobs.requestedViewerSessionId,
        requestedViewerSessionData: jobs.requestedViewerSessionQuery.data,
        requestedViewerSessionIsFetched: jobs.requestedViewerSessionQuery.isFetched,
        requestedViewerSessionIsError: jobs.requestedViewerSessionQuery.isError,
        signalWorkbenchRequested: jobs.signalWorkbenchRequested,
        updateQueryParams: jobs.updateQueryParams,
    });
    useIgvBrowserInit(igv, jobs.selectedJob, jobs.barcodeSignalJobId);
    const { handleLoadIgvReadsTrack, handleLoadIgvLocusSlice } = useIgvTrackActions(igv, jobs.selectedJob);
    const multimer = useMultimerAnalysis({
        selectedJob: jobs.selectedJob,
        selectedJobParams: jobs.selectedJobParams,
        isCanonicalFastqQcRun: jobs.isCanonicalFastqQcRun,
        shouldShowMultimerInspector: jobs.shouldShowMultimerInspector,
        multimerArtifacts: jobs.multimerArtifacts,
        selectedReferenceFastaUrl: igv.activeIgvFastaUrl,
        toDownloadHref: jobs.toStreamHref,
        authoritativeSummary: jobs.ontFastqQcResultState.result?.multimer_summary,
    });
    const methylation = useMethylationAnalysis({
        selectedJob: jobs.selectedJob,
        shouldShowMethylationInspector: jobs.shouldShowMethylationInspector,
        methylationArtifacts: jobs.methylationArtifacts,
        activeIgvFastaUrl: igv.activeIgvFastaUrl,
        toDownloadHref: jobs.toStreamHref,
        authoritativeSummary: jobs.ontFastqQcResultState.result?.methylation_summary,
    });

    const {
        queryClient, navigate, updateQueryParams, contextHref,
        requestedJobId, requestedRunId, requestedReferenceSetId, requestedAssignmentId,
        requestedRunQuery, requestedReferenceSetQuery, requestedAssignmentQuery,
        view, selectView, initialValues, setInitialValues,
        selectedJobId, alignmentAccessRecoveryGenerationRef, runInspectorRef,
    } = jobs;

    return (
        <div className="min-h-screen min-w-0 bg-[var(--bg-primary)] p-3 sm:p-6 space-y-6 text-[var(--text-primary)]">
            <AlignmentAccessPageLifetime
                jobId={selectedJobId}
                queryClient={queryClient}
                recoveryGenerationRef={alignmentAccessRecoveryGenerationRef}
            />
            {((requestedRunId && !requestedRunQuery.data)
                || (requestedReferenceSetId && !requestedReferenceSetQuery.data)
                || (requestedAssignmentId && requestedAssignmentQuery.data?.data.manifest_id !== requestedAssignmentId)) && (
                <aside className="rounded-lg border border-[var(--border-secondary)] bg-[var(--bg-secondary)] px-4 py-2 text-xs text-[var(--text-secondary)]" aria-label="Exact NGS source context">
                    {requestedRunId && !requestedRunQuery.data && (
                        <span className="mr-3">Run <code>{requestedRunId}</code>{' '}
                            <strong>{requestedRunQuery.isError ? 'unavailable' : 'loading'}</strong>
                        </span>
                    )}
                    {requestedReferenceSetId && !requestedReferenceSetQuery.data && (
                        <span className="mr-3">Reference set <code>{requestedReferenceSetId}</code>{' '}
                            <strong>{!requestedJobId || requestedReferenceSetQuery.isError ? 'unavailable' : 'loading'}</strong>
                        </span>
                    )}
                    {requestedAssignmentId && requestedAssignmentQuery.data?.data.manifest_id !== requestedAssignmentId && (
                        <span>Assignment <code>{requestedAssignmentId}</code>{' '}
                            <strong>{requestedAssignmentQuery.isError || requestedAssignmentQuery.data ? 'unavailable' : 'loading'}</strong>
                        </span>
                    )}
                </aside>
            )}
            <header className="space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                        <h1 className="text-3xl font-bold text-[var(--text-primary)]">NGS Toolkit</h1>
                    </div>
                    <nav aria-label="NGS navigation" className="flex min-w-0 max-w-full flex-wrap items-center gap-2">
                        <NgsMolBioProjectHub presentation="launcher-dialog" />
                        <button
                            onClick={() => navigate('/designer')}
                            className="px-4 py-2 rounded-lg text-sm font-medium border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-secondary)] transition-colors"
                            title="Open Molecular Biology Toolkit"
                        >
                            Mol Bio Toolkit
                        </button>
                        <button
                            onClick={() => selectView('launch')}
                            className={`px-4 py-2 rounded-lg text-sm font-medium transition-all ${view === 'launch' ? 'bg-[var(--accent-primary)]/20 ring-1 ring-[var(--accent-primary)]/50 text-[var(--accent-primary)]' : 'bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:bg-[var(--bg-tertiary)]'}`}
                        >
                            Data Analysis
                        </button>
                        <button
                            onClick={() => selectView('instrument')}
                            className={`px-4 py-2 rounded-lg text-sm font-medium transition-all ${view === 'instrument' ? 'bg-[var(--accent-primary)]/20 ring-1 ring-[var(--accent-primary)]/50 text-[var(--accent-primary)]' : 'bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:bg-[var(--bg-tertiary)]'}`}
                        >
                            Instrument setup
                        </button>
                        <button
                            onClick={() => selectView('raw-signal')}
                            className={`px-4 py-2 rounded-lg text-sm font-medium transition-all ${view === 'raw-signal' ? 'bg-[var(--accent-primary)]/20 ring-1 ring-[var(--accent-primary)]/50 text-[var(--accent-primary)]' : 'bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:bg-[var(--bg-tertiary)]'}`}
                        >
                            Raw signal
                        </button>
                        <button
                            onClick={() => selectView('runs')}
                            className={`px-4 py-2 rounded-lg text-sm font-medium transition-all ${view === 'runs' ? 'bg-[var(--accent-primary)]/20 ring-1 ring-[var(--accent-primary)]/50 text-[var(--accent-primary)]' : 'bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:bg-[var(--bg-tertiary)]'}`}
                        >
                            Runs
                        </button>
                    </nav>
                </div>
                <details className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                    <summary className="cursor-pointer text-sm text-[var(--text-secondary)]">Tool documentation &amp; licenses</summary>
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                        {NANOPORE_DOC_LINKS.map((link) => (
                            <a
                                key={link.href}
                                href={link.href}
                                target="_blank"
                                rel="noreferrer"
                                className="px-2.5 py-1 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] text-xs text-[var(--text-primary)] hover:border-[var(--accent-secondary)] hover:text-[var(--text-action)] transition-colors"
                            >
                                {link.label}
                            </a>
                        ))}
                    </div>
                    <div data-bms-model-license-linkouts="true" className="mt-2.5 border-t border-[var(--border-primary)] pt-2.5">
                        <div className="mb-1.5 text-[11px] font-semibold uppercase tracking-[0.14em] text-[var(--text-secondary)]">Licenses</div>
                        <div className="flex flex-wrap items-center gap-2">
                            {NANOPORE_LICENSE_LINKS.map((link) => (
                                <a
                                    key={link.href}
                                    href={link.href}
                                    target="_blank"
                                    rel="noreferrer"
                                    className="px-2.5 py-1 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)]/60 text-xs text-[var(--text-secondary)] hover:border-amber-400/60 hover:text-amber-200 transition-colors"
                                >
                                    {link.label}
                                </a>
                            ))}
                        </div>
                    </div>
                </details>
            </header>

            {view === 'launch' ? (
                <NanoporeTemplate onBack={() => selectView('runs')} initialValues={initialValues} />
            ) : view === 'raw-signal' ? (
                <OntRawSignalPanel onAnalyzeExistingData={(values) => { if (values) setInitialValues(values); selectView('launch'); }} />
            ) : view === 'instrument' ? (
                <OntInstrumentPanel onAnalyzeExistingData={(values) => { if (values) setInitialValues(values); selectView('launch'); }} />
            ) : (
                <section className="space-y-4">
                    <NgsJobsTableSection
                        search={jobs.search}
                        setSearch={jobs.setSearch}
                        statusFilter={jobs.statusFilter}
                        setStatusFilter={jobs.setStatusFilter}
                        page={jobs.page}
                        setPage={jobs.setPage}
                        pageSize={jobs.pageSize}
                        totalJobs={jobs.totalJobs}
                        isLoading={jobs.isLoading}
                        jobsQueryIsError={jobs.jobsQueryIsError}
                        jobsQueryError={jobs.jobsQueryError}
                        filteredJobs={jobs.filteredJobs}
                        selectedJobId={jobs.selectedJobId}
                        selectedJob={jobs.selectedJob}
                        fullJobQueryIsSuccess={jobs.fullJobQuery.isSuccess}
                        fullJobQueryIsError={jobs.fullJobQuery.isError}
                        updateQueryParams={updateQueryParams}
                        contextHref={contextHref}
                        navigate={navigate}
                        selectView={selectView}
                        setInitialValues={setInitialValues}
                        onViewLogs={(jobId) => void jobs.handleViewLogs(jobId)}
                    />
                    <RunInspectorPanel
                        jobs={jobs}
                        igv={igv}
                        multimer={multimer}
                        methylation={methylation}
                        runInspectorRef={runInspectorRef}
                    />
                </section>
            )}

            {igv.igvModalOpen && (
                <IgvViewerModal
                    igv={igv}
                    selectedJob={jobs.selectedJob}
                    alignmentSessions={jobs.alignmentSessions}
                    artifactIgvConfigs={jobs.artifactQuery.data?.igv}
                    signalWorkbenchRequested={jobs.signalWorkbenchRequested}
                    signalDatasetId={jobs.signalDatasetId}
                    signalReferenceRevisionId={jobs.signalReferenceRevisionId}
                    rawSignalRunId={jobs.rawSignalRunId}
                    rawSignalObservedGeneration={jobs.rawSignalObservedGeneration}
                    barcodeSignalJobId={jobs.barcodeSignalJobId}
                    updateQueryParams={updateQueryParams}
                    onLoadReadsTrack={handleLoadIgvReadsTrack}
                    onLoadLocusSlice={handleLoadIgvLocusSlice}
                />
            )}

            {jobs.logsModalOpen && (
                <RunLogsModal
                    logsLoading={jobs.logsLoading}
                    logsData={jobs.logsData}
                    activeLogTab={jobs.activeLogTab}
                    setActiveLogTab={jobs.setActiveLogTab}
                    onClose={() => { jobs.setLogsModalOpen(false); jobs.setLogsData(null); }}
                />
            )}
        </div>
    );
}

export default NGSToolkit;
