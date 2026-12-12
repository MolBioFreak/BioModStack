import { useRef } from 'react';
import { ColabfoldMsaControls } from '../../components/ColabfoldMsaControls';
import { ModelDocumentationLinks } from '../../components/ModelDocumentationLinks';
import { MsaProviderReadiness } from '../../components/MsaProviderReadiness';
import { NeurosnapMsaControls } from '../../components/NeurosnapMsaControls';
import { MSA_POLICY, type ColabfoldMsaSettings, type NeurosnapMsaSettings, type SavedMsaProvider } from '../../lib/msaPolicy';
import {
    clampColabfoldBatchSize,
    computePrefetchProgressPercent,
    DEFAULT_COLABFOLD_API_HOST,
    DEFAULT_COLABFOLD_BATCH_SIZE,
    formatPrefetchEta,
    MAX_COLABFOLD_BATCH_SIZE,
    type MsaPrefetchOperation,
} from '../../lib/msaPrefetchApi';
import type { MsaPrefetchControlState } from './types';

interface MsaOptionsPanelProps {
    showMsaOptions: boolean;
    setShowMsaOptions: (open: boolean) => void;
    msaCacheSummary: string;
    msaCacheLoading: boolean;
    msaCacheError: string | null;
    msaCacheReady: boolean;
    msaProvider: SavedMsaProvider;
    onSelectMsaProvider: (provider: SavedMsaProvider) => void;
    colabfoldMsa: ColabfoldMsaSettings;
    setColabfoldMsa: (v: ColabfoldMsaSettings) => void;
    neurosnapMsa: NeurosnapMsaSettings;
    setNeurosnapMsa: (v: NeurosnapMsaSettings) => void;
    colabfoldEndpointConfigurable: boolean;
    colabfoldApiHost: string;
    setColabfoldApiHost: (v: string) => void;
    colabfoldBatchSize?: number;
    setColabfoldBatchSize?: (v: number) => void;
    colabfoldApiMinInterval: number;
    setColabfoldApiMinInterval: (v: number) => void;
    colabfoldApiPollInterval: number;
    setColabfoldApiPollInterval: (v: number) => void;
    msaCacheOnly: boolean;
    setMsaCacheOnly: (v: boolean) => void;
    msaForceRefresh: boolean;
    setMsaForceRefresh: (v: boolean) => void;
    msaAllowEmptyFallback: boolean;
    setMsaAllowEmptyFallback: (v: boolean) => void;
    msaPrefetchFirst?: boolean;
    setMsaPrefetchFirst?: (v: boolean) => void;
    hasBatchEntries?: boolean;
    msaPrefetch?: MsaPrefetchControlState;
}

function formatPrefetchOperationStatus(op: MsaPrefetchOperation): string {
    if (op.status === 'running') {
        const eta = formatPrefetchEta(op.eta_seconds);
        const batchPart = op.current_batch && op.total_batches ? ` · batch ${op.current_batch}/${op.total_batches}` : '';
        const ratePart = typeof op.rate_per_min === 'number' && Number.isFinite(op.rate_per_min) && op.rate_per_min > 0
            ? ` · ${op.rate_per_min.toFixed(1)}/min`
            : '';
        const etaPart = eta ? ` · ETA ${eta}` : '';
        return `Prefetching MSAs: ${op.completed}/${op.missing} (${op.cached}/${op.total_unique} cached)${batchPart}${ratePart}${etaPart}`;
    }
    if (op.status === 'completed') {
        const failedPart = op.failed > 0 ? `, ${op.failed} failed` : '';
        return `Prefetch complete: ${op.cached}/${op.total_unique} cached${failedPart}`;
    }
    if (op.status === 'cancelled') {
        return `Prefetch cancelled (${op.cached}/${op.total_unique} cached)`;
    }
    return `Prefetch failed: ${op.error || 'Unknown error'}`;
}

