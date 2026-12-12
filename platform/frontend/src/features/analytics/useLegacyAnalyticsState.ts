import { useCallback, useEffect, useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { CorrelationRecomputeOptions, SummaryRecomputeOptions } from '../../components/StatsPanelControls';
import {
    fetchDesignPlotlyMetrics,
    fetchJobAnalytics,
    fetchJobAnalysis,
    triggerJobAnalysis,
    type CorrelationMatrix,
    type Design,
} from '../../lib/api';
import type { AnalysisLens } from '../../components/designOutputSource';
import { supportsViewerCapability } from '../../lib/resultCapabilities';
import {
    ANALYSIS_LENS_ORDER,
    CORE_METRICS,
    DEFAULT_POINT_SIZE,
    FAMILY_META,
    hashColor,
    inferMetricFamily,
    LENS_DEFAULT_METRICS,
    pickAvailableMetric,
    resolveLensPrimaryMetricDescription,
    resolveLensPrimaryMetricKey,
    toMetricLabel,
    type AnalyticsDashboardProps,
    type ColorScaleName,
    type MetricFamily,
    type MetricOption,
} from './analyticsTypes';
import { createAnalyticsPlotBuilders } from './analyticsPlotBuilders';
import { useDesignStructuralAnalysis } from './useDesignStructuralAnalysis';

export function useLegacyAnalyticsState({
    designs,
    jobId,
    preferredAnalysisLens = 'auto',
    loadedDesignCount,
}: AnalyticsDashboardProps) {
    const queryClient = useQueryClient();
    const [colorScale, setColorScale] = useState<ColorScaleName>('Viridis');
    const [reverseColorScale, setReverseColorScale] = useState(false);
    const [pointSize, setPointSize] = useState(DEFAULT_POINT_SIZE);
    const [analysisLensOverride, setAnalysisLensOverride] = useState<AnalysisLens | 'auto'>('auto');
    const [showAdvancedCharts, setShowAdvancedCharts] = useState(false);
    const [showPlotlyLab, setShowPlotlyLab] = useState(false);
    const sourceDesignCount = loadedDesignCount ?? designs.length;
    const isDesignSampled = designs.length < sourceDesignCount;
    const baseSortedDesigns = useMemo(
        () => [...designs].sort((left, right) => (right.plddt_overall ?? right.conf_score ?? 0) - (left.plddt_overall ?? left.conf_score ?? 0)),
        [designs],
    );
    const [selectedDesignId, setSelectedDesignId] = useState<string>('');
    const [designPickerQuery, setDesignPickerQuery] = useState('');
    const [custom2dX, setCustom2dX] = useState<string>('plddt_overall');
    const [custom2dY, setCustom2dY] = useState<string>('pae_overall');
    const [custom2dColor, setCustom2dColor] = useState<string>('iptm');
    const [custom3dX, setCustom3dX] = useState<string>('plddt_overall');
    const [custom3dY, setCustom3dY] = useState<string>('iptm');
    const [custom3dZ, setCustom3dZ] = useState<string>('pae_overall');
    const [custom3dColor, setCustom3dColor] = useState<string>('conf_score');
    const analyticsDesignIds = useMemo(() => designs.map((design) => design.id), [designs]);
    const analyticsDesignIdsKey = useMemo(() => analyticsDesignIds.join(','), [analyticsDesignIds]);

    const { data: jobAnalyticsData, isError: jobAnalyticsError } = useQuery({
        queryKey: ['job-analytics', jobId],
        queryFn: () => (jobId ? fetchJobAnalytics(jobId).then((response) => response.data) : null),
        enabled: Boolean(jobId),
        retry: false,
        refetchInterval: q => ['queued', 'running'].includes(q.state.data?.stats_status ?? '') ? 1500 : false,
        staleTime: 30_000,
    });

    const { data: storedCorrelationRun, isError: correlationRunError } = useQuery({
        queryKey: ['job-analysis', jobId, 'job_correlation_matrix'],
        queryFn: () => (jobId ? fetchJobAnalysis<CorrelationMatrix>(jobId, 'job_correlation_matrix', { include_children: true }).then((response) => response.data) : null),
        enabled: Boolean(jobId && showAdvancedCharts),
        retry: false,
        refetchInterval: q => ['queued', 'running'].includes(q.state.data?.status ?? '') ? 1500 : false,
        staleTime: 30_000,
    });

    const recomputeJobSummary = useMutation({
        mutationFn: (options: SummaryRecomputeOptions) =>
            triggerJobAnalysis(jobId!, 'job_metric_summary', {
                include_children: true,
                histogram_bins: options.histogram_bins,
                shared_bins: options.shared_bins,
            }, true).then((response) => response.data),
        onSuccess: () => {
            void queryClient.invalidateQueries({ queryKey: ['job-analytics', jobId] });
            void queryClient.invalidateQueries({ queryKey: ['job-analysis', jobId, 'job_metric_summary'] });
        },
    });

    const recomputeJobCorrelation = useMutation({
        mutationFn: (options: CorrelationRecomputeOptions) =>
            triggerJobAnalysis<CorrelationMatrix>(jobId!, 'job_correlation_matrix', {
                include_children: true,
                method: options.method,
                p_adjust_method: options.p_adjust_method,
            }, true).then((response) => response.data),
        onSuccess: (updated) => {
            queryClient.setQueryData(['job-analysis', jobId, 'job_correlation_matrix'], updated);
            void queryClient.invalidateQueries({ queryKey: ['job-analysis', jobId, 'job_correlation_matrix'] });
        },
    });

    const { data: plotlyMetricsData } = useQuery({
        queryKey: ['analytics-plotly-metrics', jobId, analyticsDesignIdsKey],
        queryFn: () => (
            jobId && analyticsDesignIds.length
                ? fetchDesignPlotlyMetrics(jobId, {
                    include_children: true,
                    limit: analyticsDesignIds.length,
                    design_ids: analyticsDesignIds,
                }).then((response) => response.data)
                : null
        ),
        enabled: !!jobId && analyticsDesignIds.length > 0,
        staleTime: 60_000,
    });

    const plotlyMetricsByDesign = useMemo(() => {
        const mapped = new Map<string, Record<string, number>>();
        for (const point of plotlyMetricsData?.points || []) {
            mapped.set(point.id, point.metrics || {});
        }
        return mapped;
    }, [plotlyMetricsData]);

    const metricOptions = useMemo(() => {
        const merged = new Map<string, MetricOption>();
        for (const option of CORE_METRICS) {
            merged.set(option.key, option);
        }
        for (const key of plotlyMetricsData?.metric_keys || []) {
            if (!merged.has(key)) {
                const metadata = plotlyMetricsData?.metric_metadata?.[key];
                merged.set(key, {
                    key,
                    label: metadata?.label || toMetricLabel(key),
                    color: metadata?.color || hashColor(key),
                    family: inferMetricFamily(key),
                });
            }
        }
        return Array.from(merged.values());
    }, [plotlyMetricsData]);

    const metricLookup = useMemo(() => new Map(metricOptions.map((option) => [option.key, option])), [metricOptions]);

    const getMetricValue = useCallback((design: Design, key: string): number | null => {
        const normalizedKey = key.trim().toLowerCase();
        const isNativeInterchainMetric =
            normalizedKey === 'iptm' ||
            normalizedKey === 'protein_iptm' ||
            normalizedKey === 'ligand_iptm' ||
            normalizedKey === 'pair_chains_iptm' ||
            normalizedKey === 'ipsae' ||
            normalizedKey === 'ipsae_min' ||
            normalizedKey === 'ipsae_binder_to_target' ||
            normalizedKey === 'ipsae_target_to_binder' ||
            normalizedKey === 'ipsae_d0chn' ||
            normalizedKey === 'ipsae_d0dom' ||
            normalizedKey === 'pdockq' ||
            normalizedKey === 'pdockq2' ||
            normalizedKey === 'lis' ||
            normalizedKey === 'ranking_score' ||
            normalizedKey === 'buried_sasa' ||
            normalizedKey === 'interface_ddg';
        if (
            !isNativeInterchainMetric
            && /(binder|interface|interaction|iptm|ipsae|affinity|epitope|target_(contact|distance)|hotspot)/.test(normalizedKey)
            && !supportsViewerCapability(design, 'complex_interface_metrics')
        ) return null;
        if (
            /(cdr_|antibody|rfa_|frustration)/.test(normalizedKey)
            && !supportsViewerCapability(design, 'antibody_backbone_metrics')
        ) return null;
        if (
            /(maturation|ppiflow|selected_loop)/.test(normalizedKey)
            && !supportsViewerCapability(design, 'ppiflow_maturation_metrics')
        ) return null;
        if (
            /(fampnn|mpnn)/.test(normalizedKey)
            && !supportsViewerCapability(design, 'sequence_design_metrics')
        ) return null;
        if (key === 'screening_passed') {
            if (!design.screening_reason) return null;
            return design.screening_reason.trim().toLowerCase() === 'passed' ? 1 : 0;
        }

        const direct = (design as unknown as Record<string, unknown>)[key];
        if (typeof direct === 'number' && Number.isFinite(direct)) return direct;
        if (typeof direct === 'boolean') return direct ? 1 : 0;

        if (design.normalized_metrics && typeof design.normalized_metrics === 'object') {
            for (const nsMetrics of Object.values(design.normalized_metrics)) {
                if (!nsMetrics || typeof nsMetrics !== 'object') continue;
                const candidate = (nsMetrics as Record<string, unknown>)[key];
                if (typeof candidate === 'number' && Number.isFinite(candidate)) return candidate;
            }
        }

        const flattened = plotlyMetricsByDesign.get(design.id)?.[key];
        if (typeof flattened === 'number' && Number.isFinite(flattened)) return flattened;

        return null;
    }, [plotlyMetricsByDesign]);

    const metricCounts = useMemo(() => {
        const counts = new Map<string, number>();
        for (const option of metricOptions) {
            counts.set(option.key, 0);
        }
        for (const design of designs) {
            for (const option of metricOptions) {
                if (getMetricValue(design, option.key) != null) {
                    counts.set(option.key, (counts.get(option.key) || 0) + 1);
                }
            }
        }
        return counts;
    }, [designs, getMetricValue, metricOptions]);

    const hasMetricData = useCallback((key: string | null | undefined): key is string => !!key && (metricCounts.get(key) || 0) > 0, [metricCounts]);
    const getMetricLabel = (key: string) => metricLookup.get(key)?.label || toMetricLabel(key);

    const designLensById = useMemo(
        () => new Map(
            baseSortedDesigns.map((design) => {
                const contractId = String(design.analysis_contract_id || design.review_profile_id || '').trim().toLowerCase();
                const lens: AnalysisLens | null = contractId === 'antibody_backbone_v1'
                    ? 'rfantibody'
                    : contractId === 'ppiflow_maturation_v1'
                        ? 'ppiflow'
                        : contractId === 'de_novo_generation_v1'
                            ? 'boltzgen'
                            : contractId === 'sequence_design_v1'
                                ? 'fampnn'
                                : contractId === 'structure_prediction_v1' || contractId === 'protein_local_redesign_validation_v1'
                                    ? 'validation'
                                    : null;
                return [design.id, lens] as const;
            }),
        ),
        [baseSortedDesigns],
    );

    const familyMetricKeys = useMemo(() => {
        const mapped: Record<Exclude<MetricFamily, 'dynamic'>, string[]> = {
            validation: [],
            rfantibody: [],
            boltzgen: [],
            fampnn: [],
            caliby: [],
            ppiflow: [],
            pytorch_frustratometer: [],
            protenix: [],
        };
        for (const option of metricOptions) {
            if (option.family === 'dynamic') continue;
            if (!hasMetricData(option.key)) continue;
            mapped[option.family].push(option.key);
        }
        return mapped;
    }, [metricOptions, hasMetricData]);

    const familyDesignCounts = useMemo(() => {
        const counts: Record<Exclude<MetricFamily, 'dynamic'>, number> = {
            validation: 0,
            rfantibody: 0,
            boltzgen: 0,
            fampnn: 0,
            caliby: 0,
            ppiflow: 0,
            pytorch_frustratometer: 0,
            protenix: 0,
        };
        for (const design of designs) {
            const lens = designLensById.get(design.id);
            if (!lens) continue;
            counts[lens] += 1;
        }
        return counts;
    }, [designLensById, designs]);

    const availableMetricKeys = useMemo(
        () => metricOptions.filter((option) => hasMetricData(option.key)).map((option) => option.key),
        [metricOptions, hasMetricData],
    );

    const rankedAvailableAnalysisLenses = useMemo(
        () => ANALYSIS_LENS_ORDER
            .filter((lens) => familyDesignCounts[lens] > 0)
            .sort((left, right) => (
                familyDesignCounts[right] - familyDesignCounts[left]
                || familyMetricKeys[right].length - familyMetricKeys[left].length
                || ANALYSIS_LENS_ORDER.indexOf(left) - ANALYSIS_LENS_ORDER.indexOf(right)
            )),
        [familyDesignCounts, familyMetricKeys],
    );

    const autoDetectedAnalysisLens = useMemo(() => {
        if (preferredAnalysisLens !== 'auto' && familyDesignCounts[preferredAnalysisLens] > 0) {
            return preferredAnalysisLens;
        }
        return rankedAvailableAnalysisLenses[0] || 'validation';
    }, [familyDesignCounts, preferredAnalysisLens, rankedAvailableAnalysisLenses]);

    const resolvedAnalysisLens = analysisLensOverride === 'auto' ? autoDetectedAnalysisLens : analysisLensOverride;
    const resolvedColorScale = reverseColorScale ? `${colorScale}_r` : colorScale;

    const orderedLensSummary = useMemo(() => {
        if (!rankedAvailableAnalysisLenses.includes(resolvedAnalysisLens)) {
            return rankedAvailableAnalysisLenses;
        }
        return [
            resolvedAnalysisLens,
            ...rankedAvailableAnalysisLenses.filter((lens) => lens !== resolvedAnalysisLens),
        ];
    }, [rankedAvailableAnalysisLenses, resolvedAnalysisLens]);

    const lensPrioritizedDesigns = useMemo(() => {
        const matching = baseSortedDesigns.filter((design) => designLensById.get(design.id) === resolvedAnalysisLens);
        const others = baseSortedDesigns.filter((design) => designLensById.get(design.id) !== resolvedAnalysisLens);
        return matching.length ? [...matching, ...others] : baseSortedDesigns;
    }, [baseSortedDesigns, designLensById, resolvedAnalysisLens]);

    useEffect(() => {
        setAnalysisLensOverride('auto');
        setShowAdvancedCharts(false);
        setDesignPickerQuery('');
    }, [jobId, preferredAnalysisLens]);

    useEffect(() => {
        if (!lensPrioritizedDesigns.length) {
            if (selectedDesignId) setSelectedDesignId('');
            return;
        }
        if (!selectedDesignId || !baseSortedDesigns.some((design) => design.id === selectedDesignId)) {
            setSelectedDesignId(lensPrioritizedDesigns[0]?.id ?? '');
        }
    }, [baseSortedDesigns, lensPrioritizedDesigns, selectedDesignId]);

    const activeDesignId = selectedDesignId || lensPrioritizedDesigns[0]?.id || baseSortedDesigns[0]?.id || '';
    const activeDesign = baseSortedDesigns.find((design) => design.id === activeDesignId) ?? null;
    const structural = useDesignStructuralAnalysis(activeDesignId, activeDesign);

    const normalizedDesignPickerQuery = designPickerQuery.trim().toLowerCase();
    const matchedLensDesigns = useMemo(() => {
        if (!normalizedDesignPickerQuery) return lensPrioritizedDesigns;
        return lensPrioritizedDesigns.filter((design) => {
            const haystack = `${design.name} ${design.id}`.toLowerCase();
            return haystack.includes(normalizedDesignPickerQuery);
        });
    }, [lensPrioritizedDesigns, normalizedDesignPickerQuery]);
    const designPickerOptions = useMemo(() => {
        if (matchedLensDesigns.length > 0 || !activeDesignId) return matchedLensDesigns;
        const current = lensPrioritizedDesigns.find((design) => design.id === activeDesignId);
        return current ? [current] : [];
    }, [activeDesignId, lensPrioritizedDesigns, matchedLensDesigns]);
    const designPickerMatchCount = normalizedDesignPickerQuery ? matchedLensDesigns.length : lensPrioritizedDesigns.length;
    const formattedPointSize = Number.isInteger(pointSize) ? pointSize.toFixed(0) : pointSize.toFixed(1);

    useEffect(() => {
        if (!availableMetricKeys.length) return;
        const defaults = LENS_DEFAULT_METRICS[resolvedAnalysisLens];
        setCustom2dX(pickAvailableMetric([defaults.custom2d[0], 'plddt_overall', 'conf_score'], availableMetricKeys, 0));
        setCustom2dY(pickAvailableMetric([defaults.custom2d[1], 'pae_overall', 'iptm'], availableMetricKeys, 1));
        setCustom2dColor(pickAvailableMetric([defaults.custom2d[2], 'iptm', 'protein_iptm', 'conf_score'], availableMetricKeys, 2));
        setCustom3dX(pickAvailableMetric([defaults.custom3d[0], defaults.custom2d[0], 'plddt_overall'], availableMetricKeys, 0));
        setCustom3dY(pickAvailableMetric([defaults.custom3d[1], defaults.custom2d[1], 'iptm'], availableMetricKeys, 1));
        setCustom3dZ(pickAvailableMetric([defaults.custom3d[2], defaults.custom2d[2], 'pae_overall'], availableMetricKeys, 2));
        setCustom3dColor(pickAvailableMetric([defaults.custom3d[3], 'conf_score', 'iptm'], availableMetricKeys, 3));
    }, [availableMetricKeys, resolvedAnalysisLens]);

    const firstAvailableKey = (...candidates: Array<string | null | undefined>) => {
        for (const candidate of candidates) {
            if (hasMetricData(candidate)) return candidate;
        }
        return null;
    };
    const firstMatchingKey = (matcher: RegExp) => {
        const option = metricOptions.find((item) => hasMetricData(item.key) && matcher.test(item.key));
        return option?.key ?? null;
    };

    const validatorAgreementKey = firstAvailableKey('ipsae', 'ip_sae', 'ipsae_mean', 'ip_sae_mean', 'protein_iptm', 'iptm');
    const validatorRmsdKey = firstAvailableKey('protenix_overall_rmsd', 'boltz_overall_rmsd', 'rmsd_overall');
    const rfaOrientationX = firstMatchingKey(/orientation|tilt|rotation|angle|dihedral|azimuth/i);
    const rfaOrientationY = firstMatchingKey(/orientation_error|hotspot_alignment|pose_error|polar|angle/i);
    const fampnnSecondaryKey = firstAvailableKey('fampnn_max_residue_psce', 'fampnn_max_residue_psce_mean', 'fampnn_min_residue_psce', 'chain_avg_psce_mean', 'mpnn_score');
    const protenixDisorderKey = firstAvailableKey('disorder', 'full_disorder_prob_mean', 'disorder_prob_mean_mean');
    const protenixRecycleKey = firstAvailableKey('num_recycles');
    const lensPrimaryMetricKey = resolveLensPrimaryMetricKey(resolvedAnalysisLens, firstAvailableKey);
    const lensPrimaryMetricDescription = resolveLensPrimaryMetricDescription(resolvedAnalysisLens);
    const rfaHotspotDistanceKey = firstAvailableKey('rfa_hotspot_min_distance', 'rfa_hotspot_avg_min_distance', 'epitope_centroid_distance');

    const getLensPickerMetricLabel = (design: Design): string | null => {
        if (resolvedAnalysisLens === 'rfantibody') {
            const contacts = getMetricValue(design, 'target_contact_count') ?? getMetricValue(design, 'epitope_contact_count');
            const distance = getMetricValue(design, 'target_min_distance') ?? getMetricValue(design, 'epitope_min_distance');
            if (contacts != null || distance != null) {
                return `${contacts != null ? `${contacts.toFixed(0)} cts` : '—'}${distance != null ? ` • ${distance.toFixed(1)} A` : ''}`;
            }
        }
        if (lensPrimaryMetricKey) {
            const value = getMetricValue(design, lensPrimaryMetricKey);
            if (value != null) return `${getMetricLabel(lensPrimaryMetricKey)} ${value.toFixed(2)}`;
        }
        if (design.plddt_overall != null) return `pLDDT ${design.plddt_overall.toFixed(1)}`;
        if (design.conf_score != null) return `Confidence ${design.conf_score.toFixed(2)}`;
        return null;
    };

    const builders = createAnalyticsPlotBuilders({
        designs,
        getMetricValue,
        getMetricLabel,
        metricLookup,
        resolvedColorScale,
        pointSize,
        jobAnalyticsData,
        storedCorrelationRun,
        designLensById,
    });

    const validationCorrelation = showAdvancedCharts ? builders.buildCorrelationMatrix([
        'plddt_overall', 'pae_overall', 'iptm', validatorAgreementKey || '', 'conf_score', validatorRmsdKey || '',
    ].filter(Boolean)) : null;
    const crossFamilyCorrelation = showAdvancedCharts ? builders.buildCorrelationMatrix([
        'binder_length', 'cdr_h1_length', 'cdr_h2_length', 'cdr_h3_length',
        'cdr_l1_length', 'cdr_l2_length', 'cdr_l3_length', 'rog',
        'epitope_contact_count', 'epitope_min_distance', 'target_contact_count',
        'target_min_distance', 'epitope_centroid_distance', 'rfa_hotspot_covered_count',
    ]) : null;

    const focusMeta = FAMILY_META[resolvedAnalysisLens];
    const focusDescription = analysisLensOverride === 'auto'
        ? `Auto-focused on ${focusMeta.title.toLowerCase()} from the current job context and detected output mix.`
        : `Manually pinned to ${focusMeta.title.toLowerCase()}. Auto currently prefers ${FAMILY_META[autoDetectedAnalysisLens].title.toLowerCase()}.`;
    const focusMetricPreview = familyMetricKeys[resolvedAnalysisLens].slice(0, 8);
    const showStructuralFollowupSection = !!activeDesignId
        && (resolvedAnalysisLens === 'validation' || resolvedAnalysisLens === 'protenix');

    return {
        colorScale, setColorScale,
        reverseColorScale, setReverseColorScale,
        pointSize, setPointSize, formattedPointSize,
        analysisLensOverride, setAnalysisLensOverride,
        showAdvancedCharts, setShowAdvancedCharts,
        showPlotlyLab, setShowPlotlyLab,
        sourceDesignCount, isDesignSampled,
        selectedDesignId, setSelectedDesignId,
        designPickerQuery, setDesignPickerQuery,
        custom2dX, setCustom2dX, custom2dY, setCustom2dY, custom2dColor, setCustom2dColor,
        custom3dX, setCustom3dX, custom3dY, setCustom3dY, custom3dZ, setCustom3dZ, custom3dColor, setCustom3dColor,
        jobAnalyticsData, jobAnalyticsError,
        storedCorrelationRun, correlationRunError,
        recomputeJobSummary, recomputeJobCorrelation,
        getMetricLabel, firstAvailableKey,
        familyMetricKeys, familyDesignCounts, availableMetricKeys,
        rankedAvailableAnalysisLenses, autoDetectedAnalysisLens, resolvedAnalysisLens, orderedLensSummary,
        activeDesignId, designPickerOptions, designPickerMatchCount, getLensPickerMetricLabel,
        structural, builders,
        validatorAgreementKey, validatorRmsdKey, rfaOrientationX, rfaOrientationY,
        fampnnSecondaryKey, protenixDisorderKey, protenixRecycleKey, rfaHotspotDistanceKey,
        lensPrimaryMetricKey, lensPrimaryMetricDescription,
        validationCorrelation, crossFamilyCorrelation,
        focusMeta, focusDescription, focusMetricPreview, showStructuralFollowupSection,
    };
}

export type LegacyAnalyticsState = ReturnType<typeof useLegacyAnalyticsState>;
