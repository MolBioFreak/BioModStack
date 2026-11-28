import { lazy, Suspense, useState } from 'react';

const HandoffPanel = lazy(() => import('./FrustratometerCandidateHandoffPanel'));

export function SelectedStructureAnalysis({ jobId, designId, launchContextId, onOpenJob }: {
    jobId: string; designId: string; launchContextId?: string | null; onOpenJob: (id: string) => void;
}) {
    const [open, setOpen] = useState(false);
    return <details className="text-sm" onToggle={event => setOpen(event.currentTarget.open)}>
        <summary className="cursor-pointer">Analyze this structure with PyTorch Frustratometer</summary>
        {open && <Suspense fallback={<p>Loading analysis settings…</p>}>
            <HandoffPanel sourceJobId={jobId} designId={designId} launchContextId={launchContextId} onOpenJob={onOpenJob} />
        </Suspense>}
    </details>;
}
