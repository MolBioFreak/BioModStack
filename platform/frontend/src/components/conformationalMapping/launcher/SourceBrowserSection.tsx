import { cmApiError, type CmSourceKind } from '../conformationalMappingApi';
import { artifactLabel, runIdentity, runLabel, sourceCardAuthority, sourceLabel } from './helpers';
import { cardClass, inputClass, SOURCE_KINDS, SOURCE_TABS } from './types';
import type { useConformationalMappingController } from './useConformationalMappingController';

type Controller = ReturnType<typeof useConformationalMappingController>;

interface SourceBrowserSectionProps {
    controller: Controller;
}

export function SourceBrowserSection({ controller }: SourceBrowserSectionProps) {
    const {
        form, update, activeSourceTab, sourceKind, setSourceKind, sourceFile, setSourceFile,
        sourceTargetId, setSourceTargetId, sourceState, setSourceState, transferKind, setTransferKind,
        sourceTestCases, setSourceTestCases, snapshotEditor, setSnapshotEditor, pastedSequence, setPastedSequence,
        rcsbQuery, setRcsbQuery, rcsbSearchResults, selectedRcsbEntry, rcsbModelId, setRcsbModelId,
        rcsbSampleId, setRcsbSampleId, rcsbChainId, setRcsbChainId, rcsbEntityId, setRcsbEntityId,
        setInspectedSourceId, sourceSearch, setSourceSearch, sourceFilter, setSourceFilter,
        sourceCursors, setSourceCursors, sources, reusableRuns, inspectedSource, tabSources,
        selectSource, register, registerRunArtifactMutation, searchRcsbMutation, registerRcsbSelectionMutation,
        selectRcsbEntry, registerSnapshotEditor, registerPastedSequence, uploadSourceKinds, sourceAccept,
        selectSourceTab, handleSourceTabKeyDown, rcsbSelectionReady, rcsbSelectionSummary,
        isBioEmu2Propagation, requiresComplexSnapshotOnly, sourceNotice, isSourceSelected,
    } = controller;

    return (
        <>
            <section className={cardClass} aria-labelledby="cm-source-browser-heading">
                <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                        <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-orange-300">3</p>
                        <h3 id="cm-source-browser-heading" className="mt-1 font-semibold text-white">Source browser</h3>
                        <p className="mt-1 text-xs text-slate-500">Choose an immutable input</p>
                    </div>
                    <span className="text-xs text-slate-500">{sources.data?.sources.length || 0} on this page</span>
                </div>
                <div className="mt-4 flex flex-wrap gap-2" role="tablist" aria-label="CM input sources">
                    {SOURCE_TABS.map((tab, index) => (
                        <button
                            key={tab.value}
                            id={`cm-source-tab-${tab.value}`}
                            aria-controls={`cm-source-panel-${tab.value}`}
                            type="button"
                            role="tab"
                            aria-selected={activeSourceTab === tab.value}
                            tabIndex={activeSourceTab === tab.value ? 0 : -1}
                            onClick={() => selectSourceTab(tab.value)}
                            onKeyDown={(event) => handleSourceTabKeyDown(event, index)}
                            className={`rounded-lg border px-3 py-2 text-xs font-medium ${activeSourceTab === tab.value ? 'border-orange-400/60 bg-orange-500/10 text-orange-100' : 'border-slate-800 text-slate-400'}`}
                        >
                            {tab.label}
                        </button>
                    ))}
                </div>
                {activeSourceTab === 'upload' && (
                    <div id="cm-source-panel-upload" role="tabpanel" aria-labelledby="cm-source-tab-upload" className="mt-4 space-y-4">
                        <div className="grid gap-3 sm:grid-cols-2">
                            <label className="space-y-1 text-xs text-slate-400">
                                Source type
                                <select value={sourceKind} onChange={(event) => setSourceKind(event.target.value as CmSourceKind)} className={inputClass}>
                                    {uploadSourceKinds.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                                </select>
                            </label>
                            <label className="space-y-1 text-xs text-slate-400">
                                Local file
                                <input
                                    type="file"
                                    accept={sourceAccept}
                                    onChange={(event) => {
                                        const file = event.target.files?.[0] || null;
                                        setSourceFile(file);
                                        if (file && form.backend === 'external_import' && sourceKind === 'structure_upload') update('importIds', []);
                                    }}
                                    className={inputClass}
                                />
                            </label>
                            <label className="space-y-1 text-xs text-slate-400">
                                {sourceKind === 'protein_sequence' ? 'Target ID' : 'Optional source label'}
                                <input value={sourceTargetId} onChange={(event) => setSourceTargetId(event.target.value)} className={inputClass} />
                            </label>
                            <button
                                type="button"
                                disabled={!sourceFile || register.isPending}
                                onClick={() => sourceFile && register.mutate({ file: sourceFile, kind: sourceKind })}
                                className="self-end rounded-lg bg-orange-500 px-4 py-2 text-sm font-semibold text-slate-950 disabled:opacity-40"
                            >
                                Register
                            </button>
                        </div>
                        {sourceKind === 'structure_upload' && (
                            <label className="block max-w-sm space-y-1 text-xs text-slate-400">
                                Reference state label
                                <input value={sourceState} onChange={(event) => setSourceState(event.target.value)} className={inputClass} />
                            </label>
                        )}
                        {sourceKind === 'confornets_state' && (
                            <div className="grid max-w-2xl gap-3 sm:grid-cols-2">
                                <label className="space-y-1 text-xs text-slate-400">
                                    Transfer-state kind
                                    <select value={transferKind} onChange={(event) => setTransferKind(event.target.value as typeof transferKind)} className={inputClass}>
                                        <option value="confornet_state">ConforNet state</option>
                                        <option value="mse_state">MSE state</option>
                                    </select>
                                </label>
                                <label className="space-y-1 text-xs text-slate-400">
                                    Source test cases
                                    <input value={sourceTestCases} onChange={(event) => setSourceTestCases(event.target.value)} className={inputClass} />
                                </label>
                            </div>
                        )}
                        {sourceKind === 'protein_sequence' && (
                            <section className="rounded-xl border border-sky-500/25 bg-sky-500/5 p-3" aria-label="Paste protein sequence">
                                <div className="flex items-center justify-between gap-2">
                                    <h4 className="text-sm font-medium text-sky-100">Paste protein sequence</h4>
                                    <span className="text-xs text-slate-500">{pastedSequence.replace(/\s+/g, '').length.toLocaleString()} residues</span>
                                </div>
                                <textarea value={pastedSequence} onChange={(event) => setPastedSequence(event.target.value)} rows={5} spellCheck={false} className={`${inputClass} mt-3 font-mono text-xs`} placeholder="MQIFVKTLTGKTITLEVEPSDTIENVKAKIQDKEGIPPDQQRLIFAGKQLEDGRTLSDYNIQKESTLHLVLRLRGG" />
                                <button type="button" disabled={!pastedSequence.trim() || register.isPending} onClick={registerPastedSequence} className="mt-3 rounded-lg border border-sky-400/40 px-3 py-2 text-sm text-sky-100 disabled:opacity-40">Register and select sequence</button>
                            </section>
                        )}
                        {sourceKind === 'complex_snapshot' && (
                            <details className="rounded-xl border border-slate-800 bg-slate-950/40 p-3">
                                <summary className="cursor-pointer text-sm font-medium text-slate-300">Complete-complex snapshot editor</summary>
                                <textarea value={snapshotEditor} onChange={(event) => setSnapshotEditor(event.target.value)} rows={8} spellCheck={false} className={`${inputClass} mt-3 font-mono text-xs`} placeholder='{"schema_name":"cm_complex_snapshot",...}' />
                                <button type="button" disabled={!snapshotEditor.trim() || register.isPending} onClick={registerSnapshotEditor} className="mt-3 rounded-lg border border-orange-400/40 px-3 py-2 text-sm text-orange-200 disabled:opacity-40">Validate and register snapshot</button>
                            </details>
                        )}
                    </div>
                )}
                {activeSourceTab === 'runs' && (
                    <div id="cm-source-panel-runs" role="tabpanel" aria-labelledby="cm-source-tab-runs" className="mt-4 space-y-3">
                        <div className="rounded-xl border border-sky-500/20 bg-sky-500/5 p-3 text-xs leading-5 text-sky-100">
                            Completed artifacts remain discoverable here, but they become CM input authority only after you explicitly register one artifact.
                        </div>
                        {requiresComplexSnapshotOnly && (
                            <div role="status" data-cm-source-compatibility-notice="true" className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-xs leading-5 text-amber-100">
                                Complex-snapshot ensemble runs (including BioEmu2 equilibrium) require a registered complete-complex snapshot JSON from Upload or Cached. Prior run mmCIF artifacts cannot be selected as a complex snapshot; switch BioEmu2 to Time-lagged propagation to use a prior mmCIF as starting conformation (x0), or use Immutable import.
                            </div>
                        )}
                        <label className="block max-w-sm space-y-1 text-xs text-slate-400">
                            Upload source type
                            <select aria-label="CM upload source type" value={sourceKind} onChange={(event) => setSourceKind(event.target.value as CmSourceKind)} className={inputClass}>
                                {uploadSourceKinds.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}
                            </select>
                        </label>
                        {reusableRuns.isLoading && <p className="text-sm text-slate-500">Loading your completed runs…</p>}
                        {reusableRuns.isError && <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">{cmApiError(reusableRuns.error, 'Unable to load your completed runs.')}</div>}
                        {!reusableRuns.isLoading && !reusableRuns.isError && !reusableRuns.data?.length && (
                            <div className="rounded-xl border border-dashed border-slate-800 p-6 text-center text-sm text-slate-500">No completed reusable runs are available.</div>
                        )}
                        {reusableRuns.data?.map((run) => (
                            <article key={runIdentity(run)} className="rounded-xl border border-slate-800 bg-slate-950/30 p-3">
                                <div className="flex flex-wrap items-start justify-between gap-2">
                                    <div>
                                        <h4 className="text-sm font-medium text-white">{runLabel(run)}</h4>
                                        <p className="mt-1 text-xs text-slate-500">{run.workflow} · {run.status}{run.completed_at ? ` · completed ${run.completed_at}` : ''}</p>
                                    </div>
                                    <span className="font-mono text-[11px] text-slate-600">{runIdentity(run)}</span>
                                </div>
                                <div className="mt-3 space-y-2">
                                    {run.artifacts.map((artifact) => (
                                        <div key={artifact.artifact_id} className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-slate-800 p-3">
                                            <div className="min-w-0">
                                                <div className="truncate text-sm text-slate-200">{artifactLabel(artifact)}</div>
                                                <div className="mt-1 text-[11px] leading-5 text-slate-500">
                                                    {artifact.format} · {artifact.sha256} · model {artifact.model_id || '—'} · sample {artifact.sample_id || '—'} · chain {(artifact.chain_ids || []).join(', ') || '—'} · entity {(artifact.entity_ids || []).join(', ') || '—'}
                                                </div>
                                            </div>
                                            <button
                                                type="button"
                                                disabled={requiresComplexSnapshotOnly || registerRunArtifactMutation.isPending || artifact.available === false}
                                                title={requiresComplexSnapshotOnly ? 'Complex-snapshot runs require a complete-complex snapshot JSON rather than an mmCIF artifact.' : undefined}
                                                onClick={() => registerRunArtifactMutation.mutate({ run, artifact })}
                                                className="shrink-0 rounded-lg border border-sky-400/40 px-3 py-2 text-xs text-sky-100 disabled:opacity-40"
                                            >
                                                {requiresComplexSnapshotOnly
                                                    ? 'Requires complex snapshot'
                                                    : isBioEmu2Propagation
                                                        ? `Use as x0: ${artifactLabel(artifact)}`
                                                        : `Use ${artifactLabel(artifact)}`}
                                            </button>
                                        </div>
                                    ))}
                                </div>
                            </article>
                        ))}
                    </div>
                )}
                {activeSourceTab === 'rcsb' && (
                    <div id="cm-source-panel-rcsb" role="tabpanel" aria-labelledby="cm-source-tab-rcsb" className="mt-4 rounded-xl border border-violet-500/25 bg-violet-500/5 p-3">
                        <h4 className="text-sm font-medium text-violet-100">RCSB PDB tie-in</h4>
                        <p className="mt-1 text-xs text-slate-400">Search the RCSB catalogue, inspect entry metadata, select the exact model/sample/chain/entity context, then register the immutable mmCIF.</p>
                        {requiresComplexSnapshotOnly && (
                            <p role="status" data-cm-source-compatibility-notice="true" className="mt-2 rounded-lg border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs leading-5 text-amber-100">
                                Registering an RCSB mmCIF adds a structure source for BioEmu2 propagation (x0), ConforNets MSE reference, or Immutable import — it does not select a complete-complex snapshot for equilibrium runs.
                            </p>
                        )}
                        <div className="mt-3 flex max-w-xl gap-2">
                            <input
                                aria-label="RCSB accession or keyword"
                                value={rcsbQuery}
                                onChange={(event) => setRcsbQuery(event.target.value)}
                                onKeyDown={(event) => { if (event.key === 'Enter') searchRcsbMutation.mutate(); }}
                                placeholder="4HHB or deoxyhaemoglobin"
                                className={inputClass}
                            />
                            <button
                                type="button"
                                disabled={searchRcsbMutation.isPending || rcsbQuery.trim().length < 2}
                                onClick={() => searchRcsbMutation.mutate()}
                                className="shrink-0 rounded-lg border border-violet-400/40 px-3 py-2 text-sm text-violet-100 disabled:opacity-40"
                            >
                                {searchRcsbMutation.isPending ? 'Searching…' : 'Search RCSB'}
                            </button>
                        </div>
                        {rcsbSearchResults && (
                            <div className="mt-4 space-y-2" aria-label="RCSB search results">
                                {rcsbSearchResults.results.length ? rcsbSearchResults.results.map((entry) => (
                                    <article key={entry.accession} className="rounded-xl border border-slate-800 bg-slate-950/30 p-3">
                                        <div className="flex flex-wrap items-start justify-between gap-3">
                                            <div>
                                                <h5 className="text-sm font-medium text-white">{entry.title}</h5>
                                                <p className="mt-1 text-xs text-slate-400">
                                                    {entry.accession} · {entry.method || 'method unavailable'} · resolution {entry.resolution ?? '—'} Å · {entry.organism || 'organism unavailable'} · released {entry.release_date || '—'}
                                                </p>
                                            </div>
                                            <button type="button" onClick={() => selectRcsbEntry(entry)} className="shrink-0 rounded-lg border border-violet-400/40 px-3 py-2 text-xs text-violet-100">Select {entry.accession}</button>
                                        </div>
                                    </article>
                                )) : <p className="text-sm text-slate-500">No RCSB entries matched this search.</p>}
                            </div>
                        )}
                        {selectedRcsbEntry && (
                            <div className="mt-4 rounded-xl border border-violet-400/30 bg-violet-500/5 p-3">
                                <div className="text-xs font-semibold text-violet-100">Selected entry: {selectedRcsbEntry.accession}</div>
                                <div className="mt-1 text-xs text-slate-400">{selectedRcsbEntry.title} · {selectedRcsbEntry.method || 'method unavailable'} · {selectedRcsbEntry.organism || 'organism unavailable'}</div>
                                <div className="mt-3 grid gap-3 sm:grid-cols-2">
                                    <label className="space-y-1 text-xs text-slate-400">Model<select aria-label="RCSB model" value={rcsbModelId} onChange={(event) => setRcsbModelId(event.target.value)} className={inputClass}><option value="">Select model…</option>{selectedRcsbEntry.models.map((model) => <option key={model.model_id} value={model.model_id}>{model.label || `Model ${model.model_id}`}</option>)}</select></label>
                                    <label className="space-y-1 text-xs text-slate-400">Sample<select aria-label="RCSB sample" value={rcsbSampleId} onChange={(event) => setRcsbSampleId(event.target.value)} className={inputClass}><option value="">Select sample…</option>{selectedRcsbEntry.samples.map((sample) => <option key={sample.sample_id} value={sample.sample_id}>{sample.label || sample.sample_id}</option>)}</select></label>
                                    <label className="space-y-1 text-xs text-slate-400">Chain<select aria-label="RCSB chain" value={rcsbChainId} onChange={(event) => setRcsbChainId(event.target.value)} className={inputClass}><option value="">Select chain…</option>{selectedRcsbEntry.chains.map((chain) => <option key={chain.chain_id} value={chain.chain_id}>{chain.label || chain.chain_id} · entity {chain.entity_id}</option>)}</select></label>
                                    <label className="space-y-1 text-xs text-slate-400">Entity<select aria-label="RCSB entity" value={rcsbEntityId} onChange={(event) => setRcsbEntityId(event.target.value)} className={inputClass}><option value="">Select entity…</option>{selectedRcsbEntry.entities.map((entity) => <option key={entity.entity_id} value={entity.entity_id}>{entity.label || entity.entity_id} · {entity.entity_type}</option>)}</select></label>
                                </div>
                                <div className="mt-3 flex flex-wrap items-center justify-between gap-3">
                                    <span className="text-xs text-slate-400">{rcsbSelectionSummary}</span>
                                    <button type="button" disabled={!rcsbSelectionReady || registerRcsbSelectionMutation.isPending} onClick={() => registerRcsbSelectionMutation.mutate()} className="rounded-lg border border-violet-400/40 px-3 py-2 text-sm text-violet-100 disabled:opacity-40">
                                        {registerRcsbSelectionMutation.isPending ? 'Registering…' : 'Register selected RCSB mmCIF'}
                                    </button>
                                </div>
                            </div>
                        )}
                        <div className="mt-4 space-y-2">
                            {tabSources.length ? tabSources.map((source) => (
                                <button key={source.source_id} type="button" onClick={() => selectSource(source)} aria-pressed={isSourceSelected(source)} className={`w-full rounded-xl border p-3 text-left ${isSourceSelected(source) ? 'border-orange-400/60 bg-orange-500/10' : 'border-slate-800 bg-slate-950/30'}`}>
                                    <span className="block text-sm font-medium text-white">{source.source_id}</span>
                                    <span className="mt-1 block text-[11px] text-slate-400">{sourceCardAuthority(source)}</span>
                                </button>
                            )) : <div className="rounded-lg border border-dashed border-violet-500/20 p-3 text-xs text-slate-500">No registered RCSB sources are available.</div>}
                        </div>
                    </div>
                )}
                {activeSourceTab === 'cached' && (
                    <div id="cm-source-panel-cached" role="tabpanel" aria-labelledby="cm-source-tab-cached" className="mt-4 space-y-2">
                        {tabSources.length ? tabSources.map((source) => (
                            <button key={source.source_id} type="button" onClick={() => selectSource(source)} aria-pressed={isSourceSelected(source)} className={`w-full rounded-xl border p-3 text-left ${isSourceSelected(source) ? 'border-orange-400/60 bg-orange-500/10' : 'border-slate-800 bg-slate-950/30'}`}>
                                <span className="block text-sm font-medium text-white">{source.source_id}</span>
                                <span className="mt-1 block text-[11px] text-slate-400">{sourceCardAuthority(source)}</span>
                            </button>
                        )) : <div className="rounded-xl border border-dashed border-slate-800 p-6 text-center text-sm text-slate-500">No compatible sources are available in this view.</div>}
                    </div>
                )}
                {sourceNotice && (
                    <div role="status" data-cm-source-notice="true" className="mt-4 rounded-xl border border-amber-500/30 bg-amber-500/10 p-3 text-xs text-amber-100">
                        {sourceNotice}
                    </div>
                )}
                {sources.isError && (
                    <div role="alert" className="mt-4 rounded-xl border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-200">
                        {cmApiError(sources.error, 'Unable to load the authenticated source registry.')}
                    </div>
                )}
            </section>
            <section className={cardClass}>
                <div className="mt-4 space-y-3" aria-label="Registered source inventory">
                    <label className="block text-xs">Search registered source IDs<input aria-label="Search registered source IDs" value={sourceSearch} onChange={(event) => { setSourceSearch(event.target.value); setSourceCursors([]); }} className={inputClass} /></label>
                    <label className="block text-xs">Inventory source kind<select aria-label="Inventory source kind" value={sourceFilter} onChange={(event) => { setSourceFilter(event.target.value as CmSourceKind | ''); setSourceCursors([]); }} className={inputClass}><option value="">All source kinds</option>{SOURCE_KINDS.map((kind) => <option key={kind.value} value={kind.value}>{kind.label}</option>)}<option value="confornets_checkpoint">Managed checkpoint</option></select></label>
                    <div className="flex gap-3">
                        <button type="button" disabled={!sourceCursors.length || sources.isFetching} onClick={() => setSourceCursors((current) => current.slice(0, -1))}>Previous sources</button>
                        <button type="button" disabled={!sources.data?.next_cursor || sources.isFetching} onClick={() => setSourceCursors((current) => [...current, sources.data!.next_cursor!])}>Next sources</button>
                    </div>
                    <details>
                        <summary className="cursor-pointer text-xs">Complete page inventory</summary>
                        <ul className="mt-2 space-y-2">
                            {sources.data?.sources.map((source) => (
                                <li key={source.source_id} className="text-xs">
                                    <span>{source.source_kind} · {sourceLabel(source)}</span>
                                    <button type="button" className="ml-2" onClick={() => setInspectedSourceId(source.source_id)}>Inspect {source.source_id}</button>
                                </li>
                            ))}
                        </ul>
                    </details>
                    {inspectedSource && (
                        <details open>
                            <summary className="text-xs">Exact source detail: {inspectedSource.source_id}</summary>
                            <pre className="max-h-64 overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify({ metadata: inspectedSource.metadata, authority_receipt: inspectedSource.authority_receipt }, null, 2)}</pre>
                        </details>
                    )}
                    <p className="text-xs text-slate-500">Selected sources remain available outside the current page and search. Use the native scientific selectors for checkpoints, configurations, references, and transfer states.</p>
                </div>
            </section>
        </>
    );
}
