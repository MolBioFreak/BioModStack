import type { Data } from 'plotly.js';
import { InspectablePlot } from '../../components/InspectablePlot';
import {
    AXIS_COLOR,
    CHART_BG,
    DEFAULT_PLOT_CONFIG,
    FAMILY_META,
    FONT_COLOR,
    GRID_COLOR,
    PLOT_BG,
} from './analyticsTypes';
import { PlotCard, SectionHeader } from './AnalyticsPlotPrimitives';
import type { LegacyAnalyticsState } from './useLegacyAnalyticsState';

export function AnalyticsFamilySectionsSecondary({ state }: { state: LegacyAnalyticsState }) {
    const {
        familyDesignCounts,
        firstAvailableKey,
        protenixDisorderKey,
        protenixRecycleKey,
        builders,
    } = state;
    const { make2DLayout, buildScatter, buildHistogram, buildPpiflowScopeBoxPlot } = builders;

    return (
        <>
            {familyDesignCounts.ppiflow > 0 && (
                <section className="space-y-4">
                    <SectionHeader
                        title={FAMILY_META.ppiflow.title}
                        description={FAMILY_META.ppiflow.description}
                        count={familyDesignCounts.ppiflow}
                        accentClass={FAMILY_META.ppiflow.accent}
                    />
                    <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
                        <PlotCard
                            title="Refined Epitope Contacts vs Distance"
                            description="The same engagement geometry used in RF review, now plotted on the refined outputs."
                            hasData={buildScatter('epitope_contact_count', firstAvailableKey('epitope_min_atom_distance', 'epitope_min_distance') || 'epitope_min_distance', 'target_contact_count').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Refined Epitope Contacts vs Distance"
                                data={buildScatter('epitope_contact_count', firstAvailableKey('epitope_min_atom_distance', 'epitope_min_distance') || 'epitope_min_distance', 'target_contact_count')}
                                layout={make2DLayout('epitope_contact_count', firstAvailableKey('epitope_min_atom_distance', 'epitope_min_distance') || 'epitope_min_distance')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Any-Target Contacts vs Selected ΔIface"
                            description="Shows whether refined engagement geometry agrees with the selected-region interface score shift."
                            hasData={buildScatter('target_contact_count', 'maturation_selected_delta_interface', 'epitope_min_distance').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Any-Target Contacts vs Selected ΔIface"
                                data={buildScatter('target_contact_count', 'maturation_selected_delta_interface', 'epitope_min_distance')}
                                layout={make2DLayout('target_contact_count', 'maturation_selected_delta_interface')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Selected ΔIface vs Selected RMSD"
                            description="Shows whether local interface improvement is coming with local backbone movement."
                            hasData={buildScatter('maturation_selected_delta_interface', 'maturation_selected_rmsd', 'maturation_selected_interface_score').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Selected ΔIface vs Selected RMSD"
                                data={buildScatter('maturation_selected_delta_interface', 'maturation_selected_rmsd', 'maturation_selected_interface_score')}
                                layout={make2DLayout('maturation_selected_delta_interface', 'maturation_selected_rmsd')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Source vs Refined Selected Interface Score"
                            description="Direct pre/post compare for the residues PPIFlow was actually allowed to iterate."
                            hasData={buildScatter('ppiflow_selected_interface_score_original', 'ppiflow_selected_interface_score_matured', 'maturation_selected_rmsd').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Source vs Refined Selected Interface Score"
                                data={buildScatter('ppiflow_selected_interface_score_original', 'ppiflow_selected_interface_score_matured', 'maturation_selected_rmsd')}
                                layout={make2DLayout('ppiflow_selected_interface_score_original', 'ppiflow_selected_interface_score_matured')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Source vs Refined Interface Residues"
                            description="Checks whether the refined backbone expands or contracts the interface footprint."
                            hasData={buildScatter('ppiflow_interface_residue_count_original', 'ppiflow_interface_residue_count_matured', 'ppiflow_sequence_identity').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Source vs Refined Interface Residues"
                                data={buildScatter('ppiflow_interface_residue_count_original', 'ppiflow_interface_residue_count_matured', 'ppiflow_sequence_identity')}
                                layout={make2DLayout('ppiflow_interface_residue_count_original', 'ppiflow_interface_residue_count_matured')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Selected ΔIface by Modified Loop Scope"
                            description="Groups local refinement outcomes by the CDR or region scope that was allowed to move."
                            hasData={buildPpiflowScopeBoxPlot('maturation_selected_delta_interface').length > 0}
                            emptyMessage="Loop scope labels are not persisted for these designs yet."
                        >
                            <InspectablePlot
                                figureLabel="Selected ΔIface by Modified Loop Scope"
                                data={buildPpiflowScopeBoxPlot('maturation_selected_delta_interface')}
                                layout={make2DLayout('ppiflow_scope', 'maturation_selected_delta_interface', {
                                    xaxis: {
                                        title: { text: 'Modified Loop Scope', font: { color: AXIS_COLOR } },
                                        color: AXIS_COLOR,
                                        tickangle: -20,
                                    },
                                })}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Sample Index vs Selected ΔIface"
                            description="Helps determine whether retained local-refinement quality depends on sample order or if the sampler is well mixed."
                            hasData={buildScatter('ppiflow_sample_index', 'maturation_selected_delta_interface', 'maturation_selected_rmsd').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Sample Index vs Selected ΔIface"
                                data={buildScatter('ppiflow_sample_index', 'maturation_selected_delta_interface', 'maturation_selected_rmsd')}
                                layout={make2DLayout('ppiflow_sample_index', 'maturation_selected_delta_interface')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>
                    </div>
                </section>
            )}

            {familyDesignCounts.pytorch_frustratometer > 0 && (
                <section className="space-y-4">
                    <SectionHeader
                        title={FAMILY_META.pytorch_frustratometer.title}
                        description={FAMILY_META.pytorch_frustratometer.description}
                        count={familyDesignCounts.pytorch_frustratometer}
                        accentClass={FAMILY_META.pytorch_frustratometer.accent}
                    />
                    <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
                        <PlotCard
                            title="High Frustration Percent"
                            description="Distribution of highly frustrated residues across the selected set."
                            hasData={buildHistogram('frustration_pct_high').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="High Frustration Percent"
                                data={buildHistogram('frustration_pct_high')}
                                layout={make2DLayout('frustration_pct_high', 'count', {
                                    yaxis: {
                                        title: { text: 'Count', font: { color: AXIS_COLOR } },
                                        gridcolor: GRID_COLOR,
                                        color: AXIS_COLOR,
                                    },
                                })}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="High Frustration vs Confidence"
                            description="Checks whether local energetic frustration is showing up in the validator confidence envelope."
                            hasData={buildScatter('frustration_pct_high', 'plddt_overall', firstAvailableKey('iptm', 'protein_iptm')).length > 0}
                        >
                            <InspectablePlot
                                figureLabel="High Frustration vs Confidence"
                                data={buildScatter('frustration_pct_high', 'plddt_overall', firstAvailableKey('iptm', 'protein_iptm'))}
                                layout={make2DLayout('frustration_pct_high', 'plddt_overall')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="High vs Minimal Frustration"
                            description="Separates designs with diffuse frustration from those retaining a healthier low-frustration footprint."
                            hasData={buildScatter('frustration_high_count', 'frustration_min_count', 'frustration_pct_high').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="High vs Minimal Frustration"
                                data={buildScatter('frustration_high_count', 'frustration_min_count', 'frustration_pct_high')}
                                layout={make2DLayout('frustration_high_count', 'frustration_min_count')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>
                    </div>
                </section>
            )}

            {familyDesignCounts.protenix > 0 && (
                <section className="space-y-4">
                    <SectionHeader
                        title={FAMILY_META.protenix.title}
                        description={FAMILY_META.protenix.description}
                        count={familyDesignCounts.protenix}
                        accentClass={FAMILY_META.protenix.accent}
                    />
                    <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
                        <PlotCard
                            title="Disorder vs Interface Quality"
                            description="Protenix-specific disorder signals against the interface metric that best matches the loaded outputs."
                            hasData={!!protenixDisorderKey && buildScatter(protenixDisorderKey, firstAvailableKey('protein_iptm', 'iptm', 'complex_iplddt') || 'iptm', protenixRecycleKey).length > 0}
                            emptyMessage="No paired disorder and interface metrics were found for these validator outputs."
                        >
                            {protenixDisorderKey ? (
                                <InspectablePlot
                                    figureLabel="Disorder vs Interface Quality"
                                    data={buildScatter(protenixDisorderKey, firstAvailableKey('protein_iptm', 'iptm', 'complex_iplddt') || 'iptm', protenixRecycleKey)}
                                    layout={make2DLayout(protenixDisorderKey, firstAvailableKey('protein_iptm', 'iptm', 'complex_iplddt') || 'iptm')}
                                    config={DEFAULT_PLOT_CONFIG}
                                    style={{ width: '100%', height: '300px' }}
                                />
                            ) : null}
                        </PlotCard>

                        <PlotCard
                            title="Interface pLDDT vs Interface PDE"
                            description="Plots the validator's interface confidence against its predicted distance-error signal."
                            hasData={buildScatter('complex_iplddt', 'complex_ipde', firstAvailableKey('protein_iptm', 'iptm')).length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Interface pLDDT vs Interface PDE"
                                data={buildScatter('complex_iplddt', 'complex_ipde', firstAvailableKey('protein_iptm', 'iptm'))}
                                layout={make2DLayout('complex_iplddt', 'complex_ipde')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Recycle Count Distribution"
                            description="Tracks how hard Protenix is iterating before it settles on a solution."
                            hasData={!!protenixRecycleKey && buildHistogram(protenixRecycleKey).length > 0}
                            emptyMessage="Recycle counts were not persisted for these Protenix outputs."
                        >
                            {protenixRecycleKey ? (
                                <InspectablePlot
                                    figureLabel="Recycle Count Distribution"
                                    data={buildHistogram(protenixRecycleKey)}
                                    layout={make2DLayout(protenixRecycleKey, 'count', {
                                        yaxis: {
                                            title: { text: 'Count', font: { color: AXIS_COLOR } },
                                            gridcolor: GRID_COLOR,
                                            color: AXIS_COLOR,
                                        },
                                    })}
                                    config={DEFAULT_PLOT_CONFIG}
                                    style={{ width: '100%', height: '300px' }}
                                />
                            ) : null}
                        </PlotCard>
                    </div>
                </section>
            )}

        </>
    );
}

export function CrossFamilyCorrelationSection({ state }: { state: LegacyAnalyticsState }) {
    const { showAdvancedCharts, crossFamilyCorrelation } = state;
    if (!showAdvancedCharts) return null;
    return (
        <section className="space-y-4">
            <PlotCard
                title="CDR + Geometry Correlation Matrix"
                description="Correlates CDR lengths, binder size, RoG, and RF placement metrics inside the current review set."
                hasData={!!crossFamilyCorrelation}
                emptyMessage="Not enough overlapping CDR and geometry metrics are available yet."
            >
                {crossFamilyCorrelation ? (
                    <InspectablePlot
                        figureLabel="CDR + Geometry Correlation Matrix"
                        data={[{
                            type: 'heatmap',
                            z: crossFamilyCorrelation.matrix,
                            x: crossFamilyCorrelation.labels,
                            y: crossFamilyCorrelation.labels,
                            colorscale: 'RdBu',
                            zmid: 0,
                            zmin: -1,
                            zmax: 1,
                            hovertemplate: '%{x}<br>%{y}<br>r = %{z:.2f}<extra></extra>',
                        } as Data]}
                        layout={{
                            paper_bgcolor: CHART_BG,
                            plot_bgcolor: PLOT_BG,
                            font: { color: FONT_COLOR, size: 11 },
                            margin: { l: 120, r: 30, t: 18, b: 120 },
                            xaxis: { tickangle: -40, color: AXIS_COLOR },
                            yaxis: { color: AXIS_COLOR },
                        }}
                        config={DEFAULT_PLOT_CONFIG}
                        style={{ width: '100%', height: '380px' }}
                    />
                ) : null}
            </PlotCard>
        </section>
    );
}
