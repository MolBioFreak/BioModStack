import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { predictionJobLabel } from '../../../lib/designFriendlyLabel';
import { JobCategoryFilter } from '../../../components/dashboard/JobCategoryFilter';
import { formatLineagePathSummary, formatSourceSummary } from '../modelRecordHelpers';
import { useResultsView } from '../resultsViewContext';
import { DataViewerQueryError } from './ResultsPrimitives';

interface ResultsHeaderBarProps {
    resultModelSelector: ReactNode;
    mdHandoffAvailable: boolean;
    mdHandoffButton: (primary?: boolean) => ReactNode;
}

export function ResultsHeaderBar({ resultModelSelector, mdHandoffAvailable, mdHandoffButton }: ResultsHeaderBarProps) {
    const {
        selectedJobId,
        activeTab,
        returnParams,
        safeReturnTo,
        jobSelectorRef,
        categoryVisibility,
        setCategoryVisibility,
        showJobSelectorMenu,
        setShowJobSelectorMenu,
        jobSelectorSearch,
        setJobSelectorSearch,
        activeJob,
        selectedLineageGroupKey,
        groupedJobSelectorOptions,
        handleSelectJob,
        jobsError,
        jobsQueryError,
        refetchJobs,
        predictionDataTable,
        activeBadgeLabel,
    } = useResultsView();
    return (
        <div className={`flex flex-col md:flex-row justify-between items-start md:items-center gap-4 ${predictionDataTable ? 'mb-2' : 'mb-6'}`}>
            <div className="min-w-0 max-w-full">
                <h1 className={`${predictionDataTable ? 'text-xl' : 'text-3xl'} font-bold text-white`}>Results Viewer</h1>
                {safeReturnTo && <Link className="text-sm text-cyan-300" to={safeReturnTo}>← {returnParams.get('return_label')?.slice(0, 100) || 'Source candidate'}</Link>}
                <p className={`text-slate-400 text-sm mt-1 [overflow-wrap:anywhere] ${predictionDataTable ? 'hidden' : ''}`}>
                    {activeJob ? <span title={activeJob.name}>{predictionDataTable ? predictionJobLabel(activeJob) : activeJob.name} • {activeJob.model_id}</span> : 'Import a dataset or open an existing workflow'}
                </p>
                <div className="mt-3">{resultModelSelector}</div>
                {activeJob && (
                    <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-slate-300">
                        {mdHandoffAvailable && !(predictionDataTable && activeTab === 'overview') && mdHandoffButton()}
                        {formatLineagePathSummary(
                            activeJob.stage_family,
                            activeJob.stage_mode,
                            activeJob.source_stage_family,
                            activeJob.source_stage_mode,
                        ) && (
                            <span className="rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1">
                                Path {formatLineagePathSummary(
                                    activeJob.stage_family,
                                    activeJob.stage_mode,
                                    activeJob.source_stage_family,
                                    activeJob.source_stage_mode,
                                )}
                            </span>
                        )}
                        {formatSourceSummary(activeJob) && (
                            <span className="rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1">
                                Source {formatSourceSummary(activeJob)}
                            </span>
                        )}
                    </div>
                )}
            </div>

            {/* Smart Job Selector */}
            <div className="flex w-full flex-wrap items-center gap-3 md:w-auto md:flex-nowrap">
                <div className="relative min-w-0 w-full md:w-auto" ref={jobSelectorRef}>
                    <button
                        type="button"
                        onClick={() => setShowJobSelectorMenu((current) => !current)}
                        className="flex w-full items-center justify-between gap-3 rounded-2xl border border-slate-700 bg-slate-900/80 px-4 py-3 text-left shadow-xl shadow-slate-950/30 transition-all hover:border-cyan-500/40 hover:bg-slate-900 md:w-[420px] md:min-w-[420px]"
                    >
                        <div className="min-w-0">
                            <div className="truncate text-sm font-medium text-white">
                                {activeJob ? <span title={activeJob.name}>{predictionDataTable ? predictionJobLabel(activeJob) : activeJob.name}</span> : 'Select a job...'}
                            </div>
                            <div className="truncate text-[11px] text-slate-400">
                                {activeJob
                                    ? `${activeJob.model_id || activeJob.mode} • ${activeBadgeLabel}`
                                    : 'Search workflows or downstream stage groups'}
                            </div>
                        </div>
                        <svg
                            className={`h-5 w-5 shrink-0 text-slate-400 transition-transform ${showJobSelectorMenu ? 'rotate-180' : ''}`}
                            fill="none"
                            stroke="currentColor"
                            viewBox="0 0 24 24"
                        >
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
                        </svg>
                    </button>

                    {showJobSelectorMenu && (
                        <div className="absolute right-0 z-50 mt-2 w-[min(520px,calc(100vw-2rem))] overflow-hidden rounded-2xl border border-slate-700 bg-slate-900/98 shadow-2xl shadow-slate-950/70 backdrop-blur">
                            <div className="border-b border-slate-800 p-3">
                                <JobCategoryFilter value={categoryVisibility} onChange={setCategoryVisibility} />
                                <input
                                    autoFocus
                                    type="text"
                                    value={jobSelectorSearch}
                                    onChange={(event) => setJobSelectorSearch(event.target.value)}
                                    placeholder="Search jobs, lineages, or stage families..."
                                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-sm text-white outline-none placeholder:text-slate-500 focus:border-blue-500"
                                />
                            </div>
                            <div className="max-h-[70vh] overflow-y-auto p-2">
                                {jobsError ? (
                                    <DataViewerQueryError
                                        title="Job search failed"
                                        error={jobsQueryError}
                                        onRetry={() => { void refetchJobs(); }}
                                    />
                                ) : groupedJobSelectorOptions.length === 0 ? (
                                    <div className="rounded-xl border border-slate-800 bg-slate-950/60 px-3 py-6 text-center text-sm text-slate-400">
                                        No jobs match this search.
                                    </div>
                                ) : (
                                    <div className="space-y-3">
                                        {groupedJobSelectorOptions.map((group) => (
                                            <div key={group.key}>
                                                <div className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-[0.18em] text-slate-500">
                                                    {group.label}
                                                </div>
                                                <div className="space-y-1">
                                                    {group.options.map((option) => {
                                                        const isSelected = option.value === selectedJobId || option.groupKey === selectedLineageGroupKey;
                                                        return (
                                                            <button
                                                                key={option.key}
                                                                type="button"
                                                                onClick={() => handleSelectJob(option.value)}
                                                                className={`w-full rounded-xl border px-3 py-2 text-left transition-colors ${isSelected
                                                                    ? 'border-blue-500/60 bg-blue-500/12 text-white'
                                                                    : 'border-slate-800 bg-slate-950/50 text-slate-200 hover:border-slate-700 hover:bg-slate-900'
                                                                    }`}
                                                            >
                                                                <div className="truncate text-sm font-medium">
                                                                    {option.title}
                                                                </div>
                                                                <div className="truncate text-[11px] text-slate-400">
                                                                    {option.detail}
                                                                </div>
                                                            </button>
                                                        );
                                                    })}
                                                </div>
                                            </div>
                                        ))}
                                    </div>
                                )}
                            </div>
                        </div>
                    )}
                </div>

                {/* Quick job info badge */}
                {activeJob && (
                    <div className="flex items-center gap-2 px-3 py-2 bg-slate-800/60 border border-slate-700 rounded-lg text-xs">
                        <span className={`w-2 h-2 rounded-full ${activeJob.status === 'completed' ? 'bg-emerald-400' :
                            activeJob.status === 'running' ? 'bg-blue-400 animate-pulse' :
                                activeJob.status === 'failed' ? 'bg-red-400' : 'bg-slate-400'
                            }`}></span>
                        <span className="text-slate-300 font-medium">{activeBadgeLabel}</span>
                    </div>
                )}
            </div>
        </div>
    );
}
