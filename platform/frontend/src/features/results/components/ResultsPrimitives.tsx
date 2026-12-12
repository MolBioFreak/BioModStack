import { Suspense, useState, type ReactNode } from 'react';
import { formatApiErrorMessage } from '../metricHelpers';

export function SelectedCandidateOperations({ count, children }: { count: number; children: ReactNode }) {
    const [opened, setOpened] = useState(false);
    return <details className="my-4 rounded-xl border border-slate-700 bg-slate-900/50 p-4"
        onToggle={event => { if (event.currentTarget.open) setOpened(true); }}>
        <summary className="cursor-pointer text-sm font-semibold text-slate-200">Selected candidate operations ({count})</summary>
        {opened && <div className="mt-4"><Suspense fallback={<p role="status">Loading candidate operations…</p>}>{children}</Suspense></div>}
    </details>;
}

// Shared explicit failure state for job, routed-result, and design queries.
export function DataViewerQueryError({
    title,
    error,
    onRetry,
}: {
    title: string;
    error: unknown;
    onRetry: () => void;
}) {
    return (
        <div role="alert" data-testid="data-viewer-query-error" className="mb-4 rounded-xl border border-rose-500/30 bg-rose-500/10 p-4">
            <div className="text-sm font-semibold text-rose-100">{title}</div>
            <div className="mt-1 text-xs text-rose-200">{formatApiErrorMessage(error, 'The request failed.')}</div>
            <button type="button" onClick={onRetry} className="mt-3 rounded-lg border border-rose-400/40 bg-rose-500/15 px-3 py-1.5 text-xs font-medium text-rose-100 hover:bg-rose-500/25">Retry</button>
        </div>
    );
}

// Stat Card Component
export function StatCard({ label, value, subtitle, color = 'text-white' }: { label: string; value: string | number; subtitle?: string; color?: string }) {
    return (
        <div className="bg-slate-800/50 rounded-lg p-4 border border-slate-700/50">
            <div className="text-xs text-slate-500 uppercase tracking-wider mb-1">{label}</div>
            <div className={`text-2xl font-bold ${color}`}>{value}</div>
            {subtitle && <div className="text-xs text-slate-500 mt-1">{subtitle}</div>}
        </div>
    );
}
