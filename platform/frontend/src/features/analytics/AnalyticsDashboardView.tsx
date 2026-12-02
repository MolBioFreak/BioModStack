import type { ComponentProps } from 'react';
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import Plot from 'react-plotly.js';
import { CohortAnalytics } from '../../components/CohortAnalytics';
import { PlotlyLab } from '../../components/PlotlyLab';
import { ScientificAnalytics } from '../../components/ScientificAnalytics';
import { StructurePredictionResults, isStandaloneStructurePrediction } from '../../components/StructurePredictionResults';
import { fetchDesignPlotlyMetrics } from '../../lib/api';
import { parseScientificPoint } from '../../lib/scientificAnalytics';
import {
    COLOR_SCALE_OPTIONS,
    DEFAULT_PLOT_CONFIG,
    type AnalyticsDashboardProps,
    type ColorScaleName,
} from './analyticsTypes';
import { AnalyticsFamilySectionsPrimary } from './AnalyticsFamilySectionsPrimary';
import { AnalyticsFamilySectionsSecondary, CrossFamilyCorrelationSection } from './AnalyticsFamilySectionsSecondary';
import { AnalyticsFocusedSummarySection, AnalyticsHeaderCard } from './AnalyticsHeaderAndFocus';
import { StructuralFollowupSection } from './StructuralFollowupSection';
import { useLegacyAnalyticsState } from './useLegacyAnalyticsState';

export function AnalyticsDashboard(props: AnalyticsDashboardProps & { nativeCohort?: ComponentProps<typeof CohortAnalytics> }) {
    if (props.nativeCohort) return <CohortAnalytics {...props.nativeCohort} />;
    if (isStandaloneStructurePrediction(props.modelId)) {
        return (
            <>
                <StructurePredictionResults {...props} structure={undefined} />
                <ScalarAnalyticsDisclosure {...props} />
            </>
        );
    }
    return <GovernedAnalyticsDashboard {...props} />;
}

function ScalarAnalyticsDisclosure(props: AnalyticsDashboardProps) {
    const [opened, setOpened] = useState(false);
    return (
        <details
            className="m-4 rounded-xl border border-[var(--border-color)] p-4"
            onToggle={event => { if (event.currentTarget.open) setOpened(true); }}
        >
            <summary>Metric comparisons and custom charts</summary>
            {opened && <GovernedAnalyticsDashboard {...props} />}
        </details>
    );
}

function GovernedAnalyticsDashboard(props: AnalyticsDashboardProps) {
    const { designs, jobId } = props;
    const ids = designs.map(design => design.id);
    const { data, isPending, error } = useQuery({
        queryKey: ['scientific-analytics-authority', jobId, ids.join(',')],
        queryFn: () => fetchDesignPlotlyMetrics(jobId!, { include_children: true, design_ids: ids, limit: ids.length }).then(response => response.data),
        enabled: Boolean(jobId && ids.length),
    });
    if (!jobId || !ids.length) return <LegacyAnalyticsDashboard {...props} />;
    if (error) return <div role="alert">Scientific analytics unavailable: {error.message}</div>;
    if (isPending || !data) return <div role="status">Loading scientific metric authority…</div>;
    const scientific = data.points.filter(point => point.contract_revision === 1).map(parseScientificPoint);
    if (!scientific.length) return <LegacyAnalyticsDashboard {...props} />;
    const legacyIds = new Set(data.points.filter(point => point.contract_revision == null).map(point => point.id));
    return (
        <>
            {props.loadedDesignCount != null && designs.length < props.loadedDesignCount && (
                <p role="status" className="rounded-lg border border-[var(--border-color)] bg-[var(--bg-secondary)] p-3 text-sm text-[var(--text-secondary)]">
                    Charts show {designs.length} of {props.loadedDesignCount} loaded results. Statistics describe this chart selection.
                </p>
            )}
            <ScientificAnalytics jobId={jobId} points={scientific} cohorts={data.scientific_cohorts ?? []} />
            {legacyIds.size > 0 && (
                <section aria-label="Historical analytics">
                    <h2>Historical analytics — legacy interpretation</h2>
                    <LegacyAnalyticsDashboard {...props} designs={designs.filter(design => legacyIds.has(design.id))} />
                </section>
            )}
        </>
    );
}

function LegacyAnalyticsDashboard(props: AnalyticsDashboardProps) {
    const { designs, jobName, jobId } = props;
    const state = useLegacyAnalyticsState(props);

    if (!designs.length) {
        return (
            <div className="flex h-64 items-center justify-center rounded-2xl border border-slate-800 bg-slate-900/40 text-slate-500">
                No designs available for analysis.
            </div>
        );
    }

    return (
        <div className="space-y-8 p-4">
            <AnalyticsHeaderCard jobName={jobName} jobId={jobId} designCount={designs.length} state={state} />
            {state.showStructuralFollowupSection && <StructuralFollowupSection state={state} />}
            <AnalyticsFocusedSummarySection designCount={designs.length} state={state} />
            <AnalyticsFamilySectionsPrimary state={state} />
            <AnalyticsFamilySectionsSecondary state={state} />
            {state.showPlotlyLab && (
                <PlotlyLab
                    keys={state.availableMetricKeys}
                    getMetricLabel={state.getMetricLabel}
                    palette={state.colorScale}
                    onPalette={value => state.setColorScale(value as ColorScaleName)}
                    reverse={state.reverseColorScale}
                    onReverse={state.setReverseColorScale}
                    palettes={COLOR_SCALE_OPTIONS.map(option => option.value)}
                    axes2d={{
                        x: state.custom2dX, y: state.custom2dY, color: state.custom2dColor,
                        onX: state.setCustom2dX, onY: state.setCustom2dY, onColor: state.setCustom2dColor,
                    }}
                    axes3d={{
                        x: state.custom3dX, y: state.custom3dY, z: state.custom3dZ, color: state.custom3dColor,
                        onX: state.setCustom3dX, onY: state.setCustom3dY, onZ: state.setCustom3dZ, onColor: state.setCustom3dColor,
                    }}
                    plot2d={
                        <Plot
                            data={state.builders.buildScatter(state.custom2dX, state.custom2dY, state.custom2dColor)}
                            layout={state.builders.make2DLayout(state.custom2dX, state.custom2dY)}
                            config={DEFAULT_PLOT_CONFIG}
                            style={{ width: '100%', height: '360px' }}
                        />
                    }
                    plot3d={
                        <Plot
                            data={state.builders.build3DScatter(state.custom3dX, state.custom3dY, state.custom3dZ, state.custom3dColor)}
                            layout={state.builders.make3DLayout(state.custom3dX, state.custom3dY, state.custom3dZ)}
                            config={DEFAULT_PLOT_CONFIG}
                            style={{ width: '100%', height: '420px' }}
                        />
                    }
                />
            )}
            <CrossFamilyCorrelationSection state={state} />
        </div>
    );
}

export default AnalyticsDashboard;
