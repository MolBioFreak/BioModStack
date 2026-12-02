import type { ChainMetric, Design, FampnnPsceProfile, PersistedAnalysisRun, StructureAnalysis } from '../../lib/api';
import type { ReferenceStructure } from '../../components/ReferenceSelector';
import { inferDesignOutputSource } from '../../components/designOutputSource';
import { predictionDisplayLabel } from '../../lib/designFriendlyLabel';
import type { buildConforNetsConformerNavigation, buildConforNetsConformerSet } from '../../components/structureViewerSemantics.js';
import { formatStructureValidationName, getDesignOriginLabel } from './helpers';
import type { ReferenceDockMode } from './types';

interface ViewerToolbarProps {
    isCompact: boolean;
    confidenceCompanion: boolean;
    isFullscreen: boolean;
    selectedDesignId: string | null;
    setSelectedDesignId: (id: string) => void;
    designs: Design[];
    conforNetsConformerSet: ReturnType<typeof buildConforNetsConformerSet>;
    conforNetsNavigation: ReturnType<typeof buildConforNetsConformerNavigation>;
    resolvedConforNetsOverlayIds: string[];
    selectConforNetsConformerByIndex: (index: number) => void;
    toggleConforNetsOverlay: (id: string) => void;
    sourceBackboneReference: ReferenceStructure | null;
    showSelectedReference: (ref: ReferenceStructure) => void;
    showReferenceDock: boolean;
    closeReferenceDock: () => void;
    selectedReference: ReferenceStructure | null;
    setReferenceDockMode: (mode: ReferenceDockMode) => void;
    setShowReferenceDock: (open: boolean) => void;
    positionReferenceWindow: (mode: ReferenceDockMode) => void;
    openReferenceSelector: () => void;
    toggleFullscreen: () => void;
    fampnnPsceProfile: FampnnPsceProfile | null;
    designLens: ReturnType<typeof import('../../components/designOutputSource').inferDesignAnalysisLens> | null;
    fampnnPsceBusy: boolean;
    onRunFampnnPsceProfile?: (params?: { chain_id: string; ignore_cbeta: boolean } | Record<string, never>) => void;
    psceChainDraft: string;
    setPsceChainDraft: (value: string) => void;
    psceCbetaDraft: string;
    setPsceCbetaDraft: (value: string) => void;
    structureAnalysis: StructureAnalysis | null;
    chainMetrics: Record<string, ChainMetric>;
    fampnnPsceChainIds: string[];
    fampnnPsceProfileRun: PersistedAnalysisRun<FampnnPsceProfile> | null;
}

