import type { Job } from '../../../lib/api';
import { normalizeNanoporeCloneState } from '../../../lib/nanoporeCloneState';
import { JobStageProgress } from '../../../components/JobStageProgress';
import type { useGlobalExperimentContext } from '../../../components/experiments/GlobalExperimentContext';
import { ontWorkflowDisplayName } from './artifactPaths';
import { STATUS_OPTIONS, type ToolkitView } from './types';

interface NgsJobsTableSectionProps {
    search: string;
    setSearch: (value: string) => void;
    statusFilter: string;
    setStatusFilter: (value: string) => void;
    page: number;
    setPage: (value: number) => void;
    pageSize: number;
    totalJobs: number;
    isLoading: boolean;
    jobsQueryIsError: boolean;
    jobsQueryError: unknown;
    filteredJobs: Job[];
    selectedJobId: string | null;
    selectedJob: Job | null;
    fullJobQueryIsSuccess: boolean;
    fullJobQueryIsError: boolean;
    updateQueryParams: ReturnType<typeof useGlobalExperimentContext>['updateQueryParams'];
    contextHref: ReturnType<typeof useGlobalExperimentContext>['contextHref'];
    navigate: (to: string) => void;
    selectView: (nextView: ToolkitView) => void;
    setInitialValues: (values: Record<string, unknown> | undefined) => void;
    onViewLogs: (jobId: string) => void;
}

