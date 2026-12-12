import { useEffect, useState } from 'react';
import { getOutputSourceLabel } from '../../../components/designOutputSource';
import { getDesktopShellBridge, isTauriDesktopShell } from '../../../runtime/desktopShell';
import {
    compareRfEngagement,
    formatMetric,
    formatPersistedAnalysisStatus,
    getFriendlyDesignName,
    getMetricColor,
    getPersistedAnalysisStatusClass,
} from '../metricHelpers';
import { getPpiflowSampleIndex, getPpiflowSourceName } from '../modelRecordHelpers';
import { useResultsView } from '../resultsViewContext';

export function OverviewBottomSection() {
    const {
        runAntibodyAnalysis,
        antibodyAnalysisBusy,
        overviewAnalysisItems,
        overviewAnalysisCounts,
        runMissingOverviewAnalyses,
        runOverviewAnalysisItem,
        showOverviewAnalysisMenu,
        setShowOverviewAnalysisMenu,
        selectedDesignId,
        overviewAnalysisActionErrors,
        overviewAnalysisMenuRef,
        isPostRFantibodyReview,
        designs,
        selectedDesign,
        tableReviewCapabilities,
        reviewBackboneRows,
        activeJob,
        preferredAnalysisLens,
        selectedDesignSource,
        antibodyHasAnnotation,
    } = useResultsView();
    const inTauriShell = isTauriDesktopShell();
    const outputDir = activeJob?.output_dir?.trim() || '';
    const [openingOutputDir, setOpeningOutputDir] = useState(false);
    const [revealError, setRevealError] = useState<string | null>(null);

    useEffect(() => {
        setRevealError(null);
    }, [outputDir]);

    const handleRevealOutputDir = async () => {
        if (!outputDir || openingOutputDir) {
            return;
        }
        const bridge = getDesktopShellBridge();
        if (!bridge || typeof bridge.revealPath !== 'function') {
            setRevealError('Desktop shell folder reveal is unavailable.');
            return;
        }
        setOpeningOutputDir(true);
        setRevealError(null);
        try {
            await bridge.revealPath(outputDir);
        } catch (error) {
            setRevealError(error instanceof Error ? error.message : String(error));
        } finally {
            setOpeningOutputDir(false);
        }
    };

    return (
        <>
            <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
                {/* Top Designs */}
                <div className="bg-slate-800/50 rounded-xl p-4 border border-slate-700/50">
                    <h3 className="text-sm font-semibold text-slate-300 mb-4">
                        {isPostRFantibodyReview
                            ? 'Top Backbones by Target Engagement'
                            : preferredAnalysisLens === 'fampnn'
                                ? 'Top Designs by pSCE'
                                : preferredAnalysisLens === 'ppiflow'
                                    ? 'Top Refined Backbones by ΔIface'
                                    : 'Top Designs by pLDDT'}
                    </h3>
                    <div className="space-y-2">
                        {(isPostRFantibodyReview
                            ? [...reviewBackboneRows]
                                .sort((a, b) => compareRfEngagement(
                                    a.representative || {},
                                    b.representative || {},
                                ))
                                .slice(0, 5)
                                .map((row) => (
                                    <div key={row.id} className="flex justify-between items-center py-2 px-3 bg-slate-900/50 rounded-lg">
                                        <span className="text-sm truncate flex-1">#{row.id}{row.representative?.name ? ` • ${row.representative.name}` : ''}</span>
                                        <span className="text-sm font-mono text-emerald-300">
                                            {row.representative?.target_contact_count ?? 0} cts • {row.representative?.target_min_distance != null ? row.representative.target_min_distance.toFixed(1) : '—'} Å
                                        </span>
                                    </div>
                                ))
                            : [...designs]
                                .sort((a, b) => (
                                    preferredAnalysisLens === 'fampnn'
                                        ? (a.fampnn_psce ?? Number.POSITIVE_INFINITY) - (b.fampnn_psce ?? Number.POSITIVE_INFINITY)
                                        : preferredAnalysisLens === 'ppiflow'
                                            ? ((a.maturation_delta_interface ?? Number.POSITIVE_INFINITY) - (b.maturation_delta_interface ?? Number.POSITIVE_INFINITY))
                                        : (b.plddt_overall ?? 0) - (a.plddt_overall ?? 0)
                                ))
                                .slice(0, 5)
                                .map((d) => (
                                    <div key={d.id} className="flex justify-between items-center py-2 px-3 bg-slate-900/50 rounded-lg">
                                        <span className="text-sm truncate flex-1">
                                            {preferredAnalysisLens === 'ppiflow'
                                                ? `${getPpiflowSourceName(d as UntypedApiValue) ?? d.name}${getPpiflowSampleIndex(d as UntypedApiValue) != null ? ` • sample ${getPpiflowSampleIndex(d as UntypedApiValue)}` : ''}`
                                                : d.name}
                                        </span>
                                        <span className={`text-sm font-mono ${preferredAnalysisLens === 'fampnn'
                                            ? getMetricColor('fampnn_psce', d.fampnn_psce)
                                            : preferredAnalysisLens === 'ppiflow'
                                                ? ((d.maturation_delta_interface ?? 0) < 0 ? 'text-emerald-300' : (d.maturation_delta_interface ?? 0) > 0 ? 'text-rose-300' : 'text-slate-300')
                                                : getMetricColor('plddt_overall', d.plddt_overall)}`}>
                                            {preferredAnalysisLens === 'fampnn'
                                                ? formatMetric(d.fampnn_psce, 2)
                                                : preferredAnalysisLens === 'ppiflow'
                                                    ? formatMetric(d.maturation_delta_interface, 2)
                                                : formatMetric(d.plddt_overall, 1)}
                                        </span>
                                    </div>
                                )))}
                    </div>
                </div>

                {/* Model Info */}
                <div className="bg-slate-800/50 rounded-xl p-4 border border-slate-700/50">
                    <h3 className="text-sm font-semibold text-slate-300 mb-4">Job Information</h3>
                    <dl className="space-y-3 text-sm">
                        <div className="flex justify-between"><dt className="text-slate-500">Job Name</dt><dd>{activeJob?.name}</dd></div>
                        <div className="flex justify-between"><dt className="text-slate-500">Model</dt><dd>{activeJob?.model_id}</dd></div>
                        <div className="flex justify-between"><dt className="text-slate-500">Mode</dt><dd>{activeJob?.mode}</dd></div>
                        <div className="flex justify-between"><dt className="text-slate-500">Status</dt><dd className="text-emerald-400">{activeJob?.status}</dd></div>
                        <div className="space-y-1">
                            <div className="flex items-center justify-between gap-2">
                                <dt className="text-slate-500 shrink-0">Output Dir</dt>
                                <dd className="flex min-w-0 items-center justify-end gap-2">
                                    <span className="truncate max-w-[200px]" title={outputDir || undefined}>
                                        {activeJob?.output_dir}
                                    </span>
                                    {inTauriShell && outputDir && (
                                        <button
                                            type="button"
                                            onClick={() => void handleRevealOutputDir()}
                                            disabled={openingOutputDir}
                                            className="shrink-0 rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-0.5 text-[11px] font-medium text-emerald-200 transition-colors hover:bg-emerald-500/20 disabled:cursor-wait disabled:opacity-60"
                                            title={`Reveal ${outputDir} in file manager`}
                                        >
                                            {openingOutputDir ? 'Opening…' : 'Open Folder'}
                                        </button>
                                    )}
                                </dd>
                            </div>
                            {inTauriShell && revealError && (
                                <p role="alert" className="text-right text-[11px] text-amber-300">
                                    {revealError}
                                </p>
                            )}
                        </div>
                    </dl>
                </div>
            </div>

            <div className="bg-slate-800/50 rounded-xl p-4 border border-slate-700/50">
                <div className="flex flex-col gap-4 lg:flex-row lg:items-start lg:justify-between">
                    <div>
                        <h3 className="text-sm font-semibold text-slate-300">Analysis Control</h3>
                        <p className="mt-2 text-xs leading-5 text-slate-400">
                            Run the persisted per-output analyses from one place. These are separate from stage-native metrics like RF review, FA-MPNN pSCE, and PPIFlow outputs.
                        </p>
                        <div className="mt-3 flex flex-wrap gap-2 text-[11px]">
                            <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-1 text-emerald-200">
                                Cached {overviewAnalysisCounts.cached}
                            </span>
                            <span className="rounded-full border border-cyan-500/30 bg-cyan-500/10 px-2.5 py-1 text-cyan-200">
                                Running {overviewAnalysisCounts.running}
                            </span>
                            <span className="rounded-full border border-slate-700 bg-slate-900/70 px-2.5 py-1 text-slate-300">
                                Missing {overviewAnalysisCounts.missing}
                            </span>
                            {overviewAnalysisCounts.attention > 0 && (
                                <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-1 text-amber-200">
                                    Attention {overviewAnalysisCounts.attention}
                                </span>
                            )}
                        </div>
                    </div>
                    <div className="relative flex items-center gap-2 self-start" ref={overviewAnalysisMenuRef}>
                        {tableReviewCapabilities.antibody && (
                            <button
                                type="button"
                                onClick={() => runAntibodyAnalysis.mutate()}
                                disabled={!selectedDesignId || antibodyAnalysisBusy}
                                className={`inline-flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${selectedDesignId && !antibodyAnalysisBusy
                                    ? 'border-amber-500/40 bg-amber-500/10 text-amber-100 hover:bg-amber-500/20'
                                    : 'cursor-not-allowed border-slate-700 bg-slate-900/70 text-slate-500'
                                    }`}
                                title="Run persisted ANARCII/CDR annotation for the selected output"
                            >
                                {antibodyAnalysisBusy ? 'Running ANARCII…' : antibodyHasAnnotation ? 'Refresh ANARCII' : 'Run ANARCII'}
                            </button>
                        )}
                        <button
                            type="button"
                            onClick={() => setShowOverviewAnalysisMenu((current) => !current)}
                            disabled={!selectedDesignId}
                            className={`inline-flex items-center gap-2 rounded-lg border px-3 py-2 text-xs font-semibold transition-colors ${selectedDesignId
                                ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200 hover:bg-cyan-500/20'
                                : 'cursor-not-allowed border-slate-700 bg-slate-900/70 text-slate-500'
                                }`}
                        >
                            Analyses
                            <span className={`text-[10px] transition-transform ${showOverviewAnalysisMenu ? 'rotate-180' : ''}`}>▾</span>
                        </button>
                        {showOverviewAnalysisMenu && (
                            <div className="absolute right-0 z-20 mt-2 w-[430px] rounded-xl border border-slate-700/80 bg-slate-950/95 p-3 shadow-2xl backdrop-blur">
                                <div className="border-b border-slate-800/80 pb-3">
                                    <div className="text-xs font-semibold uppercase tracking-[0.2em] text-slate-500">Selected Output</div>
                                    <div className="mt-2 text-sm font-medium text-white">
                                        {selectedDesign ? getFriendlyDesignName(selectedDesign as UntypedApiValue) : 'No output selected'}
                                    </div>
                                    <div className="mt-1 text-[11px] text-slate-400">
                                        {selectedDesign ? `${getOutputSourceLabel(selectedDesign)} • ${selectedDesignSource === 'rfantibody' ? 'RF metrics auto' : 'analyses persist'}` : 'Choose an output first.'}
                                    </div>
                                </div>
                                <div className="mt-3 space-y-2">
                                    {overviewAnalysisItems.map((item) => {
                                        const statusCopy = formatPersistedAnalysisStatus(item.status);
                                        const actionError = overviewAnalysisActionErrors[item.key];
                                        const displayedError = actionError || item.error;
                                        const canRun = Boolean(selectedDesignId) && !item.busy && !item.unavailableReason;
                                        return (
                                            <div key={item.key} className="rounded-lg border border-slate-800/80 bg-slate-900/70 p-3">
                                                <div className="flex items-start justify-between gap-3">
                                                    <div className="min-w-0 flex-1">
                                                        <div className="flex flex-wrap items-center gap-2">
                                                            <div className="text-sm font-medium text-slate-100">{item.label}</div>
                                                            <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wider ${getPersistedAnalysisStatusClass(item.status)}`}>
                                                                {statusCopy}
                                                            </span>
                                                        </div>
                                                        <div className="mt-1 text-[11px] text-slate-500">{item.scope}</div>
                                                        {item.summary && (
                                                            <div className="mt-2 text-[11px] text-slate-300">{item.summary}</div>
                                                        )}
                                                        {displayedError && (
                                                            <div className="mt-2 text-[11px] text-rose-300">Last error: {displayedError}</div>
                                                        )}
                                                    </div>
                                                    <button
                                                        type="button"
                                                        onClick={() => { void runOverviewAnalysisItem(item); }}
                                                        disabled={!canRun}
                                                        className={`shrink-0 rounded border px-2.5 py-1.5 text-[10px] font-semibold uppercase tracking-wider transition-colors ${canRun
                                                            ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200 hover:bg-cyan-500/20'
                                                            : 'cursor-wait border-slate-700 bg-slate-800 text-slate-500'
                                                            }`}
                                                    >
                                                        {item.busy ? 'Running…' : item.status === 'completed' ? 'Refresh' : 'Run'}
                                                    </button>
                                                </div>
                                            </div>
                                        );
                                    })}
                                </div>
                                <div className="mt-3 flex items-center justify-between gap-3 border-t border-slate-800/80 pt-3">
                                    <div className="text-[11px] text-slate-500">
                                        Run only what you need. Results persist and are reused across tabs.
                                    </div>
                                    <button
                                        type="button"
                                        onClick={() => { void runMissingOverviewAnalyses(); }}
                                        disabled={!selectedDesignId || overviewAnalysisItems.every((item) => item.status === 'completed' || item.unavailableReason)}
                                        className={`rounded border px-3 py-1.5 text-[10px] font-semibold uppercase tracking-wider transition-colors ${selectedDesignId && overviewAnalysisItems.some((item) => item.status !== 'completed' && !item.unavailableReason)
                                            ? 'border-emerald-500/40 bg-emerald-500/10 text-emerald-200 hover:bg-emerald-500/20'
                                            : 'cursor-not-allowed border-slate-700 bg-slate-900/70 text-slate-500'
                                            }`}
                                    >
                                        Run Missing
                                    </button>
                                </div>
                            </div>
                        )}
                    </div>
                </div>
            </div>
        </>
    );
}
