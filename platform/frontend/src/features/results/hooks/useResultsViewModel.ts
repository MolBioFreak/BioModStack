import { useResultsCoreState } from './useResultsCoreState';
import { useResultsJobs } from './useResultsJobs';
import { useResultsDesigns } from './useResultsDesigns';
import { useResultsTableProjection } from './useResultsTableProjection';
import { useDesignAnalysisQueries } from './useDesignAnalysisQueries';
import { useOverviewAnalysisSummary } from './useOverviewAnalysisSummary';
import { useSelectedDesignDetails } from './useSelectedDesignDetails';
import { useResultsFilterActions } from './useResultsFilterActions';
import { useSavedFilterSetMutations } from './useSavedFilterSetMutations';
import { useResultsSelectionActions } from './useResultsSelectionActions';
import { useResultsRefinement } from './useResultsRefinement';

export function useResultsViewModel() {
    const core = useResultsCoreState();
    const jobsState = useResultsJobs(core);
    const designsState = useResultsDesigns(core, jobsState);
    const tableProjection = useResultsTableProjection(core, jobsState, designsState);
    const analysisQueries = useDesignAnalysisQueries(core, designsState);
    const analysisSummary = useOverviewAnalysisSummary(core, designsState, analysisQueries);
    const detailsState = useSelectedDesignDetails(
        core,
        jobsState,
        designsState,
        tableProjection,
        analysisQueries,
        analysisSummary,
    );
    const filterActions = useResultsFilterActions(core, jobsState, designsState, tableProjection);
    const savedFilterMutations = useSavedFilterSetMutations(
        core,
        designsState,
        tableProjection,
        filterActions,
    );
    const selectionActions = useResultsSelectionActions(core, designsState, tableProjection);
    const refinement = useResultsRefinement(core, jobsState, designsState, tableProjection);

    return {
        ...core,
        ...jobsState,
        ...designsState,
        ...tableProjection,
        ...analysisQueries,
        ...analysisSummary,
        ...detailsState,
        ...filterActions,
        ...savedFilterMutations,
        ...selectionActions,
        ...refinement,
    };
}

export type ResultsViewModel = ReturnType<typeof useResultsViewModel>;
