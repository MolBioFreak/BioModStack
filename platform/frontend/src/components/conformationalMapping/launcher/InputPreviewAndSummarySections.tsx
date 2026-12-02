import { CM_SCIENTIFIC_LIMIT } from '../conformationalMappingSemantics';
import MolstarViewer from '../../MolstarViewer';
import { cardClass } from './types';
import type { useConformationalMappingController } from './useConformationalMappingController';

type Controller = ReturnType<typeof useConformationalMappingController>;

export function InputPreviewSection({ controller }: { controller: Controller }) {
    const {
        form, sourcePreviewUrl, selectedSource, sourceFile, selectedInputContext, availableChainIds,
    } = controller;
    return (
        <section className={cardClass} aria-labelledby="cm-preview-heading">
            <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-orange-300">4</p>
            <h3 id="cm-preview-heading" className="mt-1 font-semibold text-white">Input preview</h3>
            <p className="mt-1 text-xs text-slate-500">Resolved structure and selection context</p>
            <div className="mt-4 overflow-hidden rounded-xl border border-slate-800 bg-slate-950/50">
                {sourcePreviewUrl ? (
                    <MolstarViewer structureUrl={sourcePreviewUrl} format="cif" height={340} hideControls label="Selected CM input preview" />
                ) : (
                    <div className="flex h-[340px] items-center justify-center px-6 text-center text-sm text-slate-500">
                        {selectedSource
                            ? 'This immutable source has no browser-safe preview URL. Its identity remains available below.'
                            : 'Select a structure source or choose a local mmCIF file to preview it.'}
                    </div>
                )}
            </div>
            <div className="mt-4 grid gap-3 sm:grid-cols-2">
                <div className="rounded-xl border border-slate-800 p-3 text-xs">
                    <span className="text-slate-500">Selected input</span>
                    <div className="mt-1 break-words text-white">{selectedSource?.source_id || sourceFile?.name || 'None'}</div>
                </div>
                <div className="rounded-xl border border-slate-800 p-3 text-xs">
                    <span className="text-slate-500">Immutable provenance</span>
                    <div className="mt-1 break-all font-mono text-white">{selectedSource?.sha256 || 'Created after registration'}</div>
                </div>
            </div>
            {selectedSource && (
                <div className="mt-3 rounded-xl border border-slate-800 p-3 text-xs" aria-label="Preview source identity">
                    <span className="text-slate-500">Server-owned source identity</span>
                    <div className="mt-1 break-words leading-5 text-slate-200">{selectedInputContext}</div>
                </div>
            )}
            <div className="mt-4">
                <div className="text-xs text-slate-500">{form.backend === 'confornets' ? 'Server-canonical chain' : 'Retained source chains'}</div>
                {availableChainIds.length ? (
                    <div className="mt-2 flex flex-wrap gap-2">
                        {availableChainIds.map((chainId) => (
                            <span key={chainId} className="rounded-lg border border-slate-800 px-3 py-2 text-xs text-slate-300">Chain {chainId}</span>
                        ))}
                    </div>
                ) : (
                    <p className="mt-2 text-xs text-slate-500">Chain identities are derived after server-side source normalization.</p>
                )}
            </div>
            <p className="mt-4 rounded-lg border border-sky-500/20 bg-sky-500/5 p-3 text-xs leading-5 text-sky-100">{CM_SCIENTIFIC_LIMIT}</p>
        </section>
    );
}

