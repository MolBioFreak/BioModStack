import type { AntibodyData, Design, RfScreeningScope } from '../../lib/api';
import { getOutputSourceLabel, type OutputSourceFilter } from '../../components/designOutputSource';
import { formatMetric, getMetricColor } from './metricHelpers';
import { getPpiflowSampleIndex, getPpiflowSourceName } from './modelRecordHelpers';
import { getRfHeadlineMetricValue, normalizeLoopScopeLabel } from './reviewSortFilterHelpers';
import type { SelectedDesignMetricCard } from './types';

export interface BuildSelectedDesignMetricCardsInput {
    selectedDesign: Design | undefined;
    selectedDesignSupportsPpiFlowAnalysis: boolean;
    selectedDesignSupportsAntibodyAnalysis: boolean;
    selectedDesignSupportsSequenceAnalysis: boolean;
    selectedDesignReviewCapabilities: { interface: boolean };
    selectedDesignSource: OutputSourceFilter | null;
    selectedDesignPpiflowRecord: Record<string, UntypedApiValue> | null;
    selectedDesignProvenance: Record<string, UntypedApiValue> | null;
    selectedDesignFampnnMaxResiduePsce: number | null;
    selectedDesignCalibyPottsEnergy: number | null;
    selectedDesignCalibyScPlddt: number | null;
    selectedDesignCalibyScRmsd: number | null;
    antibodyData: AntibodyData | null | undefined;
    rfMetricScope: RfScreeningScope;
    rfMetricLabels: { epitope: string; distance: string; short: string };
}