export function NgsJobsTableSection({
    search, setSearch, statusFilter, setStatusFilter, page, setPage, pageSize,
    totalJobs, isLoading, jobsQueryIsError, jobsQueryError, filteredJobs,
    selectedJobId, selectedJob, fullJobQueryIsSuccess, fullJobQueryIsError,
    updateQueryParams, contextHref, navigate, selectView, setInitialValues, onViewLogs,
}: NgsJobsTableSectionProps) {
    return (
        <>
            <div className="flex items-center gap-3" aria-label="Jobs pagination">
                <span>{jobsQueryIsError ? 'Count unavailable' : `${totalJobs} matching jobs · Page ${page + 1} of ${Math.max(1, Math.ceil(totalJobs / pageSize))}`}</span>
                <button disabled={page === 0 || isLoading} onClick={() => setPage(page - 1)}>Previous page</button>
                <button disabled={(page + 1) * pageSize >= totalJobs || isLoading} onClick={() => setPage(page + 1)}>Next page</button>
            </div>

            <div className="grid grid-cols-1 lg:grid-cols-4 gap-3">
                <div className="lg:col-span-2">
                    <input
                        type="text"
                        value={search}
                        onChange={(e) => { setSearch(e.target.value); setPage(0); }}
                        placeholder="Search jobs..."
                        className="w-full bg-[var(--bg-secondary)] border border-[var(--border-primary)] rounded-lg px-3 py-2 text-sm text-[var(--text-primary)] focus:outline-none"
                        style={{ borderColor: 'var(--border-primary)' }}
                    />
                </div>
                <div>
                    <select
                        value={statusFilter}
                        onChange={(e) => { setStatusFilter(e.target.value); setPage(0); }}
                        className="w-full bg-[var(--bg-secondary)] border border-[var(--border-primary)] rounded-lg px-3 py-2 text-sm text-[var(--text-primary)] focus:outline-none"
                    >
                        {STATUS_OPTIONS.map((status) => (
                            <option key={status} value={status}>
                                {status === 'all' ? 'All statuses' : status}
                            </option>
                        ))}
                    </select>
                </div>
                <div className="flex justify-end">
                    <button
                        onClick={() => { setSearch(''); setStatusFilter('all'); setPage(0); }}
                        className="px-3 py-2 text-sm rounded border border-[var(--border-primary)] text-[var(--text-secondary)] hover:bg-[var(--bg-secondary)] transition-colors"
                    >
                        Reset Filters
                    </button>
                </div>
            </div>

            <div className="bg-[var(--bg-secondary)] rounded-lg border border-[var(--border-primary)] overflow-hidden">
                <div className="px-4 py-3 border-b border-[var(--border-primary)] flex items-center justify-between">
                    <h2 className="text-sm font-semibold text-[var(--text-primary)]">Nanopore Jobs</h2>
                    <button
                        onClick={() => selectView('launch')}
                        className="px-3 py-1.5 text-xs rounded text-[var(--text-on-accent)] transition-colors"
                        style={{ backgroundColor: 'var(--accent-primary)' }}
                    >
                        New Nanopore Run
                    </button>
                </div>
                <div data-ngs-runs-scroll className="h-[min(55vh,36rem)] min-h-[14rem] resize-y overflow-auto overscroll-contain">
                    <table className="w-full text-sm">
                        <thead className="sticky top-0 z-10 bg-[var(--bg-tertiary)] text-[var(--text-secondary)]">
                            <tr>
                                <th className="text-left px-4 py-2">Job</th>
                                <th className="text-left px-4 py-2">Workflow</th>
                                <th className="text-left px-4 py-2">Status</th>
                                <th className="text-left px-4 py-2">Stage</th>
                                <th className="text-left px-4 py-2">Created</th>
                                <th className="text-left px-4 py-2">Actions</th>
                            </tr>
                        </thead>
                        <tbody>
                            {jobsQueryIsError ? (
                                <tr>
                                    <td colSpan={6} role="alert" className="px-4 py-6 text-center text-[var(--error)]">Nanopore job summaries could not be loaded. {jobsQueryError instanceof Error ? jobsQueryError.message : String(jobsQueryError)}</td>
                                </tr>
                            ) : isLoading ? (
                                <tr>
                                    <td colSpan={6} className="px-4 py-6 text-center text-[var(--text-secondary)]">Loading nanopore jobs...</td>
                                </tr>
                            ) : filteredJobs.length === 0 ? (
                                <tr>
                                    <td colSpan={6} className="px-4 py-6 text-center text-[var(--text-secondary)]">No nanopore jobs found for current filters.</td>
                                </tr>
                            ) : (
                                filteredJobs.map((job) => (
                                    <tr
                                        key={job.id}
                                        className={`border-t border-[var(--border-primary)] hover:bg-[var(--bg-tertiary)] ${selectedJobId === job.id ? 'bg-[var(--bg-tertiary)]' : ''}`}
                                    >
                                        <td className="px-4 py-2 text-[var(--text-primary)]">{job.name}</td>
                                        <td className="px-4 py-2 text-[var(--text-secondary)]">{ontWorkflowDisplayName(job.params?.ont_workflow_id, job.mode)}</td>
                                        <td className="px-4 py-2">
                                            <span className={`px-2 py-0.5 rounded text-xs font-medium ${job.status === 'completed'
                                                ? 'bg-[color-mix(in_srgb,var(--success)_20%,transparent)] text-[var(--success)]'
                                                : job.status === 'running'
                                                    ? 'bg-[color-mix(in_srgb,var(--accent-primary)_20%,transparent)] text-[var(--accent-primary)]'
                                                    : job.status === 'queued'
                                                        ? 'bg-[color-mix(in_srgb,var(--accent-primary)_20%,transparent)] text-[var(--accent-primary)]'
                                                        : job.status === 'failed'
                                                            ? 'bg-[color-mix(in_srgb,var(--error)_20%,transparent)] text-[var(--error)]'
                                                            : 'bg-[var(--bg-tertiary)] text-[var(--text-secondary)]'
                                                }`}>
                                                {job.status}
                                            </span>
                                        </td>
                                        <td className="px-4 py-2 text-[var(--text-secondary)]"><JobStageProgress job={job} /></td>
                                        <td className="px-4 py-2 text-[var(--text-secondary)]">
                                            {new Date(job.created_at).toLocaleString()}
                                        </td>
                                        <td className="px-4 py-2">
                                            <div className="flex gap-2">
                                                <button
                                                    onClick={() => updateQueryParams({ job_id: job.id, viewer_session_id: null, view: null, run_id: null, reference_set_id: null, assignment_id: null })}
                                                    className="px-2 py-1 text-xs rounded bg-[var(--bg-tertiary)] hover:bg-[var(--bg-secondary)] text-[var(--text-primary)]"
                                                >
                                                    Inspect
                                                </button>
                                                <button
                                                    onClick={() => onViewLogs(job.id)}
                                                    className="px-2 py-1 text-xs rounded bg-[var(--bg-tertiary)] hover:bg-[var(--bg-secondary)] text-[var(--text-primary)]"
                                                >
                                                    Logs
                                                </button>
                                                <button
                                                    onClick={() => navigate(contextHref('/ngs', { section: 'analyses', job_id: job.id, viewer_session_id: null }))}
                                                    className="px-2 py-1 text-xs rounded bg-[var(--bg-tertiary)] hover:bg-[var(--bg-secondary)] text-[var(--text-primary)]"
                                                >
                                                    Open
                                                </button>
                                                <button
                                                    onClick={() => {
                                                        if (!selectedJob || selectedJob.id !== job.id) return;
                                                        setInitialValues(normalizeNanoporeCloneState(selectedJob));
                                                        selectView('launch');
                                                    }}
                                                    disabled={!fullJobQueryIsSuccess || selectedJob?.id !== job.id}
                                                    title={selectedJobId !== job.id
                                                        ? 'Inspect this run and wait for full detail before reusing parameters.'
                                                        : fullJobQueryIsError
                                                            ? 'Full job detail failed; parameter reuse is disabled.'
                                                            : !fullJobQueryIsSuccess
                                                                ? 'Loading full job detail before parameter reuse.'
                                                                : undefined}
                                                    className="px-2 py-1 text-xs rounded text-[var(--text-on-accent)] disabled:opacity-40 disabled:cursor-not-allowed"
                                                    style={{ backgroundColor: 'var(--accent-primary)' }}
                                                >
                                                    Reuse Params
                                                </button>
                                            </div>
                                        </td>
                                    </tr>
                                ))
                            )}
                        </tbody>
                    </table>
                </div>
            </div>
        </>
    );
}
