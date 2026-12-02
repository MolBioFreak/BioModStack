import type { Job } from '../../lib/api';
import { jobCategory } from '../../lib/jobCategories';
import { isNativeBinderGeneration } from '../../lib/nativeBinderResults';
import { formatSourceSummary } from './modelRecordHelpers';
import { getLineageFamily, getLineageGroupLabel, isPostRfantibodyStage } from './reviewSortFilterHelpers';
import type { JobSelectorGroup, JobSelectorOption } from './types';

export function buildJobSelectorOptions(
    selectorJobs: Job[],
    jobsById: Map<string, Job>,
    selectableLineageChildJobIds: Set<string>,
): JobSelectorOption[] {
    const sortedJobs = [...selectorJobs].sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
    const batchMap = new Map<string, { msaJob: Job | null; children: Job[]; totalDesigns: number }>();
    const childJobIds = new Set<string>();
    const lineageGroups = new Map<string, {
        representative: Job;
        parentJob: Job | undefined;
        totalDesigns: number;
        jobCount: number;
    }>();

    sortedJobs.forEach((job) => {
        // NGS and alignment outputs are routed to their own result surfaces;
        // do not collapse their jobs into protein design lineage groups.
        if (jobCategory(job) !== 'other') return;
        if (job.parent_job_id) {
            childJobIds.add(job.id);
        }
        if (!job.batch_id) return;
        const isMsaJob = job.mode === 'msa_generation' || job.name.endsWith('_msa');
        const existing = batchMap.get(job.batch_id);
        if (existing) {
            if (isMsaJob) {
                existing.msaJob = job;
                existing.totalDesigns += job.design_count || 0;
            } else {
                existing.children.push(job);
                existing.totalDesigns += job.design_count || 0;
                childJobIds.add(job.id);
            }
            return;
        }
        if (isMsaJob) {
            batchMap.set(job.batch_id, {
                msaJob: job,
                children: [],
                totalDesigns: job.design_count || 0,
            });
            return;
        }
        batchMap.set(job.batch_id, {
            msaJob: null,
            children: [job],
            totalDesigns: job.design_count || 0,
        });
        childJobIds.add(job.id);
    });

    const regularOptions: JobSelectorOption[] = [];
    sortedJobs.forEach((job) => {
        const isSelectableLineageChild = selectableLineageChildJobIds.has(job.id);
        if (isSelectableLineageChild) {
            const groupKey = `${job.parent_job_id}:${getLineageFamily(job)}`;
            const existing = lineageGroups.get(groupKey);
            if (existing) {
                existing.totalDesigns += job.design_count || 0;
                existing.jobCount += 1;
            } else {
                lineageGroups.set(groupKey, {
                    representative: job,
                    parentJob: job.parent_job_id ? jobsById.get(job.parent_job_id) : undefined,
                    totalDesigns: job.design_count || 0,
                    jobCount: 1,
                });
            }
            return;
        }

        if (childJobIds.has(job.id)) return;

        const date = new Date(job.created_at);
        const dateStr = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
        const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
        const batchData = job.batch_id ? batchMap.get(job.batch_id) : null;
        const hasChildren = Boolean(batchData && batchData.children.length > 0);
        const displayDesigns = (() => {
            if (jobCategory(job) === 'alignments') return 'Family alignment';
            if (jobCategory(job) === 'ngs') return 'NGS results';
            if (isPostRfantibodyStage(job)) {
                const rawCount = Number(job.awaiting_payload?.raw_candidate_count || 0);
                const screenedCount = Number(job.awaiting_payload?.filtered_candidate_count || 0);
                if (screenedCount > 0) return `Raw ${rawCount.toLocaleString()} / Screened ${screenedCount.toLocaleString()}`;
                if (rawCount > 0) return `Raw ${rawCount.toLocaleString()}`;
            }
            if (!hasChildren && !job.design_count && isNativeBinderGeneration(job)) return 'Native results';
            const total = hasChildren ? (batchData?.totalDesigns || 0) : (job.design_count || 0);
            return `${total.toLocaleString()} designs`;
        })();
        const childIndicator = hasChildren ? ` • ${batchData?.children.length || 0} variants` : '';
        const sourceSummary = formatSourceSummary(job);
        const detailParts = [
            `${dateStr} ${timeStr}`,
            job.model_id || job.mode,
            childIndicator ? childIndicator.slice(3) : null,
            displayDesigns,
            sourceSummary ? `from ${sourceSummary}` : null,
        ].filter(Boolean);
        regularOptions.push({
            key: job.id,
            value: job.id,
            group: 'jobs',
            title: job.name,
            detail: detailParts.join(' • '),
            searchText: `${job.name} ${job.model_id || ''} ${job.mode || ''} ${displayDesigns} ${sourceSummary || ''}`.toLowerCase(),
            createdAt: date.getTime(),
        });
    });

    const lineageOptions = Array.from(lineageGroups.entries()).map(([groupKey, group]) => {
        const date = new Date(group.representative.created_at);
        const dateStr = date.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
        const timeStr = date.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
        const groupLabel = getLineageGroupLabel(group.representative);
        const parentName = group.parentJob?.name || 'Paused review root';
        const sourceSummary = formatSourceSummary(group.representative);
        return {
            key: groupKey,
            value: group.representative.id,
            group: 'lineage' as const,
            groupKey,
            title: `${parentName} • ${groupLabel}`,
            detail: [
                `${dateStr} ${timeStr}`,
                `${group.jobCount} job${group.jobCount === 1 ? '' : 's'}`,
                `${group.totalDesigns.toLocaleString()} outputs`,
                sourceSummary ? `from ${sourceSummary}` : null,
            ].filter(Boolean).join(' • '),
            searchText: `${parentName} ${groupLabel} ${group.representative.name} ${group.totalDesigns} ${sourceSummary || ''}`.toLowerCase(),
            createdAt: date.getTime(),
        };
    });

    return [...regularOptions, ...lineageOptions].sort((a, b) => b.createdAt - a.createdAt);
}

export function filterJobSelectorOptions(
    jobSelectorOptions: JobSelectorOption[],
    jobSelectorSearch: string,
): JobSelectorOption[] {
    const query = jobSelectorSearch.trim().toLowerCase();
    if (!query) return jobSelectorOptions;
    return jobSelectorOptions.filter((option) => option.searchText.includes(query));
}

export function groupJobSelectorOptions(
    filteredJobSelectorOptions: JobSelectorOption[],
): JobSelectorGroup[] {
    return ([
        {
            key: 'jobs',
            label: 'Jobs',
            options: filteredJobSelectorOptions.filter((option) => option.group === 'jobs'),
        },
        {
            key: 'lineage',
            label: 'Lineage Outputs',
            options: filteredJobSelectorOptions.filter((option) => option.group === 'lineage'),
        },
    ]).filter((group) => group.options.length > 0);
}
