import { resolveApiResourceUrl } from '../runtime/tailnetEnvironment';
/**
 * JobDetailPage - Standalone page for viewing job details
 * 
 * Fetches job by ID from URL params and displays results with MolstarViewer.
 */

import { useState } from 'react';
import { useParams, Link, Navigate, useLocation } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { sourceResultReturn } from '../lib/sourceResultReturn';
import { ConformationalMappingViewer } from './conformationalMapping/ConformationalMappingViewer';
import MDResultsPane from './MDResultsPane';
import { cancelJob, fetchJobById, type Job } from '../lib/api';
import { isNgsJob, ngsResultHref } from '../lib/ngsResultRouting';
import { jobPollingInterval } from '../lib/queryPolling';
import { RemoteResultsPrompt } from './RemoteResultsPrompt';
import { RemoteDiagnosticsPrompt } from './RemoteDiagnosticsPrompt';
import { remoteResultsState } from './remoteResultsState';
import { isInternalChildJob, SaveJobToProjectDialog } from './project-manager/SaveJobToProjectDialog';

interface StructureFile {
    name: string;
    filename: string;
    path: string;
    type: 'pdb' | 'cif';
    size_bytes: number;
}

export function JobDetailPage() {
    const { jobId } = useParams<{ jobId: string }>();
    const location = useLocation();
    const returnParams = new URLSearchParams(location.search);
    const returnTo = sourceResultReturn(returnParams.get('return_to'));
    const [saveDialogOpen, setSaveDialogOpen] = useState(false);

    // Fetch job details
    const { data: job, isLoading: jobLoading, error: jobError } = useQuery<Job>({
        queryKey: ['job', jobId],
        queryFn: async () => {
            const res = await fetchJobById(jobId!);
            return res.data;
        },
        enabled: !!jobId,
        refetchInterval: (query) => {
            const job = query.state.data;
            // Keep polling if job is running
            const results = job && remoteResultsState(job);
            return job?.status === 'running' || job?.status === 'queued' || (results && !results.terminal) ? jobPollingInterval(3000, query) : false;
        },
    });

    const isMolecularDynamicsJob = job?.model_id === 'molecular_dynamics' ||
        job?.mode === 'molecular_dynamics' ||
        job?.mode === 'md';
    const isConformationalMappingJob = job?.model_id === 'conformational_mapping';
    const isNgsResultJob = job ? isNgsJob(job) : false;

    // Fetch structure files for structure prediction jobs
    const { data: structureData, isLoading: structureLoading } = useQuery<{ structures: StructureFile[], count: number }>({
        queryKey: ['structure-files', jobId],
        queryFn: async () => {
            const res = await fetch(`/api/jobs/${jobId}/structure-files`);
            if (!res.ok) throw new Error('Failed to fetch structure files');
            return res.json();
        },
        enabled: job?.status === 'completed' && !isMolecularDynamicsJob && !isConformationalMappingJob && !isNgsResultJob,
    });

    if (jobLoading) {
        return (
            <div className="flex items-center justify-center min-h-[60vh]">
                <div className="animate-spin rounded-full h-12 w-12 border-b-2 border-accent" />
            </div>
        );
    }

    if (jobError || !job) {
        return (
            <div className="max-w-4xl mx-auto px-4 py-12">
                <div className="bg-red-500/10 border border-red-500/30 rounded-xl p-6 text-center">
                    <h2 className="text-xl font-semibold text-red-400 mb-2">Job Not Found</h2>
                    <p className="text-slate-400 mb-4">The job with ID "{jobId}" could not be found.</p>
                    <Link to="/" className="text-accent hover:text-accent">
                        ← Back to Dashboard
                    </Link>
                </div>
            </div>
        );
    }

    if (isNgsResultJob) {
        return <Navigate replace to={ngsResultHref(job.id, location.search)} />;
    }

    if (isConformationalMappingJob) {
        if (!job.conformational_mapping_request_id) {
            return <div role="alert" className="max-w-3xl mx-auto px-4 py-12 text-red-200">
                Conformational Mapping request identity is unavailable for this job.
            </div>;
        }
        return (
            <>
                {!isInternalChildJob(job) && (
                    <div className="max-w-6xl mx-auto px-4 pt-4 flex justify-end">
                        <button
                            type="button"
                            onClick={() => setSaveDialogOpen(true)}
                            className="px-3 py-1 bg-indigo-500/10 text-indigo-300 border border-indigo-500/30 rounded-lg text-sm font-medium hover:bg-indigo-500/20 transition-colors"
                        >
                            Save to Project
                        </button>
                    </div>
                )}
                <ConformationalMappingViewer requestId={job.conformational_mapping_request_id} title={job.name} job={job} />
                <SaveJobToProjectDialog
                    open={saveDialogOpen}
                    job={job}
                    onClose={() => setSaveDialogOpen(false)}
                />
            </>
        );
    }

    return (
        <div className="max-w-6xl mx-auto px-4 py-8">
            {/* Back Link */}
            {returnTo && <Link to={returnTo} className="block text-cyan-300 mb-3">← {returnParams.get('return_label')?.slice(0, 100) || 'Source candidate'}</Link>}
            <Link
                to="/"
                className="inline-flex items-center gap-2 text-slate-400 hover:text-white mb-6 transition-colors"
            >
                ← Back to Dashboard
            </Link>

            {/* Job Header */}
            <RemoteResultsPrompt job={job} />
            <RemoteDiagnosticsPrompt job={job} />
            <div className="bg-slate-800/50 backdrop-blur-sm border border-slate-700/50 rounded-2xl p-6 mb-6">
                <div className="flex items-center justify-between mb-4">
                    <h1 className="text-2xl font-bold text-white">{job.name}</h1>
                    <Link className="text-sm text-accent" to={`/subjects/${encodeURIComponent('job:' + job.id)}`}>Linked proteins and structures</Link>
                    <div className="flex items-center gap-3">
                        <StatusBadge status={job.status} />
                        {!isInternalChildJob(job) && (
                            <button
                                type="button"
                                onClick={() => setSaveDialogOpen(true)}
                                className="px-3 py-1 bg-indigo-500/10 text-indigo-300 border border-indigo-500/30 rounded-lg text-sm font-medium hover:bg-indigo-500/20 transition-colors"
                            >
                                Save to Project
                            </button>
                        )}
                        {isMolecularDynamicsJob && (
                            <Link
                                to={`/designs/${job.id}`}
                                className="px-3 py-1 bg-cyan-500/10 text-cyan-300 border border-cyan-500/30 rounded-lg text-sm font-medium hover:bg-cyan-500/20 transition-colors"
                            >
                                MD Operations
                            </Link>
                        )}
                        {!isMolecularDynamicsJob && (job.status === 'running' || job.status === 'queued') && (
                            <button
                                onClick={() => {
                                    if (confirm('Are you sure you want to cancel this job?')) {
                                        cancelJob(job.id)
                                            .then(() => {
                                                window.location.reload();
                                            })
                                            .catch((err: unknown) => alert('Failed to cancel job: ' + (err instanceof Error ? err.message : String(err))));
                                    }
                                }}
                                className="px-3 py-1 bg-red-500/10 text-red-400 border border-red-500/30 rounded-lg text-sm font-medium hover:bg-red-500/20 transition-colors"
                            >
                                Cancel
                            </button>
                        )}
                    </div>
                </div>

                <div className="grid grid-cols-2 md:grid-cols-4 gap-4 text-sm">
                    <div>
                        <span className="text-slate-400">Model:</span>
                        <span className="text-white ml-2">{job.model_id}</span>
                    </div>
                    <div>
                        <span className="text-slate-400">Mode:</span>
                        <span className="text-white ml-2">{job.mode}</span>
                    </div>
                    <div>
                        <span className="text-slate-400">Created:</span>
                        <span className="text-white ml-2">
                            {new Date(job.created_at).toLocaleString()}
                        </span>
                    </div>
                    <div>
                        <span className="text-slate-400">Output:</span>
                        <span className="text-slate-300 ml-2 text-xs">{job.output_dir}</span>
                    </div>
                </div>
            </div>

            {/* Results Section */}
            <div className="bg-slate-800/50 backdrop-blur-sm border border-slate-700/50 rounded-2xl p-6">
                <h2 className="text-lg font-semibold text-white mb-4">Results</h2>

                {isMolecularDynamicsJob ? (
                    <MDResultsPane jobId={job.id} returnTo={returnTo} />
                ) : (
                    <>
                {job.status === 'running' && (
                    <div className="flex items-center gap-3 text-slate-400">
                        <div className="animate-spin rounded-full h-5 w-5 border-b-2 border-accent" />
                        Job is running...
                    </div>
                )}

                {job.status === 'queued' && (
                    <div className="text-slate-400">Job is queued, waiting to start...</div>
                )}

                {job.status === 'failed' && (
                    <div className="bg-red-500/10 border border-red-500/30 rounded-xl p-4">
                        <span className="text-red-400 font-medium">Error: </span>
                        <span className="text-slate-300">{job.error_message || 'Unknown error'}</span>
                    </div>
                )}

                {job.status === 'completed' && (
                    <div>
                        <h3 className="text-md font-medium text-white mb-4">
                            Structure Files ({structureData?.count || 0})
                        </h3>

                        {structureLoading ? (
                            <div className="flex items-center justify-center py-4">
                                <div className="animate-spin rounded-full h-6 w-6 border-b-2 border-accent" />
                            </div>
                        ) : structureData?.structures && structureData.structures.length > 0 ? (
                            <div className="grid gap-3">
                                {structureData.structures.map((struct) => (
                                    <div
                                        key={struct.path}
                                        className="flex items-center justify-between bg-slate-900/50 rounded-lg px-4 py-3 border border-slate-700/50 hover:border-accent/30 transition-colors"
                                    >
                                        <div className="flex items-center gap-3">
                                            <span className={`px-2 py-0.5 rounded text-xs font-medium uppercase ${struct.type === 'pdb'
                                                ? 'bg-green-500/20 text-green-400'
                                                : 'bg-blue-500/20 text-blue-400'
                                                }`}>
                                                {struct.type}
                                            </span>
                                            <div>
                                                <span className="text-white font-medium">{struct.name}</span>
                                                <span className="text-slate-500 text-sm ml-2">
                                                    ({(struct.size_bytes / 1024).toFixed(1)} KB)
                                                </span>
                                            </div>
                                        </div>
                                        <div className="flex gap-2">
                                            <a
                                                href={resolveApiResourceUrl(`/api/files/pdb/${struct.path}`)}
                                                target="_blank"
                                                rel="noopener noreferrer"
                                                className="px-3 py-1.5 bg-accent/20 text-accent rounded-lg text-sm hover:bg-accent/30 transition-colors"
                                            >
                                                View
                                            </a>
                                            <a
                                                href={resolveApiResourceUrl(`/api/files/download/${struct.path}`)}
                                                download={struct.filename}
                                                className="px-3 py-1.5 bg-slate-700/50 text-slate-300 rounded-lg text-sm hover:bg-slate-700 transition-colors"
                                            >
                                                Download
                                            </a>
                                        </div>
                                    </div>
                                ))}
                            </div>
                        ) : (
                            <div className="text-center py-8 text-slate-500">
                                No structure files found
                            </div>
                        )}

                        <div className="mt-4 text-sm text-slate-500">
                            Results directory: <code className="text-accent">{job.output_dir}</code>
                        </div>
                    </div>
                )}
                    </>
                )}
            </div>
            <SaveJobToProjectDialog
                open={saveDialogOpen}
                job={job}
                onClose={() => setSaveDialogOpen(false)}
            />
        </div>
    );
}

function StatusBadge({ status }: { status: string }) {
    const styles: Record<string, string> = {
        completed: 'bg-green-500/20 text-green-400 border-green-500/30',
        running: 'bg-blue-500/20 text-blue-400 border-blue-500/30',
        queued: 'bg-yellow-500/20 text-yellow-400 border-yellow-500/30',
        failed: 'bg-red-500/20 text-red-400 border-red-500/30',
        cancelled: 'bg-slate-500/20 text-slate-400 border-slate-500/30',
    };

    return (
        <span className={`px-3 py-1 rounded-full text-sm font-medium border ${styles[status] || styles.queued}`}>
            {status}
        </span>
    );
}

export default JobDetailPage;
