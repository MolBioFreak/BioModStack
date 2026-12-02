import type {
    AssemblyOperationResponse,
    DnaWeaverPlanResponse,
    GoldenGateAssemblyOptionsResponse,
} from '../../../../lib/api';
import type { SequenceData } from '../../types';
import { sealedLabel, type AssemblyMode, type GibsonWorkflow } from './assemblyHelpers';

export function GibsonModeSection({
    gibsonWorkflow,
    sequenceData,
    plannerMinFragmentLength,
    plannerMaxFragmentLength,
    plannerOverlapLength,
    plannerVendorName,
    plannerPricePerBp,
    plannerLeadTimeDays,
    planning,
    dnaWeaverPlan,
    onWorkflowChange,
    onPlannerMinChange,
    onPlannerMaxChange,
    onPlannerOverlapChange,
    onPlannerVendorChange,
    onPlannerPriceChange,
    onPlannerLeadTimeChange,
    onPlanVendorFragments,
    onDownloadVendorOrder,
}: {
    gibsonWorkflow: GibsonWorkflow;
    sequenceData: SequenceData;
    plannerMinFragmentLength: number;
    plannerMaxFragmentLength: number;
    plannerOverlapLength: number;
    plannerVendorName: string;
    plannerPricePerBp: number;
    plannerLeadTimeDays: number;
    planning: boolean;
    dnaWeaverPlan: DnaWeaverPlanResponse | null;
    onWorkflowChange: (workflow: GibsonWorkflow) => void;
    onPlannerMinChange: (value: number) => void;
    onPlannerMaxChange: (value: number) => void;
    onPlannerOverlapChange: (value: number) => void;
    onPlannerVendorChange: (value: string) => void;
    onPlannerPriceChange: (value: number) => void;
    onPlannerLeadTimeChange: (value: number) => void;
    onPlanVendorFragments: () => void;
    onDownloadVendorOrder: (format: 'fasta' | 'csv') => void;
}) {
    return (
        <>
            <div className="grid grid-cols-1 gap-2 rounded-xl border border-slate-700 bg-slate-900/50 p-1.5 sm:grid-cols-3">
                <button
                    type="button"
                    onClick={() => onWorkflowChange('plan')}
                    className={`rounded-lg px-3 py-2 text-xs font-medium ${gibsonWorkflow === 'plan' ? 'bg-cyan-600 text-white' : 'text-slate-400 hover:bg-slate-800'}`}
                >
                    Plan vendor fragments (DNA Weaver)
                </button>
                <button
                    type="button"
                    onClick={() => onWorkflowChange('validate')}
                    className={`rounded-lg px-3 py-2 text-xs font-medium ${gibsonWorkflow === 'validate' ? 'bg-slate-700 text-white' : 'text-slate-400 hover:bg-slate-800'}`}
                >
                    Validate purchased fragments
                </button>
                <button
                    type="button"
                    onClick={() => onWorkflowChange('design')}
                    className={`rounded-lg px-3 py-2 text-xs font-medium ${gibsonWorkflow === 'design' ? 'bg-violet-600 text-white' : 'text-slate-400 hover:bg-slate-800'}`}
                >
                    PCR template route (optional)
                </button>
            </div>
            {gibsonWorkflow === 'plan' ? (
                <div className="space-y-3 rounded-lg border border-cyan-900/60 bg-cyan-950/20 px-3 py-3 text-xs leading-5 text-cyan-100/80">
                    <p>DNA Weaver will split the current full construct into purchasable, pre-overlapped vendor fragments, then pydna must independently reconstruct the exact requested product.</p>
                    <div className="grid gap-2 sm:grid-cols-3">
                        <label>Minimum core bp<input type="number" min={60} value={plannerMinFragmentLength} onChange={(event) => onPlannerMinChange(Number(event.target.value))} className="mt-1 w-full rounded border border-cyan-900 bg-slate-950 px-2 py-1" /></label>
                        <label>Maximum core bp<input type="number" min={101} value={plannerMaxFragmentLength} onChange={(event) => onPlannerMaxChange(Number(event.target.value))} className="mt-1 w-full rounded border border-cyan-900 bg-slate-950 px-2 py-1" /></label>
                        <label>Terminal overlap nt<input type="number" min={15} max={80} value={plannerOverlapLength} onChange={(event) => onPlannerOverlapChange(Number(event.target.value))} className="mt-1 w-full rounded border border-cyan-900 bg-slate-950 px-2 py-1" /></label>
                        <label>Vendor/profile<input value={plannerVendorName} onChange={(event) => onPlannerVendorChange(event.target.value)} className="mt-1 w-full rounded border border-cyan-900 bg-slate-950 px-2 py-1" /></label>
                        <label>Configured price / bp<input type="number" min={0} step="0.01" value={plannerPricePerBp} onChange={(event) => onPlannerPriceChange(Number(event.target.value))} className="mt-1 w-full rounded border border-cyan-900 bg-slate-950 px-2 py-1" /></label>
                        <label>Configured lead time, days<input type="number" min={0} value={plannerLeadTimeDays} onChange={(event) => onPlannerLeadTimeChange(Number(event.target.value))} className="mt-1 w-full rounded border border-cyan-900 bg-slate-950 px-2 py-1" /></label>
                    </div>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="text-cyan-200/70">Target: {sequenceData.name} • {sequenceData.sequence.length.toLocaleString()} bp • {sequenceData.circular ? 'circular' : 'linear'}</span>
                        <button type="button" onClick={onPlanVendorFragments} disabled={planning} className="rounded-lg bg-cyan-600 px-3 py-1.5 font-medium text-white hover:bg-cyan-500 disabled:opacity-50">
                            {planning ? 'Planning vendor fragments…' : 'Plan vendor fragments'}
                        </button>
                    </div>
                    {dnaWeaverPlan && (
                        <div className="space-y-2 rounded border border-slate-700 bg-slate-950/40 p-2">
                            <div className="font-medium">{dnaWeaverPlan.ordered_fragments.length} fragments • {dnaWeaverPlan.pydna_exact_candidate_count} exact pydna candidate(s)</div>
                            <div>DNA Weaver {dnaWeaverPlan.planner_version} → pydna {dnaWeaverPlan.validator_version} • price model {dnaWeaverPlan.estimated_price ?? 'unavailable'} • lead {dnaWeaverPlan.estimated_lead_time_days ?? 'unavailable'} days</div>
                            <code className="block break-all text-[10px] text-cyan-200/60">Plan SHA-256: {dnaWeaverPlan.plan_checksum}</code>
                            <div className="space-y-1">
                                {dnaWeaverPlan.quality_checks.filter((check) => check.status !== 'pass').length > 0 && <div className="text-slate-400">Notes</div>}
                                {dnaWeaverPlan.quality_checks.filter((check) => check.status !== 'pass').map((check) => <div key={check.check_id} className="text-amber-300">{check.detail}</div>)}
                            </div>
                            <div className="flex gap-2">
                                <button type="button" onClick={() => onDownloadVendorOrder('fasta')} className="rounded bg-slate-800 px-2 py-1">Export order FASTA</button>
                                <button type="button" onClick={() => onDownloadVendorOrder('csv')} className="rounded bg-slate-800 px-2 py-1">Export order CSV</button>
                            </div>
                        </div>
                    )}
                </div>
            ) : (
                <p className="rounded-lg border border-cyan-900/60 bg-cyan-950/20 px-3 py-2 text-xs leading-5 text-cyan-100/80">
                    Standard workup: order complete, pre-overlapped DNA fragments externally and assemble them in-house. Paste exact purchased sequences here to validate every Gibson junction. Use the PCR route only when deliberately amplifying from physical template DNA.
                </p>
            )}
        </>
    );
}