export function ViewerToolbar(props: ViewerToolbarProps) {
    const {
        isCompact,
        confidenceCompanion,
        isFullscreen,
        selectedDesignId,
        setSelectedDesignId,
        designs,
        conforNetsConformerSet,
        conforNetsNavigation,
        resolvedConforNetsOverlayIds,
        selectConforNetsConformerByIndex,
        toggleConforNetsOverlay,
        sourceBackboneReference,
        showSelectedReference,
        showReferenceDock,
        closeReferenceDock,
        selectedReference,
        setReferenceDockMode,
        setShowReferenceDock,
        positionReferenceWindow,
        openReferenceSelector,
        toggleFullscreen,
        fampnnPsceProfile,
        designLens,
        fampnnPsceBusy,
        onRunFampnnPsceProfile,
        psceChainDraft,
        setPsceChainDraft,
        psceCbetaDraft,
        setPsceCbetaDraft,
        structureAnalysis,
        chainMetrics,
        fampnnPsceChainIds,
        fampnnPsceProfileRun,
    } = props;

    return (
        <div className="prediction-viewer-toolbar">
            <div className={`flex items-center gap-2 ${isCompact ? 'flex-wrap' : 'mb-3 flex-wrap'}`}>
                {/* The companion owns sample selection; retain the picker in fullscreen. */}
                {(!confidenceCompanion || isFullscreen) && <div className="relative min-w-0 max-w-full">
                    <select
                        value={selectedDesignId ?? ''}
                        onChange={(e) => setSelectedDesignId(e.target.value)}
                        className={`appearance-none border border-slate-700 rounded-lg px-3 py-1.5 pr-8 text-sm text-white cursor-pointer hover:bg-slate-700 transition-colors min-w-[200px] ${isCompact ? 'bg-slate-800/90 backdrop-blur-sm' : 'bg-slate-800'}`}
                    >
                        {designs.map((d) => (
                            <option key={d.id} value={d.id}>
                                {`${getDesignOriginLabel(d) ? `[${getDesignOriginLabel(d)}] ` : ''}${confidenceCompanion ? predictionDisplayLabel(d, designs.indexOf(d)) : inferDesignOutputSource(d) === 'validation' ? (formatStructureValidationName(d) || d.name) : d.name}${inferDesignOutputSource(d) !== 'ppiflow' && d.plddt_overall ? ` (${d.plddt_overall.toFixed(0)})` : ''}`}
                            </option>
                        ))}
                    </select>
                    <div className="absolute right-2 top-1/2 -translate-y-1/2 pointer-events-none text-slate-400">▾</div>
                </div>}

                {conforNetsNavigation && conforNetsConformerSet && conforNetsNavigation.totalCount > 1 && (
                    <div
                        data-confornets-conformer-controls
                        className={`flex items-center gap-2 rounded-lg border border-violet-500/30 px-2 py-1.5 text-xs ${isCompact ? 'bg-slate-900/85 backdrop-blur-sm' : 'bg-violet-500/10'}`}
                    >
                        <button
                            type="button"
                            onClick={() => conforNetsNavigation.previousId && setSelectedDesignId(conforNetsNavigation.previousId)}
                            disabled={!conforNetsNavigation.previousId}
                            className="rounded border border-violet-500/30 px-2 py-1 text-violet-100 disabled:cursor-not-allowed disabled:border-slate-700 disabled:text-slate-500 hover:bg-violet-500/20"
                            title="Previous conformation"
                        >
                            ‹
                        </button>
                        <label className="flex min-w-[220px] items-center gap-2 text-violet-100">
                            <span className="whitespace-nowrap">Conformation {conforNetsNavigation.selectedNumber}/{conforNetsNavigation.totalCount}</span>
                            <input
                                type="range"
                                min={conforNetsNavigation.sliderMin}
                                max={conforNetsNavigation.sliderMax}
                                value={conforNetsNavigation.sliderValue}
                                onChange={(event) => selectConforNetsConformerByIndex(Number(event.target.value))}
                                className="w-28 accent-violet-400"
                                aria-label="ConforNets conformation slider"
                            />
                        </label>
                        <button
                            type="button"
                            onClick={() => conforNetsNavigation.nextId && setSelectedDesignId(conforNetsNavigation.nextId)}
                            disabled={!conforNetsNavigation.nextId}
                            className="rounded border border-violet-500/30 px-2 py-1 text-violet-100 disabled:cursor-not-allowed disabled:border-slate-700 disabled:text-slate-500 hover:bg-violet-500/20"
                            title="Next conformation"
                        >
                            ›
                        </button>
                        <details className="relative">
                            <summary className="cursor-pointer select-none rounded border border-violet-500/30 px-2 py-1 text-violet-100 hover:bg-violet-500/20">
                                Overlay conformers ({resolvedConforNetsOverlayIds.length})
                            </summary>
                            <div className="absolute left-0 top-full z-50 mt-2 max-h-64 w-72 overflow-y-auto rounded-lg border border-violet-500/30 bg-slate-950/95 p-2 shadow-xl backdrop-blur-sm">
                                <div className="mb-2 text-[11px] text-slate-400">Overlay extra ConforNets frames on the active conformation.</div>
                                {conforNetsConformerSet.conformers.map((conformer, index) => {
                                    const isActive = conformer.id === conforNetsNavigation.selectedId;
                                    return (
                                        <label key={conformer.id} className={`flex items-center gap-2 rounded px-2 py-1 ${isActive ? 'text-slate-500' : 'text-slate-200 hover:bg-slate-800'}`}>
                                            <input
                                                type="checkbox"
                                                checked={resolvedConforNetsOverlayIds.includes(conformer.id)}
                                                disabled={isActive}
                                                onChange={() => toggleConforNetsOverlay(conformer.id)}
                                                className="accent-violet-400"
                                            />
                                            <span className="truncate">{conformer.frameIndex == null ? `Frame ${index}` : `Frame ${conformer.frameIndex}`} • {conformer.name}</span>
                                        </label>
                                    );
                                })}
                            </div>
                        </details>
                        <span className="max-w-[240px] truncate text-[11px] text-violet-200" title={conforNetsNavigation.selectedLabel}>{conforNetsNavigation.selectedLabel}</span>
                    </div>
                )}

                <button
                    onClick={() => {
                        if (sourceBackboneReference) showSelectedReference(sourceBackboneReference);
                    }}
                    disabled={!sourceBackboneReference}
                    className={`px-3 py-1.5 text-xs rounded-lg transition-colors ${isCompact
                        ? (sourceBackboneReference
                            ? 'bg-cyan-500/80 text-white backdrop-blur-sm hover:bg-cyan-400/80'
                            : 'bg-slate-800/60 text-slate-500 backdrop-blur-sm cursor-not-allowed')
                        : (sourceBackboneReference
                            ? 'bg-cyan-500/10 text-cyan-300 border border-cyan-500/40 hover:bg-cyan-500/20'
                            : 'bg-slate-800 text-slate-500 border border-slate-700 cursor-not-allowed')}`}
                    title={sourceBackboneReference ? 'Open the pre-refinement source backbone as the reference structure' : 'No source backbone reference is available for this output'}
                >
                    Source Backbone
                </button>
                <button
                    onClick={() => {
                        if (showReferenceDock) {
                            closeReferenceDock();
                        } else if (selectedReference) {
                            setReferenceDockMode('viewer');
                            setShowReferenceDock(true);
                            requestAnimationFrame(() => positionReferenceWindow('viewer'));
                        } else {
                            openReferenceSelector();
                        }
                    }}
                    className={`px-3 py-1.5 text-xs rounded-lg transition-colors ${isCompact
                        ? (showReferenceDock
                            ? 'bg-blue-500/80 text-white backdrop-blur-sm'
                            : 'bg-slate-800/90 text-slate-100 hover:bg-slate-700/90 backdrop-blur-sm')
                        : (showReferenceDock
                            ? 'bg-blue-500/20 text-blue-300 border border-blue-500/40'
                            : 'bg-slate-700 text-slate-300 hover:bg-slate-600')}`}
                >
                    {showReferenceDock ? 'Close Reference' : 'Reference'}
                </button>
                <button
                    onClick={toggleFullscreen}
                    aria-pressed={isFullscreen}
                    className="px-3 py-1.5 text-xs rounded-lg transition-colors border border-[var(--border-primary)] bg-[var(--bg-tertiary)] text-[var(--text-primary)] hover:bg-[var(--bg-secondary)]"
                >
                    {isFullscreen ? '✕ Exit Fullscreen' : '⛶ Fullscreen'}
                </button>
            </div>

            {fampnnPsceProfile && <div className="text-[10px] text-slate-400">
                {fampnnPsceProfile.policy
                    ? `pSCE policy v${fampnnPsceProfile.policy.version} · ${fampnnPsceProfile.scope === 'all_chains' ? 'All chains' : `Chain ${fampnnPsceProfile.scope}`} · Cβ ${fampnnPsceProfile.ignore_cbeta ? 'excluded' : 'included'} · Å, residue-weighted`
                    : 'Historical pSCE policy unknown; retained scalar is not reinterpreted.'}
            </div>}
            {designLens === 'fampnn' && <fieldset className="my-2 flex flex-wrap items-end gap-2 text-xs" disabled={fampnnPsceBusy || !onRunFampnnPsceProfile}>
                <legend>pSCE reanalysis (does not change retained scores)</legend>
                <label>Chain scope
                    <input aria-label="pSCE chain scope" list={`psce-chains-${selectedDesignId}`} value={psceChainDraft}
                        onChange={(event) => setPsceChainDraft(event.target.value)} placeholder="Select chain or all_chains" className="block bg-slate-800 p-1" />
                    <datalist id={`psce-chains-${selectedDesignId}`}>
                        <option value="all_chains">All chains</option>
                        {[...new Set([...(structureAnalysis?.chain_ids ?? []), ...Object.keys(chainMetrics), ...fampnnPsceChainIds])].map((chain) => <option key={chain} value={chain} />)}
                    </datalist>
                </label>
                <label>Cβ policy
                    <select aria-label="pSCE C-beta policy" value={psceCbetaDraft} onChange={(event) => setPsceCbetaDraft(event.target.value)} className="block bg-slate-800 p-1">
                        <option value="">Choose Cβ policy</option><option value="exclude">Exclude Cβ</option><option value="include">Include Cβ</option>
                    </select>
                </label>
                <button type="button" disabled={!psceChainDraft.trim() || !psceCbetaDraft}
                    onClick={() => onRunFampnnPsceProfile?.({ chain_id: psceChainDraft.trim(), ignore_cbeta: psceCbetaDraft === 'exclude' })}>
                    Analyze pSCE with selected policy
                </button>
                <button type="button" onClick={() => onRunFampnnPsceProfile?.({})}>Use recorded pSCE policy</button>
                {fampnnPsceProfileRun?.error_message && <span role="alert">{fampnnPsceProfileRun.error_message}</span>}
            </fieldset>}
        </div>
    );
}
