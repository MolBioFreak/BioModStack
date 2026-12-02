import type { CmSource } from '../conformationalMappingApi';
import { sourceLabel } from './helpers';
import { cardClass, inputClass, type LauncherState } from './types';

interface RunRecordSectionProps {
    form: LauncherState;
    update: <K extends keyof LauncherState>(key: K, value: LauncherState[K]) => void;
    backendLabel: string;
    expectedCount: number;
    selectedSource: CmSource | undefined;
    availableChainIds: string[];
    validationErrors: string[];
}

export function RunRecordSection({
    form,
    update,
    backendLabel,
    expectedCount,
    selectedSource,
    availableChainIds,
    validationErrors,
}: RunRecordSectionProps) {
    return (
        <section className={cardClass} aria-labelledby="cm-run-record-heading">
            <div className="flex items-start justify-between gap-3">
                <div>
                    <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-orange-300">1</p>
                    <h3 id="cm-run-record-heading" className="mt-1 font-semibold text-white">Run record</h3>
                    <p className="mt-1 text-xs text-slate-500">Name, notes, and derived details</p>
                </div>
                <span className={`rounded-full px-2.5 py-1 text-[11px] font-medium ${validationErrors.length ? 'bg-amber-500/10 text-amber-200' : 'bg-emerald-500/10 text-emerald-200'}`}>
                    {validationErrors.length ? 'Draft' : 'Ready'}
                </span>
            </div>
            <div className="mt-4 grid gap-4 lg:grid-cols-2">
                <label className="space-y-1 text-sm">
                    Run name
                    <input value={form.name} maxLength={255} onChange={(event) => update('name', event.target.value)} className={inputClass} />
                </label>
                <div className="rounded-xl border border-slate-800 bg-slate-950/40 p-3 text-xs">
                    <span className="text-slate-500">Effective workflow</span>
                    <div className="mt-1 font-medium text-white">{backendLabel}</div>
                    <span className="mt-2 block text-slate-500">Planned output</span>
                    <div className="mt-1 text-white">{expectedCount.toLocaleString()} candidate{expectedCount === 1 ? '' : 's'}</div>
                </div>
                <label className="space-y-1 text-sm lg:col-span-2">
                    Notes
                    <textarea
                        value={form.notes}
                        maxLength={4000}
                        rows={5}
                        onChange={(event) => update('notes', event.target.value)}
                        className={inputClass}
                        placeholder="Purpose, hypothesis, or handling context"
                    />
                    <span className="block text-right text-[11px] text-slate-600">{form.notes.length.toLocaleString()} / 4,000</span>
                </label>
            </div>
            <div className="mt-3 grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Owner</span><div className="mt-1 text-slate-200">Personal workflow</div></div>
                <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Input</span><div className="mt-1 truncate text-slate-200">{selectedSource ? sourceLabel(selectedSource) : 'Not selected'}</div></div>
                <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Chains</span><div className="mt-1 text-slate-200">{availableChainIds.join(', ') || 'Derived at server normalization'}</div></div>
                <div className="rounded-lg border border-slate-800 p-3"><span className="text-slate-500">Validation</span><div className="mt-1 text-slate-200">{validationErrors.length ? `${validationErrors.length} blocking` : 'Typed request ready'}</div></div>
            </div>
        </section>
    );
}