export function GibsonOverlapControls({
    minOverlap,
    preferredOverlap,
    maxOverlap,
    onMinChange,
    onPreferredChange,
    onMaxChange,
}: {
    minOverlap: number;
    preferredOverlap: number;
    maxOverlap: number;
    onMinChange: (value: number) => void;
    onPreferredChange: (value: number) => void;
    onMaxChange: (value: number) => void;
}) {
    return (
        <div className="grid gap-3 rounded-xl border border-slate-700 bg-slate-900/50 p-3 sm:grid-cols-3">
            <label className="space-y-1">
                <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Minimum overlap</span>
                <input type="range" min={12} max={40} value={minOverlap} onChange={(event) => onMinChange(Number(event.target.value))} className="w-full accent-violet-500" />
                <div className="text-xs text-slate-400">{minOverlap} nt</div>
            </label>
            <label className="space-y-1">
                <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Preferred overlap</span>
                <input type="range" min={16} max={60} value={preferredOverlap} onChange={(event) => onPreferredChange(Number(event.target.value))} className="w-full accent-violet-500" />
                <div className="text-xs text-slate-400">{preferredOverlap} nt</div>
            </label>
            <label className="space-y-1">
                <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Maximum overlap</span>
                <input type="range" min={24} max={120} value={maxOverlap} onChange={(event) => onMaxChange(Number(event.target.value))} className="w-full accent-violet-500" />
                <div className="text-xs text-slate-400">{maxOverlap} nt</div>
            </label>
        </div>
    );
}

