import { ExecutionTargetPicker } from '../../components/ExecutionTargetPicker';
import { sanitizeDisplayValue } from '../../lib/blobRefs';
import type { JobSubmissionState } from './useJobSubmissionState';

interface PreparedStructureConfirmViewProps {
    state: JobSubmissionState;
}

export function PreparedStructureConfirmView({ state }: PreparedStructureConfirmViewProps) {
    const { preparedStructureScheduler, preparedStructureRequest, submitPreparedStructure } = state;
    if (!preparedStructureScheduler) return null;

    return (
        <div className="min-h-screen bg-slate-950 p-6 text-slate-100">
            <main className="mx-auto max-w-4xl space-y-5">
                <section className="rounded-2xl border border-blue-500/40 bg-blue-950/30 p-5">
                    <h1 className="text-xl font-semibold">Confirm prepared Project structure prediction</h1>
                    <ExecutionTargetPicker workflowRequest={preparedStructureRequest} />
                    <p className="mt-2 text-sm text-blue-100/80">
                        This request is immutable. BioModStack will submit the exact server-pinned scheduler values; the native structure form cannot recompute or edit them.
                    </p>
                    <dl className="mt-4 grid gap-3 text-xs sm:grid-cols-2">
                        <div><dt className="text-slate-400">Project</dt><dd className="break-all font-mono">{preparedStructureScheduler.context.project_id}</dd></div>
                        <div><dt className="text-slate-400">Preparation</dt><dd className="break-all font-mono">{preparedStructureScheduler.context.preparation_id}</dd></div>
                        <div><dt className="text-slate-400">Model / mode</dt><dd className="font-mono">{preparedStructureScheduler.modelId} / {preparedStructureScheduler.mode}</dd></div>
                        <div><dt className="text-slate-400">Job name</dt><dd>{preparedStructureScheduler.name}</dd></div>
                    </dl>
                </section>
                <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
                    <h2 className="text-sm font-semibold">Exact pinned scientific request</h2>
                    <pre className="mt-3 max-h-[32rem] overflow-auto rounded-lg bg-slate-950 p-4 text-xs text-slate-300">{JSON.stringify(sanitizeDisplayValue(preparedStructureScheduler.params), null, 2)}</pre>
                </section>
                {submitPreparedStructure.error && (
                    <p role="alert" className="rounded-lg border border-red-500/40 bg-red-950/40 p-3 text-sm text-red-100">
                        {String(submitPreparedStructure.error instanceof Error ? submitPreparedStructure.error.message : submitPreparedStructure.error)}
                    </p>
                )}
                <button
                    type="button"
                    disabled={submitPreparedStructure.isPending}
                    onClick={() => submitPreparedStructure.mutate()}
                    className="rounded-lg bg-blue-500 px-4 py-2 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50"
                >
                    {submitPreparedStructure.isPending ? 'Submitting exact prepared request…' : 'Submit exact prepared request'}
                </button>
            </main>
        </div>
    );
}