export function buildSelectedDesignMetricCards(
    input: BuildSelectedDesignMetricCardsInput,
): SelectedDesignMetricCard[] {
    const {
        selectedDesign,
        selectedDesignSupportsPpiFlowAnalysis,
        selectedDesignSupportsAntibodyAnalysis,
        selectedDesignSupportsSequenceAnalysis,
        selectedDesignReviewCapabilities,
        selectedDesignSource,
        selectedDesignPpiflowRecord,
        selectedDesignProvenance,
        selectedDesignFampnnMaxResiduePsce,
        selectedDesignCalibyPottsEnergy,
        selectedDesignCalibyScPlddt,
        selectedDesignCalibyScRmsd,
        antibodyData,
        rfMetricScope,
        rfMetricLabels,
    } = input;
    if (!selectedDesign) return [];
    if (selectedDesignSupportsPpiFlowAnalysis) {
        const ppiflowScore = selectedDesignPpiflowRecord?.maturation_score
            ?? selectedDesignPpiflowRecord?.partial_flow_score
            ?? selectedDesignPpiflowRecord?.maturation_filter?.score_data
            ?? null;
        const deltaIface = selectedDesign.maturation_delta_interface;
        const clashCount = typeof ppiflowScore?.clash_count_ca === 'number' ? ppiflowScore.clash_count_ca : null;
        const seqIdentity = typeof ppiflowScore?.sequence_identity === 'number' ? ppiflowScore.sequence_identity : null;
        const anchorCount = typeof selectedDesignPpiflowRecord?.anchors?.anchor_count === 'number'
            ? selectedDesignPpiflowRecord.anchors.anchor_count
            : null;
        const selectedDeltaIface = selectedDesign.maturation_selected_delta_interface ?? (typeof ppiflowScore?.selected_delta_interface_score === 'number' ? ppiflowScore.selected_delta_interface_score : null);
        const selectedIfaceScore = selectedDesign.maturation_selected_interface_score ?? (typeof ppiflowScore?.selected_interface_score_matured === 'number' ? ppiflowScore.selected_interface_score_matured : null);
        const selectedRmsd = selectedDesign.maturation_selected_rmsd ?? (typeof ppiflowScore?.selected_rmsd_backbone === 'number' ? ppiflowScore.selected_rmsd_backbone : null);
        const nonselectedRmsd = selectedDesign.maturation_nonselected_rmsd ?? (typeof ppiflowScore?.nonselected_rmsd_backbone === 'number' ? ppiflowScore.nonselected_rmsd_backbone : null);
        const sampleIndex = getPpiflowSampleIndex(selectedDesign as UntypedApiValue);
        const loopScope = normalizeLoopScopeLabel(selectedDesignPpiflowRecord?.selected_loop_scope ?? selectedDesignProvenance?.selected_loop_scope);
        const movableSpan = selectedDesignPpiflowRecord?.ppiflow_positions ?? selectedDesignPpiflowRecord?.movable_region_positions ?? null;
        const objectiveScore = selectedDesign.ppiflow_objective_score ?? (typeof ppiflowScore?.objective_score === 'number' ? ppiflowScore.objective_score : null);
        const primaryLoop = selectedDesign.ppiflow_primary_loop ?? (typeof ppiflowScore?.primary_loop === 'string' ? ppiflowScore.primary_loop : null);
        const primaryLoopRmsd = selectedDesign.ppiflow_primary_loop_rmsd ?? (typeof ppiflowScore?.primary_loop_rmsd === 'number' ? ppiflowScore.primary_loop_rmsd : null);
        const primaryLoopTargetDelta = selectedDesign.ppiflow_primary_loop_target_contact_delta ?? (typeof ppiflowScore?.primary_loop_target_contact_delta === 'number' ? ppiflowScore.primary_loop_target_contact_delta : null);
        const primaryLoopEpitopeDelta = selectedDesign.ppiflow_primary_loop_epitope_contact_delta ?? (typeof ppiflowScore?.primary_loop_epitope_contact_delta === 'number' ? ppiflowScore.primary_loop_epitope_contact_delta : null);
        return [
            { label: 'Output', value: getOutputSourceLabel(selectedDesign), tone: 'text-cyan-300' },
            { label: 'Source Backbone', value: getPpiflowSourceName(selectedDesign as UntypedApiValue) ?? '—', tone: 'text-slate-200' },
            { label: 'Sample', value: sampleIndex != null ? String(sampleIndex) : '—', tone: 'text-slate-200' },
            { label: 'Region', value: loopScope ?? '—', tone: 'text-slate-200' },
            { label: 'Movable Span', value: movableSpan ?? '—', tone: 'text-slate-200' },
            {
                label: 'ΔIface Sel',
                value: selectedDeltaIface != null ? selectedDeltaIface.toFixed(2) : '—',
                tone: selectedDeltaIface != null ? (selectedDeltaIface < 0 ? 'text-emerald-300' : selectedDeltaIface > 0 ? 'text-rose-300' : 'text-slate-200') : 'text-slate-500',
            },
            {
                label: 'ΔIface Glob',
                value: deltaIface != null ? deltaIface.toFixed(2) : '—',
                tone: deltaIface != null ? (deltaIface < 0 ? 'text-emerald-300' : deltaIface > 0 ? 'text-rose-300' : 'text-slate-200') : 'text-slate-500',
            },
            { label: 'Iface Sel', value: selectedIfaceScore != null ? selectedIfaceScore.toFixed(2) : '—', tone: 'text-fuchsia-300' },
            { label: 'Iface Glob', value: selectedDesign.maturation_interface_score != null ? selectedDesign.maturation_interface_score.toFixed(2) : '—', tone: 'text-violet-300' },
            {
                label: 'Objective',
                value: objectiveScore != null ? objectiveScore.toFixed(2) : '—',
                tone: objectiveScore != null ? (objectiveScore <= 0 ? 'text-emerald-300' : 'text-rose-300') : 'text-slate-500',
            },
            { label: 'Primary Loop', value: primaryLoop ?? '—', tone: 'text-slate-200' },
            { label: 'Loop RMSD', value: primaryLoopRmsd != null ? `${primaryLoopRmsd.toFixed(2)} Å` : '—', tone: 'text-teal-300' },
            {
                label: 'Loop ΔTgt Cts',
                value: primaryLoopTargetDelta != null ? (primaryLoopTargetDelta > 0 ? `+${primaryLoopTargetDelta}` : String(primaryLoopTargetDelta)) : '—',
                tone: primaryLoopTargetDelta != null ? (primaryLoopTargetDelta > 0 ? 'text-emerald-300' : primaryLoopTargetDelta < 0 ? 'text-rose-300' : 'text-slate-200') : 'text-slate-500',
            },
            {
                label: 'Loop ΔEpi Cts',
                value: primaryLoopEpitopeDelta != null ? (primaryLoopEpitopeDelta > 0 ? `+${primaryLoopEpitopeDelta}` : String(primaryLoopEpitopeDelta)) : '—',
                tone: primaryLoopEpitopeDelta != null ? (primaryLoopEpitopeDelta > 0 ? 'text-emerald-300' : primaryLoopEpitopeDelta < 0 ? 'text-rose-300' : 'text-slate-200') : 'text-slate-500',
            },
            { label: 'RMSD Sel', value: selectedRmsd != null ? `${selectedRmsd.toFixed(2)} Å` : '—', tone: 'text-cyan-300' },
            { label: 'RMSD Glob', value: selectedDesign.maturation_rmsd != null ? `${selectedDesign.maturation_rmsd.toFixed(2)} Å` : '—', tone: 'text-sky-300' },
            { label: 'RMSD Rest', value: nonselectedRmsd != null ? `${nonselectedRmsd.toFixed(2)} Å` : '—', tone: 'text-amber-300' },
            { label: 'Seq Identity', value: seqIdentity != null ? seqIdentity.toFixed(2) : '—', tone: 'text-slate-200' },
            { label: 'Anchors', value: anchorCount != null ? String(anchorCount) : '—', tone: 'text-slate-200' },
            {
                label: 'CA Clash',
                value: clashCount != null ? String(clashCount) : '—',
                tone: clashCount != null ? (clashCount > 0 ? 'text-rose-300' : 'text-emerald-300') : 'text-slate-500',
            },
        ];
    }
    return [
        {
            label: 'Output',
            value: getOutputSourceLabel(selectedDesign),
            tone: selectedDesignSource === 'rfantibody'
                ? 'text-violet-300'
                : selectedDesignSource === 'boltzgen'
                    ? 'text-amber-300'
                    : selectedDesignSource === 'imported'
                        ? 'text-sky-300'
                        : selectedDesignSource === 'fampnn'
                            ? 'text-emerald-300'
                            : 'text-cyan-300',
        },
        ...(selectedDesignSupportsAntibodyAnalysis ? [
            { label: 'Binder Type', value: (selectedDesign.antibody_type ?? antibodyData?.antibody_type)?.toUpperCase() || '—', tone: 'text-slate-200' },
        ] : []),
        ...(selectedDesignSupportsSequenceAnalysis && selectedDesignSource === 'fampnn'
            ? [
                {
                    label: 'Avg PSCE',
                    value: formatMetric(selectedDesign.fampnn_psce, 2),
                    tone: getMetricColor('fampnn_psce', selectedDesign.fampnn_psce),
                },
                {
                    label: 'Worst Residue PSCE',
                    value: formatMetric(selectedDesignFampnnMaxResiduePsce, 2),
                    tone: getMetricColor('fampnn_max_residue_psce', selectedDesignFampnnMaxResiduePsce),
                },
            ]
            : selectedDesignSupportsSequenceAnalysis && selectedDesignSource === 'caliby'
                ? [
                    {
                        label: 'Potts Energy',
                        value: formatMetric(selectedDesignCalibyPottsEnergy, 2),
                        tone: selectedDesignCalibyPottsEnergy != null
                            ? (selectedDesignCalibyPottsEnergy <= 0 ? 'text-emerald-300' : 'text-amber-300')
                            : 'text-slate-500',
                    },
                    {
                        label: 'SC pLDDT',
                        value: formatMetric(selectedDesignCalibyScPlddt, 1),
                        tone: getMetricColor('plddt_overall', selectedDesignCalibyScPlddt),
                    },
                ]
            : [{
                label: selectedDesignSource === 'rfantibody' ? 'RF pLDDT Global' : 'pLDDT',
                value: formatMetric(selectedDesign.plddt_overall, 1),
                tone: getMetricColor('plddt_overall', selectedDesign.plddt_overall),
            }]),
        ...(selectedDesignSupportsSequenceAnalysis && selectedDesignSource === 'caliby'
            ? [{
                label: 'SC RMSD',
                value: selectedDesignCalibyScRmsd != null ? `${selectedDesignCalibyScRmsd.toFixed(2)} Å` : '—',
                tone: selectedDesignCalibyScRmsd != null ? 'text-cyan-300' : 'text-slate-500',
            } as const]
            : []),
        ...(selectedDesignSupportsAntibodyAnalysis && selectedDesignSource === 'rfantibody'
            ? [{
                label: 'RF pLDDT Selected',
                value: selectedDesign.rfa_plddt_selected != null ? selectedDesign.rfa_plddt_selected.toFixed(1) : '—',
                tone: getMetricColor('plddt_overall', selectedDesign.rfa_plddt_selected ?? null),
            } as const]
            : []),
        ...(selectedDesignReviewCapabilities.interface ? [
            { label: 'iPTM', value: formatMetric(selectedDesign.iptm, 2), tone: getMetricColor('ptm', selectedDesign.iptm ?? null) },
        ] : []),
        ...(typeof selectedDesign.ipsae_min === 'number' && Number.isFinite(selectedDesign.ipsae_min) ? [
            { label: 'ipSAE (min)', value: formatMetric(selectedDesign.ipsae_min, 3), tone: getMetricColor('ipsae_min', selectedDesign.ipsae_min) },
        ] : []),
        ...(typeof selectedDesign.pdockq === 'number' && Number.isFinite(selectedDesign.pdockq) ? [
            { label: 'pDockQ', value: formatMetric(selectedDesign.pdockq, 3), tone: getMetricColor('pdockq', selectedDesign.pdockq) },
        ] : []),
        ...(typeof selectedDesign.pdockq2 === 'number' && Number.isFinite(selectedDesign.pdockq2) ? [
            { label: 'pDockQ2', value: formatMetric(selectedDesign.pdockq2, 3), tone: getMetricColor('pdockq2', selectedDesign.pdockq2) },
        ] : []),
        ...(typeof selectedDesign.lis === 'number' && Number.isFinite(selectedDesign.lis) ? [
            { label: 'LIS', value: formatMetric(selectedDesign.lis, 3), tone: getMetricColor('lis', selectedDesign.lis) },
        ] : []),
        ...(typeof selectedDesign.ranking_score === 'number' && Number.isFinite(selectedDesign.ranking_score) ? [
            { label: 'Ranking Score', value: formatMetric(selectedDesign.ranking_score, 3), tone: 'text-indigo-300' },
        ] : []),
        ...(typeof selectedDesign.buried_sasa === 'number' && Number.isFinite(selectedDesign.buried_sasa) ? [
            { label: 'Buried SASA', value: `${selectedDesign.buried_sasa.toFixed(1)} Å²`, tone: 'text-lime-300' },
        ] : []),
        ...(typeof selectedDesign.interface_ddg === 'number' && Number.isFinite(selectedDesign.interface_ddg) ? [
            { label: 'Interface ΔΔG', value: selectedDesign.interface_ddg.toFixed(2), tone: getMetricColor('interface_ddg', selectedDesign.interface_ddg) },
        ] : []),
        ...(selectedDesignSupportsAntibodyAnalysis ? [
            {
                label: selectedDesignSource === 'rfantibody' ? rfMetricLabels.epitope : 'Epitope Contacts',
                value: selectedDesignSource === 'rfantibody'
                    ? (getRfHeadlineMetricValue(selectedDesign, rfMetricScope, 'epitope_contact_count') ?? '—')
                    : (selectedDesign.epitope_contact_count ?? '—'),
                tone: 'text-slate-200',
            },
            {
                label: selectedDesignSource === 'rfantibody' ? `${rfMetricLabels.short} Epitope Dist` : 'Epitope Dist',
                value: (() => {
                    const metricValue = selectedDesignSource === 'rfantibody'
                        ? getRfHeadlineMetricValue(selectedDesign, rfMetricScope, 'epitope_min_distance')
                        : selectedDesign.epitope_min_distance;
                    return metricValue != null ? `${metricValue.toFixed(2)} Å` : '—';
                })(),
                tone: 'text-slate-200',
            },
            {
                label: selectedDesignSource === 'rfantibody' ? rfMetricLabels.distance : 'Any-Target Dist',
                value: (() => {
                    const metricValue = selectedDesignSource === 'rfantibody'
                        ? getRfHeadlineMetricValue(selectedDesign, rfMetricScope, 'target_min_distance')
                        : selectedDesign.target_min_distance;
                    return metricValue != null ? `${metricValue.toFixed(2)} Å` : '—';
                })(),
                tone: 'text-slate-200',
            },
            {
                label: selectedDesignSource === 'rfantibody' ? `${rfMetricLabels.short} Epi Atom Dist` : 'Epitope Atom Dist',
                value: (() => {
                    const metricValue = selectedDesignSource === 'rfantibody'
                        ? getRfHeadlineMetricValue(selectedDesign, rfMetricScope, 'epitope_min_atom_distance')
                        : selectedDesign.epitope_min_atom_distance;
                    return metricValue != null ? `${metricValue.toFixed(2)} Å` : '—';
                })(),
                tone: 'text-slate-200',
            },
            {
                label: selectedDesignSource === 'rfantibody' ? `${rfMetricLabels.short} Target Atom Dist` : 'Target Atom Dist',
                value: (() => {
                    const metricValue = selectedDesignSource === 'rfantibody'
                        ? getRfHeadlineMetricValue(selectedDesign, rfMetricScope, 'target_min_atom_distance')
                        : selectedDesign.target_min_atom_distance;
                    return metricValue != null ? `${metricValue.toFixed(2)} Å` : '—';
                })(),
                tone: 'text-slate-200',
            },
            { label: 'Val RMSD Bd', value: selectedDesign.rmsd_binder != null ? `${selectedDesign.rmsd_binder.toFixed(2)} Å` : '—', tone: 'text-slate-200' },
            { label: 'Humanness', value: antibodyData?.humanness_score != null ? `${(antibodyData.humanness_score * 100).toFixed(0)}%` : '—', tone: antibodyData?.humanness_score != null ? ((antibodyData.humanness_score > 0.8) ? 'text-emerald-300' : (antibodyData.humanness_score > 0.6 ? 'text-amber-300' : 'text-red-300')) : 'text-slate-500' },
        ] : []),
        { label: 'Val RMSD All', value: selectedDesign.rmsd_overall != null ? `${selectedDesign.rmsd_overall.toFixed(2)} Å` : '—', tone: 'text-slate-200' },
        { label: 'High Frust %', value: selectedDesign.frustration_pct_high != null ? `${selectedDesign.frustration_pct_high.toFixed(1)}%` : '—', tone: 'text-amber-300' },
        { label: 'High Frust Count', value: selectedDesign.frustration_high_count ?? '—', tone: 'text-amber-300' },
        ...(selectedDesignSupportsPpiFlowAnalysis ? [
            { label: 'Maturation ΔIface', value: (selectedDesign.maturation_selected_delta_interface ?? selectedDesign.maturation_delta_interface) != null ? (selectedDesign.maturation_selected_delta_interface ?? selectedDesign.maturation_delta_interface)!.toFixed(2) : '—', tone: 'text-fuchsia-300' },
        ] : []),
    ];
}
