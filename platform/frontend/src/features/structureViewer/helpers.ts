import type { Data, Layout } from 'plotly.js';
import { plddtBandColor } from '../../structureViewer/metrics/nativeConfidenceLayer';
import type {
    Design,
    FampnnPsceChainMetric,
    PersistedAnalysisRun,
    RfLoopMetric,
    RfLoopMetrics,
    RfScopeHeadlineMetrics,
    RfScreeningScope,
} from '../../lib/api';
import { inferDesignAnalysisLens, inferDesignOutputSource, getValidationOutputLabel } from '../../components/designOutputSource';

type DesignAnalysisLens = ReturnType<typeof inferDesignAnalysisLens>;
import {
    buildStructureViewerSummaryCards,
    type PlddtResidueMaskPoint,
    type StructureViewerSummaryCardSpec,
} from '../../components/structureViewerSemantics.js';
import type { StructureMetricCard } from './types';

export const normalizeRfScreeningScope = (value: unknown): RfScreeningScope | null =>
    value === 'whole_antibody' ? 'whole_antibody' : (value === 'cdr_loops' ? 'cdr_loops' : null);

export const RF_SCOPE_LABELS: Record<RfScreeningScope, { short: string; target: string; epitope: string; distance: string }> = {
    cdr_loops: {
        short: 'CDR Loops',
        target: 'CDR-Target Contacts',
        epitope: 'CDR-Epitope Contacts',
        distance: 'CDR-Target Dist',
    },
    whole_antibody: {
        short: 'Whole Antibody',
        target: 'Whole-Ab Target Contacts',
        epitope: 'Whole-Ab Epitope Contacts',
        distance: 'Whole-Ab Target Dist',
    },
};

export const coerceRfLoopMetrics = (value: unknown): RfLoopMetrics | null => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    return value as RfLoopMetrics;
};

export const getRfLoopSummary = (design: Design | null | undefined): Record<string, unknown> | null => {
    const metrics = coerceRfLoopMetrics(design?.rfa_loop_metrics);
    const summary = metrics?._screening;
    return summary && typeof summary === 'object' && !Array.isArray(summary) ? summary as Record<string, unknown> : null;
};

export const getRfHeadlineMetricValue = (
    design: Design | null | undefined,
    scope: RfScreeningScope,
    key: keyof RfScopeHeadlineMetrics,
): number | null => {
    const summary = getRfLoopSummary(design);
    const headlineMetrics = summary?.headline_metrics_by_scope;
    if (headlineMetrics && typeof headlineMetrics === 'object' && !Array.isArray(headlineMetrics)) {
        const scopedMetrics = (headlineMetrics as Record<string, unknown>)[scope];
        if (scopedMetrics && typeof scopedMetrics === 'object' && !Array.isArray(scopedMetrics)) {
            const value = (scopedMetrics as RfScopeHeadlineMetrics)[key];
            if (typeof value === 'number' && Number.isFinite(value)) return value;
        }
    }
    const fallback = design ? (design as unknown as Record<string, unknown>)[key] : null;
    return typeof fallback === 'number' && Number.isFinite(fallback) ? fallback : null;
};

export const getRfLoopEntries = (design: Design | null | undefined): Array<{ loopId: string; metrics: RfLoopMetric }> => {
    const metrics = coerceRfLoopMetrics(design?.rfa_loop_metrics);
    if (!metrics) return [];
    return Object.entries(metrics)
        .filter(([loopId, value]) => /^[HL][123]$/.test(loopId) && value && typeof value === 'object' && !Array.isArray(value))
        .map(([loopId, value]) => ({ loopId, metrics: value as RfLoopMetric }))
        .sort((a, b) => a.loopId.localeCompare(b.loopId));
};

export function getDesignOriginLabel(design: Design | null | undefined): string | null {
    const source = inferDesignOutputSource(design || {});
    if (source === 'validation') {
        const validationLabel = getValidationOutputLabel(design || {});
        return validationLabel === 'Validation' ? 'Validation' : `${validationLabel} Validation`;
    }
    if (source === 'boltzgen') {
        return 'BoltzGen Candidate';
    }
    if (source === 'fampnn') {
        return 'FAMPNN Candidate';
    }
    if (source === 'esmfold2') {
        return 'ESMFold2 Prediction';
    }
    if (source === 'rfantibody') {
        return 'RFantibody Backbone';
    }
    return null;
}

