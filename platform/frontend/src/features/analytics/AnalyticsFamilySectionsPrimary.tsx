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

export function AnalyticsFamilySectionsPrimary({ state }: { state: LegacyAnalyticsState }) {
    const {
        familyDesignCounts,
        showAdvancedCharts,
        firstAvailableKey,
        getMetricLabel,
        validatorAgreementKey,
        validatorRmsdKey,
        validationCorrelation,
        rfaOrientationX,
        rfaOrientationY,
        rfaHotspotDistanceKey,
        fampnnSecondaryKey,
        builders,
    } = state;
    const { make2DLayout, buildScatter, buildCategoryScatter, buildHistogram } = builders;

    return (
        <>
            {familyDesignCounts.validation > 0 && (
                <section className="space-y-4">
                    <SectionHeader
                        title={FAMILY_META.validation.title}
                        description={FAMILY_META.validation.description}
                        count={familyDesignCounts.validation}
                        accentClass={FAMILY_META.validation.accent}
                    />
                    <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                        <PlotCard
                            title="pLDDT vs PAE"
                            description="Top-level validation landscape, colored by interface confidence."
                            hasData={buildScatter('plddt_overall', 'pae_overall', firstAvailableKey('iptm', 'protein_iptm')).length > 0}
                        >
                            <InspectablePlot
                                figureLabel="pLDDT vs PAE"
                                data={buildScatter('plddt_overall', 'pae_overall', firstAvailableKey('iptm', 'protein_iptm'))}
                                layout={make2DLayout('plddt_overall', 'pae_overall')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '320px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Validator RMSD vs Interface Agreement"
                            description="Validator structure agreement."
                            hasData={!!validatorRmsdKey && !!validatorAgreementKey && buildScatter(validatorRmsdKey, validatorAgreementKey, 'plddt_overall').length > 0}
                            emptyMessage="No paired RMSD/interface-agreement metrics yet."
                        >
                            {validatorRmsdKey && validatorAgreementKey ? (
                                <InspectablePlot
                                    figureLabel="Validator RMSD vs Interface Agreement"
                                    data={buildScatter(validatorRmsdKey, validatorAgreementKey, 'plddt_overall')}
                                    layout={make2DLayout(validatorRmsdKey, validatorAgreementKey)}
                                    config={DEFAULT_PLOT_CONFIG}
                                    style={{ width: '100%', height: '320px' }}
                                />
                            ) : null}
                        </PlotCard>

                        <PlotCard
                            title="Confidence Distribution"
                            description="High-level quality distribution for the active validator outputs."
                            hasData={buildHistogram(firstAvailableKey('conf_score', 'iptm', 'protein_iptm') || 'conf_score').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Confidence Distribution"
                                data={buildHistogram(firstAvailableKey('conf_score', 'iptm', 'protein_iptm') || 'conf_score')}
                                layout={{
                                    ...make2DLayout(firstAvailableKey('conf_score', 'iptm', 'protein_iptm') || 'conf_score', 'count', {
                                        yaxis: {
                                            title: { text: 'Count', font: { color: AXIS_COLOR } },
                                            gridcolor: GRID_COLOR,
                                            color: AXIS_COLOR,
                                            zeroline: false,
                                        },
                                    }),
                                }}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '320px' }}
                            />
                        </PlotCard>

                        {showAdvancedCharts && (
                            <PlotCard
                                title="Validation Correlation Matrix"
                                description="Cross-checks the main validation metrics that drive filtering and rerun decisions."
                                hasData={!!validationCorrelation}
                            >
                                {validationCorrelation ? (
                                    <InspectablePlot
                                        figureLabel="Validation Correlation Matrix"
                                        data={[{
                                            type: 'heatmap',
                                            z: validationCorrelation.matrix,
                                            x: validationCorrelation.labels,
                                            y: validationCorrelation.labels,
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
                                            margin: { l: 110, r: 30, t: 18, b: 110 },
                                            xaxis: { tickangle: -40, color: AXIS_COLOR },
                                            yaxis: { color: AXIS_COLOR },
                                        }}
                                        config={DEFAULT_PLOT_CONFIG}
                                        style={{ width: '100%', height: '320px' }}
                                    />
                                ) : null}
                            </PlotCard>
                        )}
                    </div>
                </section>
            )}

            {familyDesignCounts.boltzgen > 0 && (
                <section className="space-y-4">
                    <SectionHeader
                        title={FAMILY_META.boltzgen.title}
                        description={FAMILY_META.boltzgen.description}
                        count={familyDesignCounts.boltzgen}
                        accentClass={FAMILY_META.boltzgen.accent}
                    />
                    <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
                        <PlotCard
                            title="Confidence vs Affinity"
                            description="Front-end generator triage for BoltzGen cohorts before refinement or validator passes."
                            hasData={buildScatter('conf_score', 'affinity_score', 'binder_probability').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Confidence vs Affinity"
                                data={buildScatter('conf_score', 'affinity_score', 'binder_probability')}
                                layout={make2DLayout('conf_score', 'affinity_score')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Confidence Distribution"
                            description="Batch-level spread of BoltzGen confidence across the generated nanobody set."
                            hasData={buildHistogram(firstAvailableKey('conf_score', 'plddt_overall') || 'conf_score').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Confidence Distribution"
                                data={buildHistogram(firstAvailableKey('conf_score', 'plddt_overall') || 'conf_score')}
                                layout={make2DLayout(firstAvailableKey('conf_score', 'plddt_overall') || 'conf_score', 'count', {
                                    yaxis: {
                                        title: { text: 'Count', font: { color: AXIS_COLOR } },
                                        gridcolor: GRID_COLOR,
                                        color: AXIS_COLOR,
                                        zeroline: false,
                                    },
                                })}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Binder Size vs Confidence"
                            description="Checks whether the requested nanobody length envelope is staying inside the productive confidence band."
                            hasData={buildScatter('binder_length', firstAvailableKey('conf_score', 'plddt_overall') || 'plddt_overall', 'affinity_score').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Binder Size vs Confidence"
                                data={buildScatter('binder_length', firstAvailableKey('conf_score', 'plddt_overall') || 'plddt_overall', 'affinity_score')}
                                layout={make2DLayout('binder_length', firstAvailableKey('conf_score', 'plddt_overall') || 'plddt_overall')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>
                    </div>
                </section>
            )}

            {familyDesignCounts.rfantibody > 0 && (
                <section className="space-y-4">
                    <SectionHeader
                        title={FAMILY_META.rfantibody.title}
                        description={FAMILY_META.rfantibody.description}
                        count={familyDesignCounts.rfantibody}
                        accentClass={FAMILY_META.rfantibody.accent}
                    />
                    <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
                        <PlotCard
                            title="Epitope Contacts vs Distance"
                            description="The coarse RFantibody screen lives here: more contacts and shorter distance move designs in the right direction."
                            hasData={buildScatter('epitope_contact_count', firstAvailableKey('epitope_min_atom_distance', 'epitope_min_distance') || 'epitope_min_distance', 'target_contact_count').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Epitope Contacts vs Distance"
                                data={buildScatter('epitope_contact_count', firstAvailableKey('epitope_min_atom_distance', 'epitope_min_distance') || 'epitope_min_distance', 'target_contact_count')}
                                layout={make2DLayout('epitope_contact_count', firstAvailableKey('epitope_min_atom_distance', 'epitope_min_distance') || 'epitope_min_distance')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="Any-Target Contacts vs Epitope Distance"
                            description="Uses whole-target contact count on X, selected-epitope minimum distance on Y, and epitope contact count as the color channel."
                            hasData={buildScatter('target_contact_count', 'epitope_min_distance', 'epitope_contact_count').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="Any-Target Contacts vs Epitope Distance"
                                data={buildScatter('target_contact_count', 'epitope_min_distance', 'epitope_contact_count')}
                                layout={make2DLayout('target_contact_count', 'epitope_min_distance')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="ID Families by Epitope Distance"
                            description="Per-family epitope minimum distance on Y, colored by epitope contact count, with simplified ID labels on X."
                            hasData={buildCategoryScatter('backbone_id', 'epitope_min_distance', 'epitope_contact_count', (value) => `ID ${Math.round(value)}`).length > 0}
                            emptyMessage="No backbone-grouped epitope distance/contact metrics are available for these designs."
                        >
                            <InspectablePlot
                                figureLabel="ID Families by Epitope Distance"
                                data={buildCategoryScatter('backbone_id', 'epitope_min_distance', 'epitope_contact_count', (value) => `ID ${Math.round(value)}`)}
                                layout={{
                                    ...make2DLayout('backbone_id', 'epitope_min_distance', {
                                        xaxis: {
                                            title: { text: 'ID', font: { color: AXIS_COLOR } },
                                            color: AXIS_COLOR,
                                            tickangle: -25,
                                        },
                                        yaxis: {
                                            title: { text: getMetricLabel('epitope_min_distance'), font: { color: AXIS_COLOR } },
                                            gridcolor: GRID_COLOR,
                                            color: AXIS_COLOR,
                                            zeroline: false,
                                        },
                                        showlegend: false,
                                        margin: { l: 58, r: 18, t: 18, b: 88 },
                                    }),
                                }}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title={rfaOrientationX && rfaOrientationY ? 'Orientation Envelope' : 'Hotspot Coverage vs Distance'}
                            description={rfaOrientationX && rfaOrientationY
                                ? 'Automatically binds to persisted RFA pose-orientation keys when those metrics exist.'
                                : 'Stage-native hotspot coverage and hotspot-distance metrics from RFantibody screening/TRB metadata.'}
                            hasData={rfaOrientationX && rfaOrientationY
                                ? buildScatter(rfaOrientationX, rfaOrientationY, 'epitope_contact_count').length > 0
                                : !!rfaHotspotDistanceKey && buildScatter('rfa_hotspot_covered_count', rfaHotspotDistanceKey, 'target_contact_count').length > 0}
                            emptyMessage={rfaOrientationX && rfaOrientationY
                                ? 'No orientation metrics are persisted yet. Keys like orientation score, tilt angle, or hotspot alignment error will light this card up once ingested.'
                                : 'No hotspot coverage and hotspot-distance metrics were found for these RFantibody backbones.'}
                        >
                            {rfaOrientationX && rfaOrientationY ? (
                                <InspectablePlot
                                    figureLabel="Orientation Envelope"
                                    data={buildScatter(rfaOrientationX, rfaOrientationY, 'epitope_contact_count')}
                                    layout={make2DLayout(rfaOrientationX, rfaOrientationY)}
                                    config={DEFAULT_PLOT_CONFIG}
                                    style={{ width: '100%', height: '300px' }}
                                />
                            ) : rfaHotspotDistanceKey ? (
                                <InspectablePlot
                                    figureLabel="Hotspot Coverage vs Distance"
                                    data={buildScatter('rfa_hotspot_covered_count', rfaHotspotDistanceKey, 'target_contact_count')}
                                    layout={make2DLayout('rfa_hotspot_covered_count', rfaHotspotDistanceKey)}
                                    config={DEFAULT_PLOT_CONFIG}
                                    style={{ width: '100%', height: '300px' }}
                                />
                            ) : null}
                        </PlotCard>
                    </div>
                </section>
            )}

            {familyDesignCounts.fampnn > 0 && (
                <section className="space-y-4">
                    <SectionHeader
                        title={FAMILY_META.fampnn.title}
                        description={FAMILY_META.fampnn.description}
                        count={familyDesignCounts.fampnn}
                        accentClass={FAMILY_META.fampnn.accent}
                    />
                    <div className="grid grid-cols-1 gap-4 xl:grid-cols-3">
                        <PlotCard
                            title="PSCE Distribution"
                            description="Lower PSCE should sit closer to the structural sweet spot before validation."
                            hasData={buildHistogram('fampnn_psce').length > 0}
                        >
                            <InspectablePlot
                                figureLabel="PSCE Distribution"
                                data={buildHistogram('fampnn_psce')}
                                layout={make2DLayout('fampnn_psce', 'count', {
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
                            title="PSCE vs Validator Confidence"
                            description="Relates the FAMPNN sequence score to the confidence signal coming out of the validation loop."
                            hasData={buildScatter('fampnn_psce', firstAvailableKey('conf_score', 'plddt_overall') || 'plddt_overall', firstAvailableKey('iptm', 'protein_iptm')).length > 0}
                        >
                            <InspectablePlot
                                figureLabel="PSCE vs Validator Confidence"
                                data={buildScatter('fampnn_psce', firstAvailableKey('conf_score', 'plddt_overall') || 'plddt_overall', firstAvailableKey('iptm', 'protein_iptm'))}
                                layout={make2DLayout('fampnn_psce', firstAvailableKey('conf_score', 'plddt_overall') || 'plddt_overall')}
                                config={DEFAULT_PLOT_CONFIG}
                                style={{ width: '100%', height: '300px' }}
                            />
                        </PlotCard>

                        <PlotCard
                            title="PSCE vs Secondary Sequence Signal"
                            description="Hooks into flattened sidechain or residue-level FAMPNN summaries whenever those keys are present."
                            hasData={!!fampnnSecondaryKey && buildScatter('fampnn_psce', fampnnSecondaryKey, 'plddt_overall').length > 0}
                            emptyMessage="Only the aggregate PSCE is currently persisted for these designs."
                        >
                            {fampnnSecondaryKey ? (
                                <InspectablePlot
                                    figureLabel="PSCE vs Secondary Sequence Signal"
                                    data={buildScatter('fampnn_psce', fampnnSecondaryKey, 'plddt_overall')}
                                    layout={make2DLayout('fampnn_psce', fampnnSecondaryKey)}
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