export function PreSubmitSummarySection({ controller }: { controller: Controller }) {
    const {
        form, planningWarning, validationErrors, effectivePayload, backendLabel, selectedSource, selectedSourceId,
        availableChainIds, hasSelectedInputContext, selectedInputContext, expectedCount, estimatedStorageGiB,
        scientificSummary, expectedOutputsSummary, error, setError, submit, sources,
    } = controller;
    return (
        <section className={`${cardClass} ${planningWarning ? 'border-amber-500/40' : ''}`} aria-labelledby="cm-summary-heading">
            <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                    <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-orange-300">5</p>
                    <h3 id="cm-summary-heading" className="mt-1 font-semibold text-white">Pre-submit summary</h3>
                    <p className="mt-1 text-xs text-slate-500">Effective request</p>
                </div>
                <span className={`rounded-full px-3 py-1 text-xs font-medium ${validationErrors.length ? 'bg-red-500/10 text-red-200' : 'bg-emerald-500/10 text-emerald-200'}`}>
                    {validationErrors.length ? `${validationErrors.length} blocking issue${validationErrors.length === 1 ? '' : 's'}` : 'Ready for typed admission'}
                </span>
            </div>
            <div className="mt-4 grid gap-3 sm:grid-cols-2 xl:grid-cols-7">
                <div className="rounded-xl border border-slate-800 p-3 text-xs">
                    <span className="text-slate-500">Run</span>
                    <div className="mt-1 text-white">{effectivePayload?.name || form.name || 'Unnamed'}</div>
                </div>
                <div className="rounded-xl border border-slate-800 p-3 text-xs">
                    <span className="text-slate-500">Workflow</span>
                    <div className="mt-1 text-white">{backendLabel}</div>
                </div>
                <div className="rounded-xl border border-slate-800 p-3 text-xs">
                    <span className="text-slate-500">Input authority</span>
                    <div className="mt-1 truncate text-white">{selectedSource?.source_id || 'Not selected'}</div>
                    <div className="mt-1 truncate font-mono text-[11px] text-slate-400">{selectedSourceId || 'Source unresolved'}</div>
                    <div className="mt-1 truncate font-mono text-[11px] text-slate-500">{selectedSource ? `${selectedSource.source_kind} · ${selectedSource.sha256}` : 'Source unresolved'}</div>
                    <div className="mt-1 text-[11px] text-slate-500">
                        {[
                            form.backend === 'confornets' && selectedSource?.submission_policy && `server-canonical chain ${selectedSource.submission_policy.chain_id}`,
                            form.backend !== 'confornets' && availableChainIds.length > 0 && `retained chains ${availableChainIds.join(', ')}`,
                        ].filter(Boolean).join(' · ') || (hasSelectedInputContext ? 'Server-owned source context shown here' : 'Source identity unavailable')}
                    </div>
                </div>
                <div className="rounded-xl border border-slate-800 p-3 text-xs" aria-label="Selected input context">
                    <span className="text-slate-500">Selected input context</span>
                    <div className="mt-1 break-words leading-5 text-slate-200">{selectedInputContext}</div>
                </div>
                <div className="rounded-xl border border-slate-800 p-3 text-xs">
                    <span className="text-slate-500">Candidate coordinates</span>
                    <div className="mt-1 text-white">{expectedCount.toLocaleString()}</div>
                </div>
                <div className="rounded-xl border border-slate-800 p-3 text-xs">
                    <span className="text-slate-500">Planning storage</span>
                    <div className="mt-1 text-white">~{estimatedStorageGiB.toFixed(2)} GiB</div>
                </div>
                <div className="rounded-xl border border-slate-800 p-3 text-xs">
                    <span className="text-slate-500">Notes</span>
                    <div className="mt-1 text-white">{effectivePayload?.notes ? 'Included in immutable run record' : 'None'}</div>
                </div>
            </div>
            <div className="mt-3 grid gap-3 lg:grid-cols-2">
                <div className="rounded-xl border border-slate-800 p-3 text-xs">
                    <span className="text-slate-500">Effective scientific settings</span>
                    <div className="mt-1 leading-5 text-slate-200">{scientificSummary}</div>
                </div>
                <div className="rounded-xl border border-slate-800 p-3 text-xs">
                    <span className="text-slate-500">Expected outputs</span>
                    <div className="mt-1 leading-5 text-slate-200">{expectedOutputsSummary}</div>
                </div>
            </div>
            {validationErrors.length > 0 && (
                <ul className="mt-4 grid gap-2 text-sm text-red-200 sm:grid-cols-2">
                    {validationErrors.map((message) => (
                        <li key={message} className="rounded-lg border border-red-500/20 bg-red-500/5 px-3 py-2">{message}</li>
                    ))}
                </ul>
            )}
            {planningWarning && (
                <p className="mt-4 text-xs font-medium text-amber-200">Large request: confirm GPU queue capacity and durable result storage before submission.</p>
            )}
            {error && (
                <div role="alert" className="mt-4 rounded-xl border border-red-500/30 bg-red-500/10 p-4 text-sm text-red-200">{error}</div>
            )}
            <div className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-slate-800 pt-4">
                <p className="max-w-3xl text-xs leading-5 text-slate-500">
                    Submission uses <code>/api/conformational-mapping/requests</code>. The request persists notes, selected-input identity, source hash, model/sample context, chains, backend settings, and expected cardinality.
                </p>
                <button
                    type="button"
                    disabled={validationErrors.length > 0 || submit.isPending || sources.isError}
                    onClick={() => { setError(null); submit.mutate(); }}
                    className="rounded-lg bg-orange-500 px-5 py-2.5 font-semibold text-slate-950 disabled:opacity-40"
                >
                    {submit.isPending ? 'Submitting authenticated request…' : 'Launch conformational mapping'}
                </button>
            </div>
        </section>
    );
}