export function formatStructureValidationName(design: Design | null | undefined): string | null {
    const rawName = typeof design?.name === 'string' ? design.name.trim() : '';
    if (!rawName) return null;

    const sourceName = typeof design?.source_design_name === 'string' && design.source_design_name.trim()
        ? design.source_design_name.trim()
        : '';

    const base = sourceName || rawName.replace(/^(variant_\d+)_\1_model_\d+$/i, '$1');
    const variantMatch = base.match(/^variant_(\d+)$/i);
    const readableBase = variantMatch
        ? `Variant ${variantMatch[1]}`
        : base
            .replace(/^rbx1[_-]/i, 'RBX1 ')
            .replace(/[_-]+/g, ' ')
            .replace(/\b([a-z])/g, (match) => match.toUpperCase());

    const modelMatch = rawName.match(/_model_(\d+)$/i);
    if (modelMatch) return `${readableBase} • Model ${modelMatch[1]}`;

    const sampleMatch = rawName.match(/(?:_sample_(\d+)|_sample(\d+))$/i);
    if (sampleMatch) {
        const sampleIndex = sampleMatch[1] ?? sampleMatch[2];
        return `${readableBase} • Sample ${sampleIndex}`;
    }

    return readableBase;
}

export const plddtColor = plddtBandColor;
export const CHAIN_ACCENT_COLORS = ['#3b82f6', '#10b981', '#f59e0b', '#ef4444', '#8b5cf6'];
export const LEGACY_ANALYTICS_ENABLED = false;
export const residueColorKey = (chainId: string, residueNumber: number): string => `${chainId}:${residueNumber}`;

export function fampnnPsceColor(value: number): { r: number; g: number; b: number } {
    if (value <= 0.9) return { r: 52, g: 211, b: 153 };
    if (value <= 1.2) return { r: 56, g: 189, b: 248 };
    if (value <= 1.6) return { r: 245, g: 158, b: 11 };
    return { r: 244, g: 114, b: 182 };
}

export function fampnnPsceColorHex(value: number): string {
    const color = fampnnPsceColor(value);
    return `rgb(${color.r}, ${color.g}, ${color.b})`;
}

export function fampnnPsceTierLabel(value: number): string {
    if (value <= 0.9) return 'Excellent';
    if (value <= 1.2) return 'Good';
    if (value <= 1.6) return 'Moderate';
    return 'Review';
}

export function formatMetricValue(value: number | null | undefined, digits = 1, suffix = ''): string {
    if (typeof value !== 'number' || !Number.isFinite(value)) return '—';
    return `${value.toFixed(digits)}${suffix}`;
}

export function formatAnalysisStatus(status: PersistedAnalysisRun<unknown>['status'] | undefined | null): string {
    if (status === 'completed') return 'Cached';
    if (status === 'running') return 'Running';
    if (status === 'queued') return 'Queued';
    if (status === 'failed') return 'Failed';
    return 'Not computed';
}

export const asRecord = (value: unknown): Record<string, unknown> | null => (
    value && typeof value === 'object' && !Array.isArray(value)
        ? value as Record<string, unknown>
        : null
);

export const getFampnnPayload = (design: Design | null | undefined): Record<string, unknown> | null => (
    asRecord(asRecord(design?.provenance)?.fampnn)
    ?? asRecord(asRecord(asRecord(design?.provenance)?.ppiflow)?.fampnn)
    ?? asRecord(asRecord(design?.confidence_metrics)?.fampnn)
);

export const getFampnnScalar = (payload: Record<string, unknown> | null, ...keys: string[]): number | null => {
    for (const key of keys) {
        const value = payload?.[key];
        if (typeof value === 'number' && Number.isFinite(value)) return value;
    }
    return null;
};