export function MsaOptionsPanel({
    showMsaOptions,
    setShowMsaOptions,
    msaCacheSummary,
    msaCacheLoading,
    msaCacheError,
    msaCacheReady,
    msaProvider,
    onSelectMsaProvider,
    colabfoldMsa,
    setColabfoldMsa,
    neurosnapMsa,
    setNeurosnapMsa,
    colabfoldEndpointConfigurable,
    colabfoldApiHost,
    setColabfoldApiHost,
    colabfoldBatchSize = DEFAULT_COLABFOLD_BATCH_SIZE,
    setColabfoldBatchSize,
    colabfoldApiMinInterval,
    setColabfoldApiMinInterval,
    colabfoldApiPollInterval,
    setColabfoldApiPollInterval,
    msaCacheOnly,
    setMsaCacheOnly,
    msaForceRefresh,
    setMsaForceRefresh,
    msaAllowEmptyFallback,
    setMsaAllowEmptyFallback,
    msaPrefetchFirst = false,
    setMsaPrefetchFirst,
    hasBatchEntries = false,
    msaPrefetch,
}: MsaOptionsPanelProps) {
    const a3mFileInputRef = useRef<HTMLInputElement | null>(null);
    const isColabfoldProvider = msaProvider === 'colabfold_api' || msaProvider === 'auto';
    const trimmedHost = colabfoldApiHost.trim();
    const hasCustomHost = Boolean(trimmedHost) && trimmedHost !== DEFAULT_COLABFOLD_API_HOST;
    const showTimingInputs = colabfoldEndpointConfigurable || hasCustomHost;

    const prefetchOp = msaPrefetch?.operation ?? null;
    const prefetchRunning = prefetchOp?.status === 'running';
    const prefetchPct = prefetchOp ? computePrefetchProgressPercent(prefetchOp) : 0;

    const prefetchReadout = msaPrefetch
        ? msaPrefetch.inspectLoading
            ? 'Checking MSA cache...'
            : msaPrefetch.inspect
                ? `${msaPrefetch.inspect.cached} / ${msaPrefetch.inspect.total_unique} cached, ${msaPrefetch.inspect.missing} missing`
                : msaPrefetch.uniqueSequenceCount > 0
                    ? `${msaPrefetch.uniqueSequenceCount} unique ${msaPrefetch.uniqueSequenceCount === 1 ? 'sequence' : 'sequences'}`
                    : 'No protein sequences yet'
        : null;

    const canStartPrefetch = Boolean(
        msaPrefetch
        && msaProvider !== 'local'
        && msaPrefetch.uniqueSequenceCount > 0
        && !msaPrefetch.starting
        && !prefetchRunning,
    );

    const batchSizeHint = msaPrefetch?.inspect?.max_batch_size
        ? `Recommended ${msaPrefetch.inspect.recommended_batch_size} · max ${msaPrefetch.inspect.max_batch_size}`
        : hasCustomHost
            ? `Up to ${MAX_COLABFOLD_BATCH_SIZE} for custom server`
            : `Default ${DEFAULT_COLABFOLD_BATCH_SIZE} public · up to ${MAX_COLABFOLD_BATCH_SIZE} custom GCP`;

    return (
        <div className="border border-[var(--border-primary)] rounded-lg overflow-hidden">
            <button
                type="button"
                onClick={() => setShowMsaOptions(!showMsaOptions)}
                className="w-full flex items-center justify-between p-3 bg-[var(--bg-tertiary)] hover:bg-[var(--bg-secondary)] transition-colors"
            >
                <div className="flex items-center gap-2">
                    <span className="text-sm font-medium text-[var(--text-primary)]">MSA Quality Options</span>
                    <span className="text-xs text-[var(--text-muted)]">(Advanced)</span>
                    <span className="text-xs text-[var(--text-muted)]">
                        {msaPrefetch?.inspect
                            ? `${msaPrefetch.inspect.cached}/${msaPrefetch.inspect.total_unique} cached`
                            : msaCacheSummary}
                    </span>
                </div>
                <span className="text-[var(--text-secondary)] text-sm">{showMsaOptions ? '▼' : '▶'}</span>
            </button>

            {!showMsaOptions && hasBatchEntries && msaPrefetch && (
                <div className="border-t border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 space-y-2 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2">
                            <span className="text-[var(--text-secondary)]">{prefetchReadout}</span>
                            {prefetchRunning ? (
                                <button
                                    type="button"
                                    onClick={msaPrefetch.onCancelPrefetch}
                                    disabled={msaPrefetch.cancelling}
                                    className="px-2 py-1 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] hover:bg-[var(--bg-primary)] text-[var(--text-primary)] disabled:opacity-50"
                                >
                                    {msaPrefetch.cancelling ? 'Cancelling...' : 'Cancel'}
                                </button>
                            ) : (
                                <button
                                    type="button"
                                    onClick={msaPrefetch.onStartPrefetch}
                                    disabled={!canStartPrefetch}
                                    className="px-2.5 py-1 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] hover:bg-[var(--bg-primary)] text-[var(--text-primary)] disabled:opacity-50"
                                >
                                    {msaPrefetch.starting ? 'Starting...' : 'Prefetch MSAs (no GPU)'}
                                </button>
                            )}
                        </div>
                        {setMsaPrefetchFirst && (
                            <label className="flex items-center gap-1.5 text-[var(--text-secondary)] cursor-pointer">
                                <input
                                    type="checkbox"
                                    checked={msaPrefetchFirst}
                                    onChange={(e) => setMsaPrefetchFirst(e.target.checked)}
                                    className="w-3.5 h-3.5 rounded bg-[var(--bg-primary)] border-[var(--border-primary)]"
                                />
                                <span>Hold GPU launch until MSAs cached</span>
                            </label>
                        )}
                    </div>
                    {prefetchOp && (
                        <div className="space-y-1">
                            {prefetchRunning && (
                                <div className="h-1.5 w-full rounded bg-[var(--bg-primary)] overflow-hidden">
                                    <div
                                        className="h-full bg-sky-500/80 transition-all"
                                        style={{ width: `${prefetchPct}%` }}
                                    />
                                </div>
                            )}
                            <p className="text-[var(--text-muted)]">{formatPrefetchOperationStatus(prefetchOp)}</p>
                        </div>
                    )}
                    {msaPrefetch.error && <p role="alert" className="text-[var(--error)]">{msaPrefetch.error}</p>}
                </div>
            )}

            {showMsaOptions && (
                <div className="p-4 space-y-4 bg-[var(--bg-secondary)]">
                    <div className="grid grid-cols-1 md:grid-cols-4 gap-3 pb-2 border-b border-[var(--border-primary)]">
                        <div className="md:col-span-2">
                            <label className="text-xs text-[var(--text-secondary)] block mb-1">MSA Provider</label>
                            <select
                                value={msaProvider}
                                onChange={(e) => onSelectMsaProvider(e.target.value as SavedMsaProvider)}
                                className="w-full bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                            >
                                {msaProvider === 'local' && <option value="local" disabled>Local search disabled — re-preview with API</option>}
                                <option value="auto">Auto → ColabFold API</option>
                                <option value="neurosnap_api">Neurosnap API — external keyed service</option>
                                <option value="colabfold_api">{MSA_POLICY.label}</option>
                            </select>
                        </div>
                        <div className="md:col-span-2 text-xs text-[var(--text-muted)] flex items-end" title={MSA_POLICY.disclosure}>
                            {msaProvider === 'local' ? MSA_POLICY.local_disabled : 'External API search; sequences leave BMS.'}
                        </div>
                    </div>

                    <ModelDocumentationLinks
                        topics={msaProvider === 'neurosnap_api' ? ['neurosnap'] : msaProvider === 'colabfold_api' ? ['colabfold'] : ['colabfold', 'neurosnap']}
                        title="MSA provider docs"
                        compact
                    />
                    <MsaProviderReadiness provider={msaProvider} />
                    {isColabfoldProvider && <ColabfoldMsaControls value={colabfoldMsa} onChange={setColabfoldMsa} />}
                    {msaProvider === 'neurosnap_api' && <NeurosnapMsaControls value={neurosnapMsa} onChange={setNeurosnapMsa} />}

                    {isColabfoldProvider && (
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-3 p-3 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-tertiary)]">
                            <div>
                                <label className="text-xs text-[var(--text-secondary)] block mb-1">ColabFold / GCP MSA Server URL</label>
                                <input
                                    type="text"
                                    aria-label="ColabFold API Host"
                                    value={colabfoldApiHost}
                                    onChange={(e) => setColabfoldApiHost(e.target.value)}
                                    placeholder={DEFAULT_COLABFOLD_API_HOST}
                                    className="w-full bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                                />
                            </div>
                            <div>
                                <label className="text-xs text-[var(--text-secondary)] block mb-1">MSA Batch Size</label>
                                <input
                                    type="number"
                                    aria-label="MSA Batch Size"
                                    min={1}
                                    max={MAX_COLABFOLD_BATCH_SIZE}
                                    step={1}
                                    value={colabfoldBatchSize}
                                    onChange={(e) => setColabfoldBatchSize?.(clampColabfoldBatchSize(e.target.value, DEFAULT_COLABFOLD_BATCH_SIZE))}
                                    className="w-full bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                                />
                                <p className="mt-1 text-[11px] text-[var(--text-muted)]">{batchSizeHint}</p>
                            </div>
                            {showTimingInputs && (
                                <>
                                    <div>
                                        <label className="text-xs text-[var(--text-secondary)] block mb-1">Min Submit Interval (s)</label>
                                        <input
                                            type="number"
                                            min={0}
                                            step={1}
                                            value={colabfoldApiMinInterval}
                                            onChange={(e) => setColabfoldApiMinInterval(Math.max(0, parseInt(e.target.value) || 0))}
                                            className="w-full bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                                        />
                                    </div>
                                    <div>
                                        <label className="text-xs text-[var(--text-secondary)] block mb-1">Poll Interval (s)</label>
                                        <input
                                            type="number"
                                            min={1}
                                            step={1}
                                            value={colabfoldApiPollInterval}
                                            onChange={(e) => setColabfoldApiPollInterval(Math.max(1, parseInt(e.target.value) || 6))}
                                            className="w-full bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                                        />
                                    </div>
                                </>
                            )}
                        </div>
                    )}

                    {(msaPrefetch || setMsaPrefetchFirst) && (
                        <div className="p-3 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-tertiary)] space-y-3">
                            {msaPrefetch && (
                                <>
                                    <div className="flex flex-wrap items-center justify-between gap-2">
                                        <div>
                                            <div className="text-xs font-medium text-[var(--text-primary)]">Pre-GPU MSA Prefetch</div>
                                            <div className="text-xs text-[var(--text-muted)]">{prefetchReadout}</div>
                                        </div>
                                        <div className="flex items-center gap-2">
                                            <button
                                                type="button"
                                                onClick={msaPrefetch.onStartPrefetch}
                                                disabled={!canStartPrefetch}
                                                className="px-3 py-1.5 rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] hover:bg-[var(--bg-primary)] text-[var(--text-primary)] text-xs font-medium disabled:opacity-50"
                                            >
                                                {msaPrefetch.starting ? 'Starting...' : 'Prefetch MSAs (no GPU)'}
                                            </button>
                                            {prefetchRunning && (
                                                <button
                                                    type="button"
                                                    onClick={msaPrefetch.onCancelPrefetch}
                                                    disabled={msaPrefetch.cancelling}
                                                    className="px-2.5 py-1.5 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] hover:bg-[var(--bg-secondary)] text-[var(--text-primary)] text-xs disabled:opacity-50"
                                                >
                                                    {msaPrefetch.cancelling ? 'Cancelling...' : 'Cancel'}
                                                </button>
                                            )}
                                        </div>
                                    </div>

                                    {prefetchOp && (
                                        <div className="space-y-1.5">
                                            <div className="h-1.5 w-full rounded bg-[var(--bg-primary)] overflow-hidden">
                                                <div
                                                    className={`h-full transition-all ${prefetchOp.status === 'completed' ? 'bg-emerald-500/80' : prefetchOp.status === 'failed' ? 'bg-red-500/80' : 'bg-sky-500/80'}`}
                                                    style={{ width: `${prefetchPct}%` }}
                                                />
                                            </div>
                                            <p className="text-xs text-[var(--text-secondary)]">{formatPrefetchOperationStatus(prefetchOp)}</p>
                                        </div>
                                    )}

                                    {msaPrefetch.inspectError && (
                                        <p className="text-xs text-[var(--error)]">{msaPrefetch.inspectError}</p>
                                    )}
                                    {msaPrefetch.error && (
                                        <p role="alert" className="text-xs text-[var(--error)]">{msaPrefetch.error}</p>
                                    )}
                                </>
                            )}

                            {setMsaPrefetchFirst && (
                                <label className="flex items-center gap-2.5 cursor-pointer text-xs text-[var(--text-primary)]">
                                    <input
                                        type="checkbox"
                                        checked={msaPrefetchFirst}
                                        onChange={(e) => setMsaPrefetchFirst(e.target.checked)}
                                        className="w-4 h-4 rounded bg-[var(--bg-primary)] border-[var(--border-primary)]"
                                    />
                                    <span>
                                        <span className="font-medium">Hold GPU launch until MSAs cached</span>
                                        <span className="block text-[var(--text-muted)]">Warm missing MSAs before allocating a GPU.</span>
                                    </span>
                                </label>
                            )}

                            {msaPrefetch && (
                                <div className="pt-2 border-t border-[var(--border-primary)] flex flex-wrap items-center justify-between gap-2 text-xs">
                                    <div className="flex items-center gap-2">
                                        <input
                                            ref={a3mFileInputRef}
                                            type="file"
                                            accept=".a3m,.a3m.txt,.txt"
                                            multiple
                                            aria-label="Import .a3m files into cache"
                                            className="hidden"
                                            onChange={(e) => {
                                                if (e.target.files && e.target.files.length > 0) {
                                                    msaPrefetch.onImportA3mFiles(e.target.files);
                                                }
                                                e.target.value = '';
                                            }}
                                        />
                                        <button
                                            type="button"
                                            disabled={msaPrefetch.importingA3m || msaProvider === 'local'}
                                            onClick={() => a3mFileInputRef.current?.click()}
                                            className="px-2.5 py-1 rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] hover:bg-[var(--bg-primary)] text-[var(--text-primary)] disabled:opacity-50"
                                        >
                                            {msaPrefetch.importingA3m ? 'Importing .a3m...' : 'Import .a3m files into cache'}
                                        </button>
                                    </div>
                                    <div className="text-[var(--text-muted)]">
                                        {msaPrefetch.importA3mError ? (
                                            <span role="alert" className="text-[var(--error)]">{msaPrefetch.importA3mError}</span>
                                        ) : msaPrefetch.importA3mResult ? (
                                            <span role="status" className="text-[var(--text-secondary)]">
                                                Imported {msaPrefetch.importA3mResult.imported}, already cached {msaPrefetch.importA3mResult.already_cached}
                                                {msaPrefetch.importA3mResult.errors.length > 0
                                                    ? ` (${msaPrefetch.importA3mResult.errors.length} error${msaPrefetch.importA3mResult.errors.length === 1 ? '' : 's'}: ${msaPrefetch.importA3mResult.errors[0]})`
                                                    : ''}
                                            </span>
                                        ) : (
                                            <span>Load precomputed .a3m outputs into the local MSA cache.</span>
                                        )}
                                    </div>
                                </div>
                            )}
                        </div>
                    )}

                    <div className="p-3 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-tertiary)]">
                        {msaCacheLoading ? (
                            <p className="text-xs text-[var(--text-muted)]">Checking native provider cache...</p>
                        ) : msaCacheError ? (
                            <p className="text-xs text-[var(--error)]">{msaCacheError}</p>
                        ) : msaCacheReady ? (
                            <p className="text-sm text-[var(--text-primary)] font-medium">Native request cache replay verified.</p>
                        ) : (
                            <p className="text-xs text-[var(--text-muted)]">{msaCacheSummary}. Launch preparation remains authoritative.</p>
                        )}
                    </div>
                    <label className="flex items-center gap-3 p-3 bg-emerald-500/10 border border-emerald-500/30 rounded-lg cursor-pointer hover:bg-emerald-500/20 transition-colors">
                        <input
                            type="checkbox"
                            checked={msaCacheOnly}
                            onChange={(e) => {
                                const enabled = e.target.checked;
                                setMsaCacheOnly(enabled);
                                if (enabled) setMsaForceRefresh(false);
                            }}
                            className="w-4 h-4 rounded bg-[var(--bg-primary)] border-emerald-500 text-emerald-400 focus:ring-emerald-500 disabled:opacity-50"
                        />
                        <div>
                            <span className="text-emerald-300 font-medium">Use Existing Cache Only</span>
                            <p className="text-xs text-emerald-200">Require cached MSA (fails on cache miss).</p>
                        </div>
                    </label>
                    <label className="flex items-center gap-3 p-3 bg-[var(--error)]/10 border border-[var(--error)]/30 rounded-lg cursor-pointer hover:bg-[var(--error)]/20 transition-colors">
                        <input
                            type="checkbox"
                            checked={msaForceRefresh}
                            onChange={(e) => {
                                const enabled = e.target.checked;
                                setMsaForceRefresh(enabled);
                                if (enabled) setMsaCacheOnly(false);
                            }}
                            className="w-4 h-4 rounded bg-[var(--bg-primary)] border-[var(--error)] text-[var(--error)] focus:ring-[var(--error)]"
                        />
                        <div>
                            <span className="text-[var(--error)] font-medium">Regenerate MSA (Purge Cache)</span>
                            <p className="text-xs text-[var(--error)]/70">Ignore cache and run a fresh MSA search.</p>
                        </div>
                    </label>
                    <label className="flex items-center gap-3 p-3 bg-amber-500/10 border border-amber-500/30 rounded-lg cursor-pointer hover:bg-amber-500/20 transition-colors">
                        <input
                            type="checkbox"
                            disabled={!msaAllowEmptyFallback}
                            title="MSA failure fallback is disabled; choose an explicit model-supported no-MSA mode instead."
                            checked={msaAllowEmptyFallback}
                            onChange={(e) => setMsaAllowEmptyFallback(e.target.checked)}
                            className="w-4 h-4 rounded bg-[var(--bg-primary)] border-amber-500 text-amber-400 focus:ring-amber-500"
                        />
                        <div>
                            <span className="text-amber-300 font-medium">Allow Empty MSA Fallback</span>
                            <p className="text-xs text-amber-200">Continue with empty MSA if chain search fails.</p>
                        </div>
                    </label>
                </div>
            )}
        </div>
    );
}
