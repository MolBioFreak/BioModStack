import { isTableColumnSortable } from '../reviewSortFilterHelpers';
import { useResultsView } from '../resultsViewContext';

export function ResultsTableHeader() {
    const {
        isPostRFantibodyReview,
        showPpiflowColumns,
        tableReviewCapabilities,
        handleSort,
        showBinderTargetConfidence,
        toggleVisibleSelection,
        predictionDataTable,
        displayedSortField,
        displayedSortDir,
        predictionColumns,
        tableDesigns,
        visibleDesignIds,
        visibleSelectionRef,
        allVisibleSelected,
        someVisibleSelected,
    } = useResultsView();
    const hasUniversalMetric = (key: 'ipsae_min' | 'pdockq' | 'pdockq2' | 'lis' | 'ranking_score' | 'buried_sasa' | 'interface_ddg') =>
        tableDesigns.some((design) => typeof design[key] === 'number' && Number.isFinite(design[key] as number));
    const universalMetricColumns = [
        ...(hasUniversalMetric('ipsae_min') ? [{ key: 'ipsae_min', label: 'ipSAE Min' }] : []),
        ...(hasUniversalMetric('pdockq') ? [{ key: 'pdockq', label: 'pDockQ' }] : []),
        ...(hasUniversalMetric('pdockq2') ? [{ key: 'pdockq2', label: 'pDockQ2' }] : []),
        ...(hasUniversalMetric('lis') ? [{ key: 'lis', label: 'LIS' }] : []),
        ...(hasUniversalMetric('ranking_score') ? [{ key: 'ranking_score', label: 'Rank Score' }] : []),
        ...(hasUniversalMetric('buried_sasa') ? [{ key: 'buried_sasa', label: 'Buried SASA' }] : []),
        ...(hasUniversalMetric('interface_ddg') ? [{ key: 'interface_ddg', label: 'Iface ΔΔG' }] : []),
    ];
    return (
            <thead>
                <tr className="border-b border-slate-700">
                    {[
                        {
                            key: 'selected', label: (
        <input
                                    type="checkbox"
                                    ref={visibleSelectionRef}
                                    checked={allVisibleSelected}
                                    onChange={(e) => toggleVisibleSelection(e.target.checked)}
                                    className="h-4 w-4 rounded border-slate-600 bg-slate-900 text-cyan-500"
                                    aria-label={allVisibleSelected ? 'Clear all visible rows' : 'Select all visible rows'}
                                    title={allVisibleSelected ? 'Clear all visible rows' : someVisibleSelected ? `Add remaining visible rows (${visibleDesignIds.length.toLocaleString()} total)` : `Select all visible rows (${visibleDesignIds.length.toLocaleString()})`}
                                />
                            )
                        },
                        { key: 'name', label: 'Output' },
                        ...(predictionDataTable ? predictionColumns : [
                        ...(tableReviewCapabilities.antibody ? [
                            { key: 'binding_tier', label: isPostRFantibodyReview ? 'Screen' : 'Binding' },
                            { key: 'binder_length', label: 'Size' },
                            { key: 'cdr_h1_length', label: 'CDR-H1' },
                            { key: 'cdr_h2_length', label: 'CDR-H2' },
                            { key: 'cdr_h3_length', label: 'CDR-H3' },
                            { key: 'epitope_contact_count', label: isPostRFantibodyReview ? 'CDR Epi Cts' : 'Epi Cts' },
                            { key: 'target_contact_count', label: isPostRFantibodyReview ? 'CDR Tgt Cts' : 'Any Tgt Cts' },
                            { key: 'epitope_min_distance', label: isPostRFantibodyReview ? 'CDR Epi Dist' : 'Epi Dist' },
                            { key: 'target_min_distance', label: isPostRFantibodyReview ? 'CDR-Tgt Dist' : 'Any-Tgt Dist' },
                            { key: 'epitope_centroid_distance', label: isPostRFantibodyReview ? 'CDR Epi Cent' : 'Epi Cent' },
                            { key: 'target_centroid_distance', label: isPostRFantibodyReview ? 'CDR Tgt Cent' : 'Any-Tgt Cent' },
                            { key: 'affinity_score', label: 'Affinity' },
                            { key: 'binder_probability', label: 'Binder %' },
                        ] : []),
                        ...(tableReviewCapabilities.sequenceDesign ? [
                            { key: 'fampnn_psce', label: 'pSCE' },
                        ] : []),
                        ...(tableReviewCapabilities.interface ? [
                            { key: 'ipsae', label: 'ipSAE' },
                        ] : []),
                        ...universalMetricColumns,
                        { key: 'plddt_overall', label: isPostRFantibodyReview ? 'RF pLDDT Glob' : 'pLDDT' },
                        ...(isPostRFantibodyReview ? [
                            { key: 'rfa_plddt_selected', label: 'RF pLDDT Sel' },
                        ] : []),
                        ...(showBinderTargetConfidence && tableReviewCapabilities.antibody ? [
                            { key: 'plddt_binder', label: 'pLDDT Binder' },
                            { key: 'plddt_target', label: 'pLDDT Target' },
                        ] : []),
                        { key: 'pae_overall', label: 'PAE' },
                        { key: 'ptm', label: 'pTM' },
                        ...(tableReviewCapabilities.interface ? [
                            { key: 'pae_interaction', label: 'iPAE' },
                            { key: 'iptm', label: 'iPTM' },
                            { key: 'ligand_iptm', label: 'Lig iPTM' },
                            { key: 'rmsd_binder', label: 'Val RMSD Bd' },
                            { key: 'rmsd_target', label: 'Val RMSD Tgt' },
                        ] : []),
                        { key: 'conf_score', label: 'Conf' },
                        { key: 'rmsd_overall', label: 'Val RMSD All' },
                        ...(tableReviewCapabilities.antibody ? [
                            { key: 'screening_reason', label: 'RFA Screen' },
                        ] : []),
                        { key: 'frustration_high_count', label: 'Frust High' },
                        { key: 'frustration_pct_high', label: '% High Frust' },
                        { key: 'has_clash', label: 'Clash' },
                        ...(showPpiflowColumns ? [
                            { key: 'maturation_selected_delta_interface', label: 'ΔIface Sel' },
                            { key: 'maturation_delta_interface', label: 'ΔIface Glob' },
                            { key: 'maturation_selected_rmsd', label: 'RMSD Sel' },
                            { key: 'maturation_rmsd', label: 'RMSD Glob' },
                        ] : []),
                        ...(showPpiflowColumns ? [
                            { key: 'ppiflow_source_name', label: 'PPI Src' },
                            { key: 'ppiflow_sample_index', label: 'Sample' },
                            { key: 'ppiflow_objective_score', label: 'Obj' },
                            { key: 'ppiflow_primary_loop', label: 'Loop' },
                            { key: 'ppiflow_primary_loop_rmsd', label: 'Loop RMSD' },
                            { key: 'ppiflow_primary_loop_target_contact_delta', label: 'ΔTgt Cts' },
                            { key: 'ppiflow_primary_loop_target_distance_delta', label: 'ΔTgt Dist' },
                            { key: 'ppiflow_primary_loop_epitope_contact_delta', label: 'ΔEpi Cts' },
                            { key: 'ppiflow_primary_loop_epitope_distance_delta', label: 'ΔEpi Dist' },
                            { key: 'maturation_selected_interface_score', label: 'Iface Sel' },
                            { key: 'maturation_interface_score', label: 'Iface Glob' },
                            { key: 'ppiflow_seq_identity', label: 'Seq ID' },
                            { key: 'ppiflow_anchor_count', label: 'Anchors' },
                            { key: 'ppiflow_clash_count', label: 'CA Clash' },
                        ] : []),
                        { key: 'rog', label: 'RoG' },
                        { key: 'rfd_rog', label: 'RFD RoG' },
                        ...(tableReviewCapabilities.antibody ? [
                            { key: 'fr2_contacts', label: 'FR2' },
                        ] : []),
                        { key: 'is_favorite', label: '★' },
                        ]),
                    ].map(col => {
                        const sortable = isTableColumnSortable(
                            col.key,
                            'sortable' in col && typeof col.sortable === 'boolean' ? col.sortable : undefined,
                        );
                        return (
                            <th
                                key={col.key}
                                data-table-interactive="true"
                                onClick={sortable ? () => handleSort(col.key) : undefined}
                                className={`px-3 py-2 text-left font-medium text-slate-400 ${sortable ? 'cursor-pointer hover:text-white' : ''}`}
                            >
                                {col.label}
                                {sortable && displayedSortField === col.key && (
                                    <span className="ml-1">{displayedSortDir === 'asc' ? '▲' : '▼'}</span>
                                )}
                            </th>
                        );
                    })}
                </tr>
            </thead>
    );
}