export function extractRfaConfidenceScope(
    selectedDesign: Design | null | undefined,
    designLens: DesignAnalysisLens | null,
): Record<string, unknown> | null {
    if (!selectedDesign || designLens !== 'rfantibody') return null;
    const directScope = asRecord(selectedDesign.rfa_confidence_scope);
    if (directScope) return directScope;
    const confidenceMetrics = asRecord(selectedDesign.confidence_metrics);
    const nestedRfa = asRecord(confidenceMetrics?.rfantibody);
    const nestedScope = asRecord(nestedRfa?.confidence_scope);
    if (nestedScope) return nestedScope;
    return asRecord(confidenceMetrics?.confidence_scope);
}

export function extractRfaModifiableResidueMask(
    rfaConfidenceScope: Record<string, unknown> | null,
): PlddtResidueMaskPoint[] | null {
    if (rfaConfidenceScope?.primary_scope !== 'modifiable_residues') return null;
    const rawResidues = Array.isArray(rfaConfidenceScope.modifiable_residues)
        ? rfaConfidenceScope.modifiable_residues
        : [];
    const residues = rawResidues
        .map((residue) => {
            const record = asRecord(residue);
            const chainId = String(record?.chain_id ?? '').trim();
            const residueNumber = typeof record?.residue_number === 'number' ? record.residue_number : Number(record?.residue_number);
            return chainId && Number.isFinite(residueNumber)
                ? { chain_id: chainId, residue_number: residueNumber }
                : null;
        })
        .filter((residue): residue is PlddtResidueMaskPoint => residue !== null);
    return residues.length > 0 ? residues : null;
}

export function getMetricSectionTitle(designLens: DesignAnalysisLens | null): string {
    if (designLens === 'rfantibody') return 'RFantibody Screen Metrics';
    if (designLens === 'boltzgen') return 'BoltzGen Metrics';
    if (designLens === 'fampnn') return 'FAMPNN Metrics';
    if (designLens === 'pytorch_frustratometer') return 'Frustration Metrics';
    if (designLens === 'ppiflow') return 'PPIFlow Metrics';
    return 'Confidence Metrics';
}

export function getStageGuidance(designLens: DesignAnalysisLens | null, hasResidueConfidence: boolean): string | null {
    if (designLens === 'rfantibody') {
        return hasResidueConfidence
            ? 'RF confidence: stage-native output.'
            : 'RFantibody: stage-native coloring + engagement metrics.';
    }
    if (designLens === 'boltzgen') return 'BoltzGen candidates: triage by conf_score, affinity priors, size.';
    if (designLens === 'fampnn') return 'FA-MPNN pSCE: lower is better; worst residue flags outliers.';
    return null;
}