export function GoldenGateManualSettings({
    goldenGateEnzyme,
    goldenGateOptions,
    onEnzymeChange,
}: {
    goldenGateEnzyme: string;
    goldenGateOptions: GoldenGateAssemblyOptionsResponse | null;
    onEnzymeChange: (value: string) => void;
}) {
    return (
        <div className="rounded-xl border border-slate-700 bg-slate-900/50 p-3">
            <p className="mb-2 text-xs leading-5 text-slate-400">Post-digestion fragment assembly: supply prepared fragment sequences and end metadata. This does not digest raw Type IIS-flanked parts or migrate saved end-strand conventions. Warnings describe possible alternative ligations, not a fidelity estimate.</p>
            <label className="space-y-1">
                <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Type IIS enzyme</span>
                <select
                    value={goldenGateEnzyme}
                    onChange={(event) => onEnzymeChange(event.target.value)}
                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5"
                >
                    {(goldenGateOptions?.enzymes || []).map((enzyme) => (
                        <option key={enzyme.enzyme_id} value={enzyme.enzyme_id}>
                            {enzyme.canonical_name} • {enzyme.overhang_length} nt overhang
                        </option>
                    ))}
                </select>
            </label>
        </div>
    );
}

export function AssemblyResultSummary({
    result,
    mode,
    onLoadResult,
}: {
    result: AssemblyOperationResponse;
    mode: AssemblyMode;
    onLoadResult: () => void;
}) {
    return (
        <div ref={(el) => el?.scrollIntoView?.({ block: 'nearest' })} className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/50 p-3">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div>
                    <div className="font-medium text-slate-100">{result.message}</div>
                    <div className="mt-1 text-xs text-slate-500">
                        {result.product.length.toLocaleString()} nt • {result.product.circular ? 'circular' : 'linear'}
                    </div>
                </div>
                <button
                    type="button"
                    onClick={onLoadResult}
                    className="rounded-lg bg-cyan-600 px-3 py-2 text-xs font-medium text-white transition-colors hover:bg-cyan-500"
                >
                    Load product
                </button>
            </div>

            {result.product.validation_notes.length > 0 && (
                <div className="rounded border border-emerald-900/50 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-300">
                    {result.product.validation_notes.join(' • ')}
                </div>
            )}

            {result.product.warnings.length > 0 && (
                <div className="space-y-1 rounded border border-amber-900/50 bg-amber-950/40 px-3 py-2 text-xs text-amber-300">
                    {result.product.warnings.map((warning) => (
                        <div key={warning}>{warning}</div>
                    ))}
                </div>
            )}

            <div className="space-y-2">
                <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Junctions</div>
                <div className="space-y-2">
                    {result.product.junctions.map((junction, index) => (
                        <div key={`${junction.left_fragment_id}:${junction.right_fragment_id}:${index}`} className="rounded border border-slate-800 bg-slate-950/70 px-3 py-2">
                            <div className="font-medium text-slate-200">
                                {junction.left_fragment_name} → {junction.right_fragment_name}
                            </div>
                            {mode === 'ligation' && <div className="mt-1 text-xs text-slate-300" data-junction-sealed={junction.sealed ?? 'unknown'}>{sealedLabel(junction.sealed)}</div>}
                            {mode === 'ligation' && result.junction_sites?.find((site) => site.left_fragment_id === junction.left_fragment_id && site.right_fragment_id === junction.right_fragment_id) && <div className="mt-1 text-xs text-slate-300" data-junction-site>{result.junction_sites.find((site) => site.left_fragment_id === junction.left_fragment_id && site.right_fragment_id === junction.right_fragment_id)?.note}</div>}
                            <div className="mt-1 text-xs text-slate-400">
                                {junction.overlap_sequence
                                    ? `${junction.overlap_length} nt overlap`
                                    : junction.overhang_sequence
                                        ? `${junction.left_end_type}/${junction.right_end_type} • ${junction.overhang_sequence}`
                                        : 'Validated junction'}
                            </div>
                        </div>
                    ))}
                </div>
            </div>
        </div>
    );
}
