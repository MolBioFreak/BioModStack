import { Fragment } from 'react';
import type { Design } from '../../../lib/api';
import { predictionDisplayLabel } from '../../../lib/designFriendlyLabel';
import { canonicalScalars, scalarCell } from '../../../components/predictionScalarEvidence';
import { getOutputSourceBadgeClass, getOutputSourceLabel, inferDesignOutputSource } from '../../../components/designOutputSource';
import {
    formatMetric,
    getBindingTier,
    getFriendlyDesignName,
    getMetricColor,
    getRfScreenStatus,
} from '../metricHelpers';
import {
    getPpiflowAnchorRecord,
    getPpiflowSampleIndex,
    getPpiflowScoreRecord,
    getPpiflowSourceName,
} from '../modelRecordHelpers';
import { useResultsView } from '../resultsViewContext';

export function ResultsTableRow({ design: d }: { design: Design }) {
    const {
        setActiveTab,
        selectedDesignId,
        selectDesign,
        isPostRFantibodyReview,
        nativeResults,
        showPpiflowColumns,
        tableReviewCapabilities,
        showBinderTargetConfidence,
        toggleDesignSelection,
        selectedDesignSet,
        tableDesigns,
        predictionDataTable,
        nativeTableScalars,
        predictionColumns,
        shouldSuppressTableClick,
    } = useResultsView();
    const rowPpiflowScore = getPpiflowScoreRecord(d);
    const rowPpiflowAnchors = getPpiflowAnchorRecord(d);
    return (
        <tr
            key={d.id}
            className={`border-b border-slate-800 cursor-pointer hover:bg-slate-800/30 ${selectedDesignSet.has(d.id) || selectedDesignId === d.id ? 'bg-cyan-500/5' : ''
                }`}
            onClick={() => {
                if (shouldSuppressTableClick()) return;
                selectDesign(d.id);
                setActiveTab('structure');
            }}
        >
            <td className="px-3 py-2">
                <input
                    type="checkbox"
                    checked={selectedDesignSet.has(d.id)}
                    onChange={(e) => toggleDesignSelection(d.id, e.target.checked)}
                    onClick={(e) => e.stopPropagation()}
                    className="h-4 w-4 rounded border-slate-600 bg-slate-900 text-cyan-500"
                />
            </td>
            <td className="px-3 py-2 max-w-[260px]">
                <div className="flex items-center gap-2">
                    <span className={`px-2 py-0.5 text-[10px] font-semibold rounded border ${getOutputSourceBadgeClass(inferDesignOutputSource(d as UntypedApiValue))}`}>
                        {getOutputSourceLabel(d as UntypedApiValue)}
                    </span>
                    {d.frustration_high_count != null && (
                        <span className="px-2 py-0.5 text-[10px] font-semibold rounded border border-amber-500/40 bg-amber-500/10 text-amber-200">
                            Frustra
                        </span>
                    )}
                    <span className="font-medium truncate">{predictionDataTable ? predictionDisplayLabel(d, tableDesigns.indexOf(d)) : getFriendlyDesignName(d as UntypedApiValue)}</span>
                </div>
                {predictionDataTable ? <details className="mt-1 text-[11px] text-slate-500"><summary className="cursor-pointer">Original identity</summary><span className="break-all">{d.name}</span></details> : <div className="mt-1 truncate text-[11px] text-slate-500" title={d.name}>{d.name}</div>}
            </td>

            {predictionDataTable ? predictionColumns.map(col => <Fragment key={col.key}>{scalarCell(nativeTableScalars(d), [col.key])}</Fragment>) : <>
            {tableReviewCapabilities.antibody && (
                <>
            {/* Binding Quality Tier */}
            <td className="px-3 py-2">
                {(() => {
                    if (isPostRFantibodyReview) {
                        const screenStatus = getRfScreenStatus(d);
                        return (
                            <span
                                className={`px-2 py-0.5 text-xs font-bold rounded border ${screenStatus.bgColor} ${screenStatus.color}`}
                                title={screenStatus.tooltip}
                            >
                                {screenStatus.label}
                            </span>
                        );
                    }
                    const tier = getBindingTier(d);
                    const bonusNote = tier.metric.contactBonus > 0
                        ? `, Bonus: +${tier.metric.contactBonus.toFixed(2)}`
                        : '';
                    return (
                        <span
                            className={`px-2 py-0.5 text-xs font-bold rounded border ${tier.bgColor} ${tier.color}`}
                            title={`${tier.label} binding (${tier.metric.label}: ${tier.metric.rawValue?.toFixed(2) ?? '—'}, Score: ${tier.metric.scoreValue?.toFixed(2) ?? '—'}, Contacts: ${d.epitope_contact_count ?? '—'}${bonusNote})`}
                        >
                            {tier.tier}
                        </span>
                    );
                })()}
            </td>

            {/* Binder Size (AA count) */}
            <td className="px-3 py-2 font-mono text-slate-400">
                {(d as UntypedApiValue).binder_length ?? '—'}
            </td>

            {/* CDR-H1 Length */}
            <td className="px-3 py-2 font-mono text-violet-400">
                {(d as UntypedApiValue).cdr_h1_length ?? '—'}
            </td>

            {/* CDR-H2 Length */}
            <td className="px-3 py-2 font-mono text-violet-400">
                {(d as UntypedApiValue).cdr_h2_length ?? '—'}
            </td>

            {/* CDR-H3 Length */}
            <td className="px-3 py-2 font-mono text-violet-400">
                {(d as UntypedApiValue).cdr_h3_length ?? '—'}
            </td>

            {/* Epitope Contact Count */}
            <td className={`px-3 py-2 font-mono ${(d.epitope_contact_count ?? 0) >= 5 ? 'text-emerald-400' :
                (d.epitope_contact_count ?? 0) > 0 ? 'text-amber-400' : 'text-slate-500'}`}>
                {d.epitope_contact_count ?? '—'}
            </td>

            {/* Target Contact Count */}
            <td className={`px-3 py-2 font-mono ${((d as UntypedApiValue).target_contact_count ?? 0) >= 5 ? 'text-emerald-400' :
                ((d as UntypedApiValue).target_contact_count ?? 0) > 0 ? 'text-amber-400' : 'text-slate-500'}`}>
                {(d as UntypedApiValue).target_contact_count ?? '—'}
            </td>

            {/* Epitope Min Distance */}
            <td className={`px-3 py-2 font-mono ${d.epitope_min_distance != null && d.epitope_min_distance <= 4 ? 'text-emerald-400' :
                d.epitope_min_distance != null && d.epitope_min_distance <= 8 ? 'text-amber-400' : 'text-slate-500'}`}>
                {formatMetric(d.epitope_min_distance, 1)}
            </td>
            <td className={`px-3 py-2 font-mono ${d.target_min_distance != null && d.target_min_distance <= 4 ? 'text-emerald-400' :
                d.target_min_distance != null && d.target_min_distance <= 8 ? 'text-amber-400' : 'text-slate-500'}`}>
                {formatMetric(d.target_min_distance, 1)}
            </td>
            <td className={`px-3 py-2 font-mono ${d.epitope_centroid_distance != null && d.epitope_centroid_distance <= 6 ? 'text-emerald-400' :
                d.epitope_centroid_distance != null && d.epitope_centroid_distance <= 10 ? 'text-amber-400' : 'text-slate-500'}`}>
                {formatMetric(d.epitope_centroid_distance, 1)}
            </td>
            <td className={`px-3 py-2 font-mono ${d.target_centroid_distance != null && d.target_centroid_distance <= 6 ? 'text-emerald-400' :
                d.target_centroid_distance != null && d.target_centroid_distance <= 10 ? 'text-amber-400' : 'text-slate-500'}`}>
                {formatMetric(d.target_centroid_distance, 1)}
            </td>

            {/* Affinity */}
            <td className={`px-3 py-2 font-mono ${d.affinity_score != null && d.affinity_score > 6 ? 'text-emerald-400' :
                d.affinity_score != null && d.affinity_score > 4 ? 'text-white' : 'text-slate-500'}`}>
                {formatMetric(d.affinity_score, 2)}
            </td>

            {/* Binder Prob */}
            <td className={`px-3 py-2 font-mono ${d.binder_probability != null && d.binder_probability > 0.8 ? 'text-emerald-400' :
                d.binder_probability != null && d.binder_probability > 0.5 ? 'text-amber-400' : 'text-slate-500'}`}>
                {d.binder_probability ? (d.binder_probability * 100).toFixed(0) + '%' : '—'}
            </td>
                </>
            )}

            {tableReviewCapabilities.sequenceDesign && (
                <td className={`px-3 py-2 font-mono ${getMetricColor('fampnn_psce', d.fampnn_psce)}`}>
                    {formatMetric(d.fampnn_psce, 2)}
                </td>
            )}
            {tableReviewCapabilities.interface && (
                <td className={`px-3 py-2 font-mono ${getMetricColor('ipsae', d.ipsae)}`}>
                    {formatMetric(d.ipsae, 2)}
                </td>
            )}
            {tableDesigns.some((row) => typeof row.ipsae_min === 'number' && Number.isFinite(row.ipsae_min)) && (
                <td className={`px-3 py-2 font-mono ${getMetricColor('ipsae_min', d.ipsae_min ?? null)}`}>
                    {formatMetric(d.ipsae_min, 2)}
                </td>
            )}
            {tableDesigns.some((row) => typeof row.pdockq === 'number' && Number.isFinite(row.pdockq)) && (
                <td className={`px-3 py-2 font-mono ${getMetricColor('pdockq', d.pdockq ?? null)}`}>
                    {formatMetric(d.pdockq, 2)}
                </td>
            )}
            {tableDesigns.some((row) => typeof row.pdockq2 === 'number' && Number.isFinite(row.pdockq2)) && (
                <td className={`px-3 py-2 font-mono ${getMetricColor('pdockq2', d.pdockq2 ?? null)}`}>
                    {formatMetric(d.pdockq2, 2)}
                </td>
            )}
            {tableDesigns.some((row) => typeof row.lis === 'number' && Number.isFinite(row.lis)) && (
                <td className={`px-3 py-2 font-mono ${getMetricColor('lis', d.lis ?? null)}`}>
                    {formatMetric(d.lis, 2)}
                </td>
            )}
            {tableDesigns.some((row) => typeof row.ranking_score === 'number' && Number.isFinite(row.ranking_score)) && (
                <td className="px-3 py-2 font-mono text-indigo-300">
                    {formatMetric(d.ranking_score, 3)}
                </td>
            )}
            {tableDesigns.some((row) => typeof row.buried_sasa === 'number' && Number.isFinite(row.buried_sasa)) && (
                <td className="px-3 py-2 font-mono text-lime-300">
                    {formatMetric(d.buried_sasa, 1)}
                </td>
            )}
            {tableDesigns.some((row) => typeof row.interface_ddg === 'number' && Number.isFinite(row.interface_ddg)) && (
                <td className={`px-3 py-2 font-mono ${getMetricColor('interface_ddg', d.interface_ddg ?? null)}`}>
                    {formatMetric(d.interface_ddg, 2)}
                </td>
            )}
            {(nativeResults || canonicalScalars(d)) ? scalarCell(nativeTableScalars(d), ['complex_plddt', 'plddt', 'plddt_mean', 'plddt_overall']) : <td className={`px-3 py-2 font-mono ${getMetricColor('plddt_overall', d.plddt_overall)}`}>
                {formatMetric(d.plddt_overall, 1)}
            </td>}
            {isPostRFantibodyReview && (
                <td className={`px-3 py-2 font-mono ${getMetricColor('plddt_overall', d.rfa_plddt_selected ?? null)}`}>
                    {formatMetric(d.rfa_plddt_selected, 1)}
                </td>
            )}
            {showBinderTargetConfidence && tableReviewCapabilities.antibody && (
                <>
                    <td className={`px-3 py-2 font-mono ${getMetricColor('plddt_binder', d.plddt_binder)}`}>
                        {formatMetric(d.plddt_binder, 1)}
                    </td>
                    <td className={`px-3 py-2 font-mono ${getMetricColor('plddt_target', d.plddt_target)}`}>
                        {formatMetric(d.plddt_target, 1)}
                    </td>
                </>
            )}
            <td className={`px-3 py-2 font-mono ${getMetricColor('pae_overall', d.pae_overall)}`}>
                {formatMetric(d.pae_overall, 1)}
            </td>
            {(nativeResults || canonicalScalars(d)) ? scalarCell(nativeTableScalars(d), ['ptm']) : <td className={`px-3 py-2 font-mono ${getMetricColor('ptm', d.ptm)}`}>
                {formatMetric(d.ptm, 2)}
            </td>}
            {tableReviewCapabilities.interface && (
                <>
                    <td className={`px-3 py-2 font-mono ${getMetricColor('pae_interaction', d.pae_interaction)}`}>
                        {formatMetric(d.pae_interaction, 1)}
                    </td>
                    {(nativeResults || canonicalScalars(d)) ? scalarCell(nativeTableScalars(d), ['iptm']) : <td className={`px-3 py-2 font-mono ${d.iptm != null && d.iptm > 0.7 ? 'text-emerald-400' : d.iptm != null && d.iptm > 0.5 ? 'text-blue-400' : 'text-slate-500'}`}>
                        {formatMetric(d.iptm, 2)}
                    </td>}
                    <td className={`px-3 py-2 font-mono ${d.ligand_iptm != null && d.ligand_iptm > 0.8 ? 'text-emerald-400' : 'text-slate-500'}`}>
                        {formatMetric(d.ligand_iptm, 2)}
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.rmsd_binder, 2)}</td>
                    <td className="px-3 py-2 font-mono text-slate-300">{formatMetric((d as UntypedApiValue).rmsd_target, 2)}</td>
                </>
            )}
            <td className={`px-3 py-2 font-mono ${getMetricColor('conf_score', d.conf_score)}`}>
                {formatMetric(d.conf_score, 2)}
            </td>
            <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.rmsd_overall, 2)}</td>
            {tableReviewCapabilities.antibody && (
                <td className="px-3 py-2 max-w-[180px] truncate text-xs text-slate-400" title={(d as UntypedApiValue).screening_reason ?? ''}>
                    {(d as UntypedApiValue).screening_reason ?? '—'}
                </td>
            )}
            <td className={`px-3 py-2 font-mono ${d.frustration_high_count != null
                ? d.frustration_high_count > 5
                    ? 'text-red-400'
                    : 'text-emerald-400'
                : 'text-slate-500'
                }`}>
                {d.frustration_high_count ?? '—'}
            </td>
            <td className={`px-3 py-2 font-mono ${d.frustration_pct_high != null
                ? d.frustration_pct_high > 10
                    ? 'text-orange-400'
                    : 'text-emerald-400'
                : 'text-slate-500'
                }`}>
                {d.frustration_pct_high != null ? `${d.frustration_pct_high.toFixed(1)}%` : '—'}
            </td>
            <td className={`px-3 py-2 font-mono ${d.has_clash ? 'text-red-400' : d.has_clash === false ? 'text-green-400' : 'text-slate-500'}`}>
                {d.has_clash == null ? '—' : d.has_clash ? '✗' : '✓'}
            </td>
            {showPpiflowColumns && (
                <>
                    <td className={`px-3 py-2 font-mono ${d.maturation_selected_delta_interface != null && d.maturation_selected_delta_interface < 0 ? 'text-emerald-400' :
                        d.maturation_selected_delta_interface != null && d.maturation_selected_delta_interface > 0 ? 'text-red-400' : 'text-slate-500'}`}
                        title={d.maturation_selected_delta_interface != null ? `Selected ΔInterface: ${d.maturation_selected_delta_interface.toFixed(1)} REU` : '—'}>
                        {formatMetric(d.maturation_selected_delta_interface ?? rowPpiflowScore?.selected_delta_interface_score, 1)}
                    </td>
                    <td className={`px-3 py-2 font-mono ${d.maturation_delta_interface != null && d.maturation_delta_interface < 0 ? 'text-emerald-400' :
                        d.maturation_delta_interface != null && d.maturation_delta_interface > 0 ? 'text-red-400' : 'text-slate-500'}`}
                        title={d.maturation_delta_interface != null ? `Global ΔInterface: ${d.maturation_delta_interface.toFixed(1)} REU` : '—'}>
                        {formatMetric(d.maturation_delta_interface, 1)}
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.maturation_selected_rmsd ?? rowPpiflowScore?.selected_rmsd_backbone, 2)}</td>
                    <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.maturation_rmsd, 2)}</td>
                </>
            )}
            {showPpiflowColumns && (
                <>
                    <td className="px-3 py-2 max-w-[200px] truncate text-xs text-slate-300" title={getPpiflowSourceName(d as UntypedApiValue) ?? ''}>
                        {getPpiflowSourceName(d as UntypedApiValue) ?? '—'}
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-300">{getPpiflowSampleIndex(d as UntypedApiValue) ?? '—'}</td>
                    <td className={`px-3 py-2 font-mono ${(d.ppiflow_objective_score ?? rowPpiflowScore?.objective_score) != null ? ((d.ppiflow_objective_score ?? rowPpiflowScore?.objective_score) <= 0 ? 'text-emerald-400' : 'text-rose-400') : 'text-slate-500'}`}>
                        {formatMetric(d.ppiflow_objective_score ?? rowPpiflowScore?.objective_score, 2)}
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-300">{d.ppiflow_primary_loop ?? rowPpiflowScore?.primary_loop ?? '—'}</td>
                    <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.ppiflow_primary_loop_rmsd ?? rowPpiflowScore?.primary_loop_rmsd, 2)}</td>
                    <td className={`px-3 py-2 font-mono ${(d.ppiflow_primary_loop_target_contact_delta ?? rowPpiflowScore?.primary_loop_target_contact_delta) != null ? ((d.ppiflow_primary_loop_target_contact_delta ?? rowPpiflowScore?.primary_loop_target_contact_delta) > 0 ? 'text-emerald-400' : (d.ppiflow_primary_loop_target_contact_delta ?? rowPpiflowScore?.primary_loop_target_contact_delta) < 0 ? 'text-rose-400' : 'text-slate-300') : 'text-slate-500'}`}>
                        {(d.ppiflow_primary_loop_target_contact_delta ?? rowPpiflowScore?.primary_loop_target_contact_delta) != null ? (() => {
                            const value = d.ppiflow_primary_loop_target_contact_delta ?? rowPpiflowScore?.primary_loop_target_contact_delta;
                            return value > 0 ? `+${value}` : String(value);
                        })() : '—'}
                    </td>
                    <td className={`px-3 py-2 font-mono ${(d.ppiflow_primary_loop_target_distance_delta ?? rowPpiflowScore?.primary_loop_target_distance_delta) != null ? ((d.ppiflow_primary_loop_target_distance_delta ?? rowPpiflowScore?.primary_loop_target_distance_delta) > 0 ? 'text-emerald-400' : (d.ppiflow_primary_loop_target_distance_delta ?? rowPpiflowScore?.primary_loop_target_distance_delta) < 0 ? 'text-rose-400' : 'text-slate-300') : 'text-slate-500'}`}>
                        {formatMetric(d.ppiflow_primary_loop_target_distance_delta ?? rowPpiflowScore?.primary_loop_target_distance_delta, 2)}
                    </td>
                    <td className={`px-3 py-2 font-mono ${(d.ppiflow_primary_loop_epitope_contact_delta ?? rowPpiflowScore?.primary_loop_epitope_contact_delta) != null ? ((d.ppiflow_primary_loop_epitope_contact_delta ?? rowPpiflowScore?.primary_loop_epitope_contact_delta) > 0 ? 'text-emerald-400' : (d.ppiflow_primary_loop_epitope_contact_delta ?? rowPpiflowScore?.primary_loop_epitope_contact_delta) < 0 ? 'text-rose-400' : 'text-slate-300') : 'text-slate-500'}`}>
                        {(d.ppiflow_primary_loop_epitope_contact_delta ?? rowPpiflowScore?.primary_loop_epitope_contact_delta) != null ? (() => {
                            const value = d.ppiflow_primary_loop_epitope_contact_delta ?? rowPpiflowScore?.primary_loop_epitope_contact_delta;
                            return value > 0 ? `+${value}` : String(value);
                        })() : '—'}
                    </td>
                    <td className={`px-3 py-2 font-mono ${(d.ppiflow_primary_loop_epitope_distance_delta ?? rowPpiflowScore?.primary_loop_epitope_distance_delta) != null ? ((d.ppiflow_primary_loop_epitope_distance_delta ?? rowPpiflowScore?.primary_loop_epitope_distance_delta) > 0 ? 'text-emerald-400' : (d.ppiflow_primary_loop_epitope_distance_delta ?? rowPpiflowScore?.primary_loop_epitope_distance_delta) < 0 ? 'text-rose-400' : 'text-slate-300') : 'text-slate-500'}`}>
                        {formatMetric(d.ppiflow_primary_loop_epitope_distance_delta ?? rowPpiflowScore?.primary_loop_epitope_distance_delta, 2)}
                    </td>
                    <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.maturation_selected_interface_score ?? rowPpiflowScore?.selected_interface_score_matured, 1)}</td>
                    <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.maturation_interface_score ?? rowPpiflowScore?.interface_score_matured, 1)}</td>
                    <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(rowPpiflowScore?.sequence_identity, 2)}</td>
                    <td className="px-3 py-2 font-mono text-slate-300">{rowPpiflowAnchors?.anchor_count ?? '—'}</td>
                    <td className={`px-3 py-2 font-mono ${rowPpiflowScore?.clash_count_ca != null ? (rowPpiflowScore.clash_count_ca > 0 ? 'text-red-400' : 'text-emerald-400') : 'text-slate-500'}`}>
                        {rowPpiflowScore?.clash_count_ca ?? '—'}
                    </td>
                </>
            )}
            <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.rog, 1)}</td>
            <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(d.rfd_rog, 1)}</td>
            {tableReviewCapabilities.antibody && (
                <td className="px-3 py-2 font-mono text-accent" title={`FR2: ${d.fr2_contacts || '—'}`}>
                    {d.fr2_contacts || '—'}
                </td>
            )}
            <td className="px-3 py-2">{d.is_favorite ? '★' : ''}</td>
            </>}
        </tr>
    );
}