export function buildStructureMetricCards(params: {
    selectedDesign: Design | null | undefined;
    designLens: DesignAnalysisLens | null;
    effectiveRfMetricScope: RfScreeningScope;
    effectiveFampnnAvgPsce: number | null;
    effectiveFampnnMaxResiduePsce: number | null;
    headlineConfidenceLabel: string;
    getMetricColor: (field: string, value: number | null) => string;
}): StructureMetricCard[] {
    const {
        selectedDesign,
        designLens,
        effectiveRfMetricScope,
        effectiveFampnnAvgPsce,
        effectiveFampnnMaxResiduePsce,
        headlineConfidenceLabel,
        getMetricColor,
    } = params;
    if (!selectedDesign) return [];
    const rfMetricLabels = RF_SCOPE_LABELS[effectiveRfMetricScope];

    if (designLens === 'rfantibody') {
        return [
            { label: rfMetricLabels.target, value: formatMetricValue(getRfHeadlineMetricValue(selectedDesign, effectiveRfMetricScope, 'target_contact_count'), 0), accentClass: 'text-emerald-300' },
            { label: rfMetricLabels.epitope, value: formatMetricValue(getRfHeadlineMetricValue(selectedDesign, effectiveRfMetricScope, 'epitope_contact_count'), 0), accentClass: 'text-cyan-300' },
            { label: rfMetricLabels.distance, value: formatMetricValue(getRfHeadlineMetricValue(selectedDesign, effectiveRfMetricScope, 'target_min_distance'), 1, ' A'), accentClass: 'text-amber-300' },
            { label: `${rfMetricLabels.short} Epi Dist`, value: formatMetricValue(getRfHeadlineMetricValue(selectedDesign, effectiveRfMetricScope, 'epitope_min_distance'), 1, ' A'), accentClass: 'text-violet-300' },
            { label: 'Hotspots Covered', value: formatMetricValue(selectedDesign.rfa_hotspot_covered_count ?? null, 0), accentClass: 'text-rose-300' },
            { label: 'Backbone ID', value: formatMetricValue(selectedDesign.backbone_id ?? null, 0), accentClass: 'text-slate-200' },
        ];
    }
    if (designLens === 'fampnn') {
        return [
            { label: 'Avg PSCE', value: formatMetricValue(effectiveFampnnAvgPsce, 3), accentClass: getMetricColor('fampnn_psce', effectiveFampnnAvgPsce) },
            { label: 'Worst Residue', value: formatMetricValue(effectiveFampnnMaxResiduePsce, 3), accentClass: getMetricColor('fampnn_max_residue_psce', effectiveFampnnMaxResiduePsce) },
            { label: 'MPNN Score', value: formatMetricValue(selectedDesign.mpnn_score ?? null, 3), accentClass: 'text-cyan-300' },
            { label: 'Binder Length', value: formatMetricValue(selectedDesign.binder_length ?? null, 0), accentClass: 'text-amber-300' },
        ];
    }
    if (designLens === 'boltzgen') {
        return [
            { label: 'Confidence', value: formatMetricValue(selectedDesign.conf_score ?? selectedDesign.plddt_overall ?? null, 2), accentClass: getMetricColor('conf_score', selectedDesign.conf_score ?? null) },
            { label: 'Affinity', value: formatMetricValue(selectedDesign.affinity_score ?? null, 2), accentClass: 'text-emerald-300' },
            { label: 'iPTM', value: formatMetricValue(selectedDesign.iptm ?? selectedDesign.protein_iptm ?? null, 3), accentClass: 'text-amber-300' },
            { label: 'Binder Length', value: formatMetricValue(selectedDesign.binder_length ?? null, 0), accentClass: 'text-slate-200' },
        ];
    }
    if (designLens === 'pytorch_frustratometer') {
        return [
            { label: 'High Frustration', value: formatMetricValue(selectedDesign.frustration_high_count ?? null, 0), accentClass: 'text-rose-300' },
            { label: 'High Frust. %', value: formatMetricValue(selectedDesign.frustration_pct_high ?? null, 1, '%'), accentClass: 'text-amber-300' },
            { label: 'Minimal Frust.', value: formatMetricValue(selectedDesign.frustration_min_count ?? null, 0), accentClass: 'text-emerald-300' },
            { label: 'Binder Length', value: formatMetricValue(selectedDesign.binder_length ?? null, 0), accentClass: 'text-slate-200' },
        ];
    }
    if (designLens === 'ppiflow') {
        return [
            { label: 'Delta Interface Sel', value: formatMetricValue(selectedDesign.maturation_selected_delta_interface ?? selectedDesign.maturation_delta_interface ?? null, 3), accentClass: 'text-emerald-300' },
            { label: 'Interface Score Sel', value: formatMetricValue(selectedDesign.maturation_selected_interface_score ?? selectedDesign.maturation_interface_score ?? null, 3), accentClass: 'text-cyan-300' },
            { label: 'RMSD Sel', value: formatMetricValue(selectedDesign.maturation_selected_rmsd ?? selectedDesign.maturation_rmsd ?? null, 2, ' A'), accentClass: 'text-amber-300' },
            { label: 'RMSD Rest', value: formatMetricValue(selectedDesign.maturation_nonselected_rmsd ?? null, 2, ' A'), accentClass: 'text-violet-300' },
        ];
    }
    return buildStructureViewerSummaryCards({
        confidenceLabel: headlineConfidenceLabel,
        designLens,
        selectedDesign,
    }).map((card: StructureViewerSummaryCardSpec) => ({
        label: card.label,
        value: formatMetricValue(card.value, card.decimals, card.suffix ?? ''),
        accentClass: card.accentClass ?? (card.accentField ? getMetricColor(card.accentField, card.value) : 'text-slate-200'),
    }));
}

