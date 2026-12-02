import type { ReactNode } from 'react';
import { StructurePredictionWorkspace } from '../lazyComponents';
import { useResultsView } from '../resultsViewContext';
import { OverviewStatsSection } from './OverviewStatsSection';
import { OverviewBottomSection } from './OverviewBottomSection';

interface OverviewTabProps {
    mdHandoffAvailable: boolean;
    mdHandoffButton: (primary?: boolean) => ReactNode;
}

export function OverviewTab({ mdHandoffAvailable, mdHandoffButton }: OverviewTabProps) {
    const {
        setActiveTab,
        selectedDesignId,
        selectDesign,
        selectedDesignIds,
        setSelectedDesignIds,
        activeJob,
        totalDesigns,
        predictionModelId,
        predictionDataTable,
        inspectionDesigns,
        overviewStats,
    } = useResultsView();
    return (
        <>
            {predictionDataTable && activeJob && (
                <div className="p-4">
                    <StructurePredictionWorkspace
                        job={activeJob}
                        designs={inspectionDesigns}
                        totalDesigns={totalDesigns}
                        selectedDesignId={selectedDesignId}
                        onSelectDesign={selectDesign}
                        onOpenStructure={() => setActiveTab('structure')}
                        onCompare={() => setActiveTab('compare_designs')}
                        actions={mdHandoffAvailable ? mdHandoffButton(true) : null}
                        operationIds={selectedDesignIds}
                        onOperationToggle={(id, checked) => setSelectedDesignIds((ids) => (checked ? (ids.includes(id) ? ids : [...ids, id]) : ids.filter((item) => item !== id)))}
                    />
                </div>
            )}
            {!['protenix', 'opendde', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId) && overviewStats && (
                <div className="p-6 space-y-6">
                    <OverviewStatsSection overviewStats={overviewStats} />
                    <OverviewBottomSection />
                </div>
            )}
            {!['protenix', 'opendde', 'boltz2', 'boltz_cp_experimental', 'esmfold2'].includes(predictionModelId) && !overviewStats && (
                <div className="flex min-h-[360px] items-center justify-center px-6 py-12">
                    <div className="max-w-xl rounded-xl border border-slate-700/60 bg-slate-900/60 p-6 text-center">
                        <div className="text-sm font-semibold text-slate-100">No overview data loaded</div>
                        <p className="mt-2 text-sm leading-6 text-slate-400">
                            No persisted design rows or review-summary metadata are available for this view. Check this job’s retained results and status for available outputs.
                        </p>
                    </div>
                </div>
            )}
        </>
    );
}
