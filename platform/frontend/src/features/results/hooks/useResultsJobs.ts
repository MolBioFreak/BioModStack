import { useCallback, useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { fetchJobById, fetchJobs, type Job } from '../../../lib/api';
import { isCategoryVisible, jobCategory } from '../../../lib/jobCategories';
import { useJobCategoryVisibility } from '../../../lib/useJobCategoryVisibility';
import { isAntibodyRefinementMode } from '../../../lib/antibodyRefinementMode';
import { isNgsJob, ngsResultHref } from '../../../lib/ngsResultRouting';
import { jobPollingInterval } from '../../../lib/queryPolling';
import {
    hasFrustratometerResultSurface,
    parseWorkflowResultViewState,
} from '../../../components/frustratometer/frustratometerResultSurface';
import { primaryWorkflowResultModel } from '../../../components/frustratometer/frustratometerWorkflowModelResults';
import { useModelIntegrationConfig } from '../../../components/ModelIntegrationControl';
import { isNativeBinderGeneration } from '../../../lib/nativeBinderResults';
import { nativeSequenceResultKind } from '../../../components/NativeSequenceResults';
import { hasExplicitBinderTargetRoles } from '../metricHelpers';
import { getAvailableCdrLoopIds } from '../modelRecordHelpers';
import { coerceSavedReviewFilterSets, getLineageFamily } from '../reviewSortFilterHelpers';
import {
    buildJobSelectorOptions,
    filterJobSelectorOptions,
    groupJobSelectorOptions,
} from '../jobSelectorHelpers';
import type { ResultsCoreState } from './useResultsCoreState';

export function useResultsJobs(core: ResultsCoreState) {
    const { navigate, location, selectedJobId, requestedDesignId, setSelectedDesignId, setCurrentPage, appliedSavedFilterSetId, savedReviewFilterSetsOverride, jobSelectorRef, jobId } = core;
    const frustratometerIntegrationQuery = useModelIntegrationConfig('pytorch_frustratometer');
    const [categoryVisibility, setCategoryVisibility] = useJobCategoryVisibility('results', { ngs: false, alignments: true });
    const [showJobSelectorMenu, setShowJobSelectorMenu] = useState(false);
    const [jobSelectorSearch, setJobSelectorSearch] = useState('');
    const [debouncedJobSelectorSearch, setDebouncedJobSelectorSearch] = useState('');
    useEffect(() => {
        const timer = window.setTimeout(
            () => setDebouncedJobSelectorSearch(jobSelectorSearch.trim()),
            250,
        );
        return () => window.clearTimeout(timer);
    }, [jobSelectorSearch]);

    // Fetch a recent working set, then ask the server when the operator searches.
    const {
        data: jobsData,
        isLoading: jobsLoading,
        isError: jobsError,
        error: jobsQueryError,
        refetch: refetchJobs,
    } = useQuery({
        queryKey: ['jobs', 'include_children', 'summary', debouncedJobSelectorSearch, categoryVisibility.ngs, categoryVisibility.alignments],
        queryFn: ({ signal }) => fetchJobs({
            include_children: true,
            limit: 100,
            summary: true,
            q: debouncedJobSelectorSearch || undefined,
            exclude_ngs: !categoryVisibility.ngs,
            exclude_alignments: !categoryVisibility.alignments,
        }, undefined, signal),
    });
    const {
        data: routedJobData,
        isLoading: routedJobLoading,
        isError: routedJobError,
        error: routedJobQueryError,
        refetch: refetchRoutedJob,
    } = useQuery({
        queryKey: ['job', jobId, 'direct'],
        queryFn: () => fetchJobById(jobId!),
        enabled: Boolean(jobId),
        retry: false,
        refetchInterval: (query) => {
            const job = query.state.data?.data;
            if (nativeSequenceResultKind(job) || isNativeBinderGeneration(job) || (job?.model_id === 'esmfold2' && job.mode === 'blind_pose')
                || (job?.model_id === 'ligandmpnn' && job.mode === 'interface_context')) {
                return job?.status === 'queued' || job?.status === 'running' ? jobPollingInterval(1500, query) : false;
            }
            return false;
        },
    });
    const routedJob = routedJobData?.data;
    const jobs = useMemo(() => {
        const baseJobs = jobsData?.data.jobs ?? [];
        if (!routedJob) {
            return baseJobs;
        }
        if (!baseJobs.some((job: Job) => job.id === routedJob.id)) {
            return [routedJob, ...baseJobs];
        }
        return baseJobs.map((job: Job) => job.id === routedJob.id ? routedJob : job);
    }, [jobsData?.data.jobs, routedJob]);
    const selectorJobs = useMemo(() => jobs.filter((j: Job) => isCategoryVisible(j, categoryVisibility)), [jobs, categoryVisibility]);
    // Native NGS and family alignment results have their own workspaces.
    const nonNgsJobs = useMemo(() => jobs.filter((j: Job) => !isNgsJob(j) && jobCategory(j) !== 'alignments'), [jobs]);
    const jobsById = useMemo(
        () => new Map(nonNgsJobs.map((job: Job) => [job.id, job])),
        [nonNgsJobs],
    );
    const activeJob = useMemo(
        () => nonNgsJobs.find((j: Job) => j.id === selectedJobId),
        [nonNgsJobs, selectedJobId]
    );
    const primaryResultModelId = activeJob ? primaryWorkflowResultModel(activeJob) : 'workflow';
    const { model: resultSurface } = parseWorkflowResultViewState(location.search, { availableModelIds: [], primaryModelId: primaryResultModelId });
    const frustratometerSurfaceAvailable = hasFrustratometerResultSurface(activeJob);
    const activeParentJob = useMemo(
        () => activeJob?.parent_job_id ? nonNgsJobs.find((j: Job) => j.id === activeJob.parent_job_id) : undefined,
        [nonNgsJobs, activeJob?.parent_job_id]
    );
    const activeChildJobs = useMemo(
        () => activeJob
            ? nonNgsJobs.filter((job: Job) => job.parent_job_id === activeJob.id)
            : [],
        [activeJob, nonNgsJobs],
    );
    const activeJobHasDesignBearingChildren = useMemo(
        () => activeChildJobs.some((job) => (job.design_count || 0) > 0),
        [activeChildJobs],
    );
    const selectableLineageChildJobs = useMemo(
        () => nonNgsJobs.filter((job: Job) => {
            if (!job.parent_job_id || (job.design_count || 0) <= 0) return false;
            const parentJob = jobsById.get(job.parent_job_id);
            if (!parentJob) return true;
            return Boolean(parentJob.awaiting_input) || parentJob.status === 'awaiting_input' || (parentJob.design_count || 0) === 0;
        }),
        [jobsById, nonNgsJobs],
    );
    const selectableLineageChildJobIds = useMemo(
        () => new Set(selectableLineageChildJobs.map((job) => job.id)),
        [selectableLineageChildJobs],
    );
    const selectedLineageGroupKey = useMemo(() => {
        if (!activeJob?.parent_job_id || !selectableLineageChildJobIds.has(activeJob.id)) return null;
        return `${activeJob.parent_job_id}:${getLineageFamily(activeJob)}`;
    }, [activeJob, selectableLineageChildJobIds]);
    const jobSelectorOptions = useMemo(
        () => buildJobSelectorOptions(selectorJobs, jobsById, selectableLineageChildJobIds),
        [jobsById, selectorJobs, selectableLineageChildJobIds],
    );
    const filteredJobSelectorOptions = useMemo(
        () => filterJobSelectorOptions(jobSelectorOptions, jobSelectorSearch),
        [jobSelectorOptions, jobSelectorSearch],
    );
    const groupedJobSelectorOptions = useMemo(
        () => groupJobSelectorOptions(filteredJobSelectorOptions),
        [filteredJobSelectorOptions],
    );
    const isAntibodyContext = useMemo(() => {
        if (!activeJob) return false;
        const modelId = (activeJob.model_id || '').toLowerCase();
        const mode = (activeJob.mode || '').toLowerCase();
        return (
            modelId === 'rfantibody' ||
            modelId === 'rfantibody2' ||
            modelId === 'fampnn_child' ||
            modelId === 'ppiflow' ||
            (modelId === 'boltzgen' && mode === 'nanobody_binder') ||
            isAntibodyRefinementMode(mode)
        );
    }, [activeJob]);
    // A Resequence loop paused at its validation gate reuses the working-set panel (select designs,
    // Continue Workflow, optional PyTorch Frustratometer). Antibody jobs keep their own refinement wording.
    const isResequenceReviewContext = Boolean(activeJob?.awaiting_input)
        && String(activeJob?.awaiting_stage || '').toLowerCase() === 'post_structure_validation'
        && activeJob?.model_id === 'protein_modification_experimental'
        && activeJob?.mode === 'region_redesign';
    const showReviewWorkingSetPanel = isAntibodyContext || isResequenceReviewContext;
    const showBinderTargetConfidence = useMemo(() => hasExplicitBinderTargetRoles(activeJob), [activeJob]);
    const rfRawCount = Number(activeJob?.awaiting_payload?.raw_candidate_count || 0);
    const rfFilteredCount = Number(activeJob?.awaiting_payload?.filtered_candidate_count || 0);
    const persistedSavedReviewFilterSets = useMemo(
        () => coerceSavedReviewFilterSets(activeJob?.saved_selection_sets ?? activeJob?.awaiting_payload?.review_filter_sets),
        [activeJob?.awaiting_payload?.review_filter_sets, activeJob?.saved_selection_sets],
    );
    const savedReviewFilterSets = useMemo(
        () => savedReviewFilterSetsOverride ?? persistedSavedReviewFilterSets,
        [persistedSavedReviewFilterSets, savedReviewFilterSetsOverride],
    );
    const appliedSavedReviewFilterSet = useMemo(
        () => (appliedSavedFilterSetId
            ? savedReviewFilterSets.find((filterSet) => filterSet.id === appliedSavedFilterSetId) ?? null
            : null),
        [appliedSavedFilterSetId, savedReviewFilterSets],
    );
    const availableCdrLoopIds = useMemo(() => getAvailableCdrLoopIds(activeJob), [activeJob]);

    useEffect(() => {
        if (routedJob && isNgsJob(routedJob)) {
            navigate(ngsResultHref(routedJob.id, location.search), { replace: true });
        } else if (routedJob && jobCategory(routedJob) === 'alignments') {
            navigate(`/alignments/jobs/${encodeURIComponent(routedJob.id)}${location.search}`, { replace: true });
        }
    }, [routedJob, location.search, navigate]);

    useEffect(() => {
        if (requestedDesignId || !activeJob?.parent_job_id || !activeParentJob) return;
        if ((activeJob.design_count || 0) > 0) return;
        const parentOwnsInteractiveReview = Boolean(activeParentJob.awaiting_input) || activeParentJob.status === 'awaiting_input';
        if (!parentOwnsInteractiveReview) return;
        if (selectedJobId === activeParentJob.id) return;
        setSelectedDesignId('');
        setCurrentPage(1);
        navigate(`/designs/${activeParentJob.id}${location.search}`, { replace: true });
    }, [
        activeJob?.design_count,
        activeJob?.id,
        activeJob?.parent_job_id,
        activeParentJob,
        navigate,
        selectedJobId,
        requestedDesignId,
        location.search,
        setCurrentPage,
        setSelectedDesignId,
    ]);

    useEffect(() => {
        if (requestedDesignId || !activeJob) return;
        if (Boolean(activeJob.awaiting_input) || activeJob.status === 'awaiting_input') return;
        if ((activeJob.design_count || 0) > 0) return;

        const designBearingChildren = activeChildJobs.filter((job) => (job.design_count || 0) > 0);
        if (designBearingChildren.length !== 1) return;

        const childJob = designBearingChildren[0];
        if (!childJob?.id || selectedJobId === childJob.id) return;

        setSelectedDesignId('');
        setCurrentPage(1);
        navigate(`/designs/${childJob.id}${location.search}`, { replace: true });
    }, [
        activeChildJobs,
        activeJob,
        navigate,
        selectedJobId,
        requestedDesignId,
        location.search,
        setCurrentPage,
        setSelectedDesignId,
    ]);

    const handleSelectJob = useCallback((newId: string, replace = false) => {
        setSelectedDesignId('');
        setCurrentPage(1); // Reset pagination when switching jobs
        setShowJobSelectorMenu(false);
        setJobSelectorSearch('');
        if (newId) {
            const params = new URLSearchParams(location.search);
            if (newId !== selectedJobId) {
                ['design_id', 'artifact_id', 'target_state', 'native_candidate', 'native_scope', 'native_page', 'result_model', 'frustratometer_candidate', 'candidate_id', 'invocation_id'].forEach(key => params.delete(key));
            }
            const query = params.toString();
            const selected = jobs.find(job => job.id === newId);
            const destination = selected && jobCategory(selected) === 'alignments'
                ? `/alignments/jobs/${encodeURIComponent(newId)}${query ? `?${query}` : ''}`
                : selected && isNgsJob(selected)
                    ? ngsResultHref(newId, query ? `?${query}` : '')
                    : `/designs/${newId}${query ? `?${query}` : ''}`;
            navigate(destination, replace ? { replace: true } : undefined);
        } else {
            navigate('/designs', replace ? { replace: true } : undefined);
        }
    }, [navigate, location.search, selectedJobId, jobs, setCurrentPage, setSelectedDesignId]);
    useEffect(() => {
        if (!showJobSelectorMenu) return;
        const handlePointerDown = (event: MouseEvent) => {
            const target = event.target as Node | null;
            if (!jobSelectorRef.current?.contains(target)) {
                setShowJobSelectorMenu(false);
                setJobSelectorSearch('');
            }
        };
        document.addEventListener('mousedown', handlePointerDown);
        return () => document.removeEventListener('mousedown', handlePointerDown);
    }, [jobSelectorRef, showJobSelectorMenu]);

    return { frustratometerIntegrationQuery, categoryVisibility, setCategoryVisibility, showJobSelectorMenu, setShowJobSelectorMenu, jobSelectorSearch, setJobSelectorSearch, debouncedJobSelectorSearch, setDebouncedJobSelectorSearch, routedJob, jobs, selectorJobs, nonNgsJobs, jobsById, activeJob, primaryResultModelId, frustratometerSurfaceAvailable, activeParentJob, activeChildJobs, activeJobHasDesignBearingChildren, selectableLineageChildJobs, selectableLineageChildJobIds, selectedLineageGroupKey, jobSelectorOptions, filteredJobSelectorOptions, groupedJobSelectorOptions, isAntibodyContext, isResequenceReviewContext, showReviewWorkingSetPanel, showBinderTargetConfidence, rfRawCount, rfFilteredCount, persistedSavedReviewFilterSets, savedReviewFilterSets, appliedSavedReviewFilterSet, availableCdrLoopIds, handleSelectJob, jobsData, jobsLoading, jobsError, jobsQueryError, refetchJobs, routedJobData, routedJobLoading, routedJobError, routedJobQueryError, refetchRoutedJob, resultSurface };
}

export type ResultsJobsState = ReturnType<typeof useResultsJobs>;
