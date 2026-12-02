import type {
    Primer as LibraryPrimer,
    PrimerQcResponse,
    PrimerTmOptionsResponse,
    PrimerTmSettings,
} from '../../../../lib/api';
import type { Primer } from '../../types';
import { PrimerThermoSection } from '../PrimerThermoSection';
import { inferSequenceTypeFromSequence, sequenceUnitLabel } from '../../utils/nucleotides';

export function PrimerQcTab({
    qcProfile,
    qcError,
    qcLoading,
    sequenceQc,
    primers,
    tmSettings,
}: {
    qcProfile: PrimerTmOptionsResponse['qc_profile'] | undefined;
    qcError: string | null;
    qcLoading: boolean;
    sequenceQc: PrimerQcResponse | null;
    primers: Primer[];
    tmSettings: PrimerTmSettings;
}) {
    return (
        <div className="space-y-3">
            <p className="text-xs text-slate-400">Exact-match screen on this construct only. Sites use a 12-base 3′ core (whole primer if shorter); mismatches and the wider genome are not searched. Dimer scores count paired bases, not binding energy; “3′” requires both ends paired. Hairpins search 3–12-base loops. Zero does not rule out secondary structure or mispriming.</p>
            {qcProfile && (
                <details className="text-xs text-slate-400">
                    <summary>Fixed QC profile: {qcProfile.version}</summary>
                    <p>Binding core {qcProfile.binding_core_bases} bases; hairpin stems ≥{qcProfile.hairpin_min_stem}, loops {qcProfile.hairpin_min_loop}–{qcProfile.hairpin_max_loop}. Complementarity warnings: {qcProfile.moderate_complement_bases} moderate, {qcProfile.strong_complement_bases} strong; both-3′ ends {qcProfile.three_prime_warning_bases}; hairpin stem {qcProfile.hairpin_warning_stem_bases}. These are fixed exact-match thresholds.</p>
                </details>
            )}
            {qcError && <div role="alert" className="text-sm text-red-300">Current QC unavailable: {qcError}</div>}
            {!qcProfile ? (
                <p role="status" className="text-sm text-amber-300">Primer QC is waiting for model settings from the server.</p>
            ) : qcLoading ? (
                <div className="rounded border border-slate-700 bg-slate-900/50 px-3 py-4 text-sm text-slate-400">
                    Calculating primer QC…
                </div>
            ) : (
                <>
                    <div className="space-y-2">
                        {!qcError && (sequenceQc?.primers || []).length === 0 ? (
                            <div className="rounded border border-dashed border-slate-700 bg-slate-900/40 px-3 py-4 text-xs text-slate-500">
                                Add primers to the construct to run QC.
                            </div>
                        ) : (sequenceQc?.primers || []).map((entry) => (
                            <div key={entry.id || entry.name || entry.qc.sequence} className="rounded-lg border border-slate-700 bg-slate-900/50 p-3">
                                <div className="flex items-center justify-between gap-3">
                                    <div>
                                        <div className="font-medium text-slate-100">{entry.name || 'Primer'}</div>
                                        <div className="mt-1 text-xs text-slate-500">
                                            self {entry.qc.max_self_complement ?? 'unavailable'} • 3′ self {entry.qc.three_prime_self_complement ?? 'unavailable'} • hairpin {entry.qc.max_hairpin_stem ?? 'unavailable'}
                                            {entry.qc.binding_site_count != null ? ` • sites ${entry.qc.binding_site_count}` : ''}
                                        </div>
                                    </div>
                                    <div className="text-xs text-slate-400">
                                        off-target {entry.qc.off_target_site_count ?? 'unknown (intended site unverified)'}
                                    </div>
                                </div>
                                <div className="mt-2 font-mono text-xs text-slate-300 break-all">{entry.qc.sequence}</div>
                                {entry.qc.warnings.length > 0 && (
                                    <div className="mt-2 rounded border border-amber-800/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                                        {entry.qc.warnings.join(' • ')}
                                    </div>
                                )}
                            </div>
                        ))}
                    </div>

                    {(sequenceQc?.pairwise || []).length > 0 && (
                        <div className="rounded-lg border border-slate-700 bg-slate-900/50 p-3">
                            <div className="font-medium text-slate-200">Pairwise Dimer Review</div>
                            <div className="mt-3 space-y-2">
                                {sequenceQc?.pairwise.map((pair, index) => (
                                    <div key={`${pair.left_id || pair.left_name}:${pair.right_id || pair.right_name}:${index}`} className="rounded border border-slate-800 bg-slate-950/70 px-3 py-2">
                                        <div className="text-sm text-slate-200">
                                            {(pair.left_name || 'Primer A')} × {(pair.right_name || 'Primer B')}
                                        </div>
                                        <div className="mt-1 text-xs text-slate-500">
                                            heterodimer {pair.heterodimer_complement ?? 'unavailable'} • 3′ heterodimer {pair.three_prime_heterodimer ?? 'unavailable'}
                                        </div>
                                        {pair.warnings.length > 0 && (
                                            <div className="mt-2 text-xs text-amber-300">{pair.warnings.join(' • ')}</div>
                                        )}
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}
                </>
            )}
            <PrimerThermoSection primers={primers} tmSettings={tmSettings} />
        </div>
    );
}

export function PrimerLibraryTab({
    librarySearch,
    showFavoritesOnly,
    libraryLoading,
    libraryPrimers,
    libraryHasMore,
    onSearchChange,
    onToggleFavoritesFilter,
    onAddLibraryPrimer,
    onToggleFavorite,
    onDeleteFromLibrary,
    onLoadMore,
}: {
    librarySearch: string;
    showFavoritesOnly: boolean;
    libraryLoading: boolean;
    libraryPrimers: LibraryPrimer[];
    libraryHasMore: boolean;
    onSearchChange: (value: string) => void;
    onToggleFavoritesFilter: () => void;
    onAddLibraryPrimer: (primer: LibraryPrimer) => void;
    onToggleFavorite: (primerId: string) => void;
    onDeleteFromLibrary: (primerId: string) => void;
    onLoadMore: () => void;
}) {
    return (
        <div className="space-y-3">
            <div className="flex gap-2">
                <input
                    type="text"
                    value={librarySearch}
                    onChange={(event) => onSearchChange(event.target.value)}
                    placeholder="Search primers..."
                    className="flex-1 px-2 py-1.5 bg-slate-700 border border-slate-600 rounded text-sm focus:border-blue-500 focus:outline-none"
                />
                <button
                    onClick={onToggleFavoritesFilter}
                    className={`px-2 py-1.5 rounded text-sm transition-colors ${showFavoritesOnly ? 'bg-amber-600 text-white' : 'bg-slate-700 hover:bg-slate-600 text-slate-300'}`}
                    title="Show favorites only"
                >
                    ★
                </button>
            </div>

            {libraryLoading ? (
                <div className="text-center text-slate-500 py-4">Loading...</div>
            ) : libraryPrimers.length === 0 ? (
                <div className="text-center text-slate-500 text-sm py-4">
                    {librarySearch ? 'No matching primers' : 'Library is empty'}
                </div>
            ) : (
                <div className="space-y-1 max-h-64 overflow-y-auto">
                    {libraryPrimers.map((primer) => (
                        <div key={primer.id} className="flex items-center justify-between p-2 bg-slate-700/50 hover:bg-slate-700 rounded transition-colors">
                            <div className="flex-1 min-w-0">
                                <div className="flex items-center gap-2">
                                    <span className={`w-2 h-2 rounded-full ${primer.primer_type === 'reverse' ? 'bg-red-500' : 'bg-emerald-500'}`} />
                                    <span className="text-sm text-slate-200 truncate">{primer.name}</span>
                                    {primer.is_favorite && <span className="text-amber-400 text-xs">★</span>}
                                </div>
                                <div className="text-xs text-slate-400 mt-0.5 font-mono truncate">
                                    {primer.sequence.slice(0, 30)}{primer.length > 30 ? '...' : ''}
                                </div>
                                <div className="text-xs text-slate-500 mt-0.5">
                                    {primer.length} {sequenceUnitLabel(primer.sequence_type || inferSequenceTypeFromSequence(primer.sequence))} • Full-oligo Tm: {primer.tm?.toFixed(1) ?? 'n/a'}°C • GC: {primer.gc_percent?.toFixed(0) ?? 'n/a'}%
                                </div>
                            </div>
                            <div className="flex items-center gap-1 ml-2">
                                <button onClick={() => onAddLibraryPrimer(primer)} className="p-1 hover:bg-blue-600 rounded text-blue-400 hover:text-white" title="Add to sequence">
                                    <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 4v16m8-8H4" />
                                    </svg>
                                </button>
                                <button
                                    onClick={() => onToggleFavorite(primer.id)}
                                    className={`p-1 rounded transition-colors ${primer.is_favorite ? 'text-amber-400 hover:text-amber-300' : 'text-slate-500 hover:text-amber-400'}`}
                                    title="Toggle favorite"
                                >
                                    ★
                                </button>
                                <button onClick={() => onDeleteFromLibrary(primer.id)} className="p-1 hover:bg-red-600 rounded text-slate-400 hover:text-white" title="Delete from library">
                                    <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
                                    </svg>
                                </button>
                            </div>
                        </div>
                    ))}
                </div>
            )}

            {libraryHasMore && (
                <button type="button" disabled={libraryLoading} onClick={onLoadMore} className="rounded bg-slate-700 px-3 py-2 text-slate-200 disabled:opacity-50">
                    Load more primers
                </button>
            )}
            <div className="text-xs text-slate-500 text-center">
                {libraryPrimers.length} primers loaded. Refine search or load more when available.
                Click + to add a library primer to the current construct using the active Tm model.
            </div>
        </div>
    );
}
