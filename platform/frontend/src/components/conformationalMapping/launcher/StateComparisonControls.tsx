import type { CmTask } from '../conformationalMappingApi';
import { backendDisplayLabel } from './helpers';
import { inputClass, type LauncherState } from './types';

interface StateComparisonControlsProps {
    form: LauncherState;
    update: <K extends keyof LauncherState>(key: K, value: LauncherState[K]) => void;
}

export function StateComparisonControls({ form, update }: StateComparisonControlsProps) {
    if (form.backend === 'external_import') {
        return (
            <div className="mt-4 rounded-xl border border-slate-800 bg-slate-950/30 p-3 text-xs text-slate-500">
                State-landscape comparison is unavailable for a single imported coordinate. Register one immutable structure and compare it in the canonical results viewer.
            </div>
        );
    }
    return (
        <div className="mt-4 space-y-3 rounded-xl border border-slate-800 bg-slate-950/30 p-3">
            <label className="block space-y-1 text-sm">
                State-landscape comparison
                <select
                    aria-label="State-landscape comparison mode"
                    disabled={!form.frustratometerEnabled}
                    value={form.frustratometerEnabled ? form.stateComparisonMode : 'off'}
                    onChange={(event) => update('stateComparisonMode', event.target.value as LauncherState['stateComparisonMode'])}
                    className={inputClass}
                >
                    <option value="off">Off</option>
                    <option value="pairwise">Pairwise within target</option>
                    <option value="reference">Compare against explicit reference coordinate</option>
                </select>
            </label>
            {!form.frustratometerEnabled && (
                <p className="text-xs text-slate-500">
                    State-landscape comparison requires PyTorch Frustratometer. Enable Run PyTorch Frustratometer below to configure pairwise or reference landscape comparisons.
                </p>
            )}
            {form.frustratometerEnabled && form.stateComparisonMode !== 'off' && (
                <>
                    <label className="block space-y-1 text-sm">
                        Comparison target ID
                        <input
                            value={form.stateComparisonTargetId}
                            onChange={(event) => update('stateComparisonTargetId', event.target.value)}
                            placeholder="Target identifier"
                            className={inputClass}
                        />
                    </label>
                    {form.stateComparisonMode === 'reference' && (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble') && (
                        <div className="grid gap-3 sm:grid-cols-2">
                            <label className="space-y-1 text-sm">
                                Reference ordered seed
                                <input aria-label="Reference ordered seed" type="number" value={form.referenceOrderedSeed} onChange={(event) => update('referenceOrderedSeed', Number(event.target.value))} className={inputClass} />
                            </label>
                            <label className="space-y-1 text-sm">
                                Reference sample index
                                <input aria-label="Reference sample index" type="number" min={0} value={form.referenceSampleIndex} onChange={(event) => update('referenceSampleIndex', Number(event.target.value))} className={inputClass} />
                            </label>
                            <p className="sm:col-span-2 text-xs text-slate-500">
                                Reference backend: {backendDisplayLabel(form.backend)}. The server resolves the registered snapshot and candidate authority.
                            </p>
                        </div>
                    )}
                    {form.stateComparisonMode === 'reference' && form.backend === 'confornets' && (
                        <div className="grid gap-3 sm:grid-cols-2">
                            <label className="space-y-1 text-sm">
                                Reference task
                                <select aria-label="Reference ConforNets task" value={form.referenceTask} onChange={(event) => update('referenceTask', event.target.value as CmTask)} className={inputClass}>
                                    <option value="diversity">Diversity</option>
                                    <option value="mse">Reference-guided MSE</option>
                                    <option value="transfer">Transfer state</option>
                                </select>
                            </label>
                            {form.referenceTask === 'mse' && (
                                <label className="space-y-1 text-sm">
                                    Reference structure ID
                                    <input aria-label="Reference structure ID" value={form.referenceId} onChange={(event) => update('referenceId', event.target.value)} className={inputClass} />
                                </label>
                            )}
                            <label className="space-y-1 text-sm">
                                Reference run index
                                <input aria-label="Reference run index" type="number" min={0} value={form.referenceRunIndex} onChange={(event) => update('referenceRunIndex', Number(event.target.value))} className={inputClass} />
                            </label>
                            <label className="space-y-1 text-sm">
                                Reference saved step
                                <input aria-label="Reference saved step" type="number" min={0} value={form.referenceSavedStep} onChange={(event) => update('referenceSavedStep', Number(event.target.value))} className={inputClass} />
                            </label>
                            <label className="space-y-1 text-sm">
                                Reference ConforNet index
                                <input aria-label="Reference ConforNet index" type="number" min={0} value={form.referenceConfornetIndex} onChange={(event) => update('referenceConfornetIndex', Number(event.target.value))} className={inputClass} />
                            </label>
                            <label className="space-y-1 text-sm">
                                Reference sample index
                                <input aria-label="Reference sample index" type="number" min={0} value={form.referenceSampleIndex} onChange={(event) => update('referenceSampleIndex', Number(event.target.value))} className={inputClass} />
                            </label>
                            <p className="sm:col-span-2 text-xs text-slate-500">
                                Reference backend: canonical ConforNets. Chain, test case, and benchmark identity remain server-owned.
                            </p>
                        </div>
                    )}
                </>
            )}
        </div>
    );
}