export function buildFampnnPscePlot(params: {
    selectedDesign: Design | null | undefined;
    hasFampnnPsceProfile: boolean;
    selectedChain: string | null;
    fampnnPsceChainIds: string[];
    fampnnPsceChains: Record<string, FampnnPsceChainMetric>;
}): { data: Data[]; layout: Partial<Layout> } | null {
    const { selectedDesign, hasFampnnPsceProfile, selectedChain, fampnnPsceChainIds, fampnnPsceChains } = params;
    if (!selectedDesign || !hasFampnnPsceProfile) return null;
    const visibleChainIds = selectedChain && fampnnPsceChains[selectedChain]
        ? [selectedChain]
        : fampnnPsceChainIds;
    if (!visibleChainIds.length) return null;

    const traces: Data[] = visibleChainIds.map((chainId, idx) => {
        const chain = fampnnPsceChains[chainId];
        const residueNumbers = chain?.residue_numbers || [];
        const psce = chain?.psce || [];
        const residueNames = chain?.residue_names || [];
        return {
            type: 'scatter',
            mode: 'lines+markers',
            name: `Chain ${chainId}`,
            x: residueNumbers,
            y: psce,
            line: { color: CHAIN_ACCENT_COLORS[idx % CHAIN_ACCENT_COLORS.length], width: selectedChain ? 1.8 : 1.4 },
            marker: {
                size: selectedChain ? 6 : 4,
                color: psce.map((value) => fampnnPsceColorHex(value)),
                line: { color: '#0f172a', width: 0.5 },
            },
            customdata: psce.map((value, residueIdx) => [chainId, residueNames[residueIdx] || '', fampnnPsceTierLabel(value)]),
            hovertemplate: 'Chain %{customdata[0]}<br>Residue %{x} %{customdata[1]}<br>pSCE: %{y:.2f} Å<br>Tier: %{customdata[2]}<extra></extra>',
        } as Data;
    });

    const allResidueNumbers = visibleChainIds.flatMap((chainId) => fampnnPsceChains[chainId]?.residue_numbers || []);
    const allScores = visibleChainIds.flatMap((chainId) => fampnnPsceChains[chainId]?.psce || []);
    const minResidue = allResidueNumbers.length ? Math.min(...allResidueNumbers) : 0;
    const maxResidue = allResidueNumbers.length ? Math.max(...allResidueNumbers) : 1;
    const maxScore = allScores.length ? Math.max(...allScores) : 0;
    const yMax = Math.max(2.0, Math.ceil(maxScore * 2) / 2);

    return {
        data: traces,
        layout: {
            paper_bgcolor: 'transparent',
            plot_bgcolor: '#0f172a',
            font: { color: '#e2e8f0' },
            margin: { l: 56, r: 20, t: 34, b: 46 },
            showlegend: visibleChainIds.length > 1,
            legend: { orientation: 'h', y: 1.12, font: { color: '#94a3b8' } },
            xaxis: {
                title: { text: 'Residue Number', font: { color: '#94a3b8' } },
                gridcolor: '#1e293b',
                color: '#94a3b8',
            },
            yaxis: {
                title: { text: 'pSCE (Å)', font: { color: '#94a3b8' } },
                gridcolor: '#1e293b',
                color: '#94a3b8',
                range: [0, yMax],
            },
            shapes: [0.9, 1.2, 1.6].map((threshold, idx) => ({
                type: 'line',
                x0: minResidue,
                x1: maxResidue,
                y0: threshold,
                y1: threshold,
                line: {
                    color: ['#34d399', '#38bdf8', '#f59e0b'][idx],
                    width: 1,
                    dash: 'dash',
                },
            })),
        },
    };
}
