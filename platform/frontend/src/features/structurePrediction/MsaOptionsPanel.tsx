import { ColabfoldMsaControls } from '../../components/ColabfoldMsaControls';
import { ModelDocumentationLinks } from '../../components/ModelDocumentationLinks';
import { MsaProviderReadiness } from '../../components/MsaProviderReadiness';
import { NeurosnapMsaControls } from '../../components/NeurosnapMsaControls';
import { MSA_POLICY, type ColabfoldMsaSettings, type NeurosnapMsaSettings, type SavedMsaProvider } from '../../lib/msaPolicy';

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
}: MsaOptionsPanelProps) {
    return (
        <div className="border border-[var(--border-primary)] rounded-lg overflow-hidden">
            <button
                onClick={() => setShowMsaOptions(!showMsaOptions)}
                className="w-full flex items-center justify-between p-3 bg-[var(--bg-tertiary)] hover:bg-[var(--bg-secondary)] transition-colors"
            >
                <div className="flex items-center gap-2">
                    <span className="text-sm font-medium text-[var(--text-primary)]">MSA Quality Options</span>
                    <span className="text-xs text-[var(--text-muted)]">(Advanced)</span>
                    <span className="text-xs text-[var(--text-muted)]">{msaCacheSummary}</span>
                </div>
                <span className="text-[var(--text-secondary)] text-sm">{showMsaOptions ? '▼' : '▶'}</span>
            </button>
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
                    {(msaProvider === 'colabfold_api' || msaProvider === 'auto') && <ColabfoldMsaControls value={colabfoldMsa} onChange={setColabfoldMsa} />}
                    {msaProvider === 'neurosnap_api' && <NeurosnapMsaControls value={neurosnapMsa} onChange={setNeurosnapMsa} />}
                    {(msaProvider === 'colabfold_api' || msaProvider === 'auto') && colabfoldEndpointConfigurable && (
                        <div className="grid grid-cols-1 md:grid-cols-3 gap-3 p-3 rounded-lg border border-cyan-500/30 bg-cyan-500/5">
                            <div>
                                <label className="text-xs text-[var(--text-secondary)] block mb-1">ColabFold API Host</label>
                                <input
                                    type="text"
                                    value={colabfoldApiHost}
                                    onChange={(e) => setColabfoldApiHost(e.target.value)}
                                    className="w-full bg-[var(--bg-primary)] border border-[var(--border-primary)] rounded px-2 py-1.5 text-[var(--text-primary)] text-sm"
                                />
                            </div>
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
                            <p className="md:col-span-3 text-xs text-cyan-200/80">Applies to single structure-prediction runs.</p>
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
