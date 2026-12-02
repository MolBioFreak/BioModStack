import { useResultsView } from '../resultsViewContext';
import { AntibodyToolbar } from './AntibodyToolbar';
import { AntibodySummaryTables } from './AntibodySummaryTables';
import { AntibodyDetails } from './AntibodyDetails';

export function AntibodyTab() {
    const { selectedDesign } = useResultsView();
    return (
        <div className="p-6 space-y-6">
            {!selectedDesign ? (
                <div className="flex flex-col items-center justify-center py-20 text-slate-500">
                    <div className="text-4xl mb-4">🧬</div>
                    <p>Select an antibody design to inspect.</p>
                </div>
            ) : (
                <>
                    <AntibodyToolbar selectedDesign={selectedDesign} />
                    <AntibodySummaryTables selectedDesign={selectedDesign} />
                    <AntibodyDetails selectedDesign={selectedDesign} />
                </>
            )}
        </div>
    );
}
