import type { Design } from '../../lib/api';
import type { AnalysisLens } from '../../components/designOutputSource';
import type { ConfidenceStructure } from '../../components/StructurePredictionResults';

export type MetricFamily = AnalysisLens | 'dynamic';

export type ColorScaleName =
    | 'Viridis'
    | 'Plasma'
    | 'Cividis'
    | 'Turbo'
    | 'Inferno'
    | 'Magma'
    | 'Electric'
    | 'Portland'
    | 'Bluered'
    | 'RdBu'
    | 'YlGnBu'
    | 'Earth';

export interface MetricOption {
    key: string;
    label: string;
    color: string;
    family: MetricFamily;
}

export interface AnalyticsDashboardProps {
    designs: Design[];
    modelId?: string | null;
    fullPaeRequested?: boolean;
    selectedDesignId?: string | null;
    onSelectDesign?: (id: string) => void;
    structure?: ConfidenceStructure;
    jobName?: string;
    jobId?: string | null;
    preferredAnalysisLens?: AnalysisLens | 'auto';
    loadedDesignCount?: number;
}

export const ANALYSIS_LENS_ORDER: AnalysisLens[] = [
    'rfantibody',
    'boltzgen',
    'fampnn',
    'caliby',
    'ppiflow',
    'pytorch_frustratometer',
    'protenix',
    'validation',
];

export const FAMILY_META: Record<AnalysisLens, { title: string; description: string; accent: string }> = {
    validation: {
        title: 'Validation Loop',
        description: 'Primary structure-validation confidence, agreement, and validator-side quality metrics.',
        accent: 'border-cyan-500/30 bg-cyan-500/10 text-cyan-200',
    },
    rfantibody: {
        title: 'RFantibody Backbone Gate',
        description: 'Backbone screen: target contacts, hotspot coverage, RFA quality.',
        accent: 'border-violet-500/30 bg-violet-500/10 text-violet-200',
    },
    boltzgen: {
        title: 'BoltzGen Generator Batch',
        description: 'Generator-native confidence, affinity priors, batch shape.',
        accent: 'border-amber-500/30 bg-amber-500/10 text-amber-200',
    },
    fampnn: {
        title: 'FAMPNN Sequence Design',
        description: 'FA-MPNN pSCE sidechain QC plus sequence-probability/log-prob/entropy metrics when sample_pkls are available.',
        accent: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200',
    },
    caliby: {
        title: 'Caliby Sequence Design',
        description: 'Experimental Potts-model sequence design for antibody and nanobody redesign, including ensemble-aware Caliby energy signals.',
        accent: 'border-teal-500/30 bg-teal-500/10 text-teal-200',
    },
    ppiflow: {
        title: 'PPIFlow Maturation',
        description: 'BMS-local maturation/refinement deltas, interface score shifts, contact geometry, and structural drift for PPIFlow outputs.',
        accent: 'border-fuchsia-500/30 bg-fuchsia-500/10 text-fuchsia-200',
    },
    pytorch_frustratometer: {
        title: 'Frustration analysis',
        description: 'Residue-level frustration maps and substitution guidance for selected structures.',
        accent: 'border-amber-500/30 bg-amber-500/10 text-amber-200',
    },
    protenix: {
        title: 'Protenix Validator Detail',
        description: 'Protenix-specific interface, disorder, recycle, and clash signals when that validator is in play.',
        accent: 'border-sky-500/30 bg-sky-500/10 text-sky-200',
    },
};

export const COLOR_SCALE_OPTIONS: Array<{ value: ColorScaleName; label: string }> = [
    { value: 'Viridis', label: 'Viridis' },
    { value: 'Plasma', label: 'Plasma' },
    { value: 'Cividis', label: 'Cividis' },
    { value: 'Turbo', label: 'Turbo' },
    { value: 'Inferno', label: 'Inferno' },
    { value: 'Magma', label: 'Magma' },
    { value: 'Electric', label: 'Electric' },
    { value: 'Portland', label: 'Portland' },
    { value: 'Bluered', label: 'Bluered' },
    { value: 'RdBu', label: 'RdBu' },
    { value: 'YlGnBu', label: 'YlGnBu' },
    { value: 'Earth', label: 'Earth' },
];

export const CORE_METRICS: MetricOption[] = [
    { key: 'plddt_overall', label: 'pLDDT', color: '#60a5fa', family: 'validation' },
    { key: 'plddt_binder', label: 'Binder pLDDT', color: '#3b82f6', family: 'validation' },
    { key: 'plddt_target', label: 'Target pLDDT', color: '#38bdf8', family: 'validation' },
    { key: 'pae_overall', label: 'PAE', color: '#fbbf24', family: 'validation' },
    { key: 'pae_interaction', label: 'Interaction PAE', color: '#f59e0b', family: 'validation' },
    { key: 'ptm', label: 'pTM', color: '#a78bfa', family: 'validation' },
    { key: 'iptm', label: 'iPTM', color: '#8b5cf6', family: 'validation' },
    { key: 'ipsae', label: 'ipSAE', color: '#22d3ee', family: 'validation' },
    { key: 'ipsae_min', label: 'ipSAE (min)', color: '#0ea5e9', family: 'validation' },
    { key: 'ipsae_binder_to_target', label: 'ipSAE B→T', color: '#06b6d4', family: 'validation' },
    { key: 'ipsae_target_to_binder', label: 'ipSAE T→B', color: '#0891b2', family: 'validation' },
    { key: 'pdockq', label: 'pDockQ', color: '#2dd4bf', family: 'validation' },
    { key: 'pdockq2', label: 'pDockQ2', color: '#14b8a6', family: 'validation' },
    { key: 'lis', label: 'LIS', color: '#06b6d4', family: 'validation' },
    { key: 'ranking_score', label: 'Ranking Score', color: '#6366f1', family: 'validation' },
    { key: 'buried_sasa', label: 'Buried SASA', color: '#84cc16', family: 'validation' },
    { key: 'interface_ddg', label: 'Interface ΔΔG', color: '#f43f5e', family: 'validation' },
    { key: 'conf_score', label: 'Confidence', color: '#34d399', family: 'boltzgen' },
    { key: 'affinity_score', label: 'Affinity', color: '#10b981', family: 'boltzgen' },
    { key: 'binder_probability', label: 'Binder Probability', color: '#22c55e', family: 'boltzgen' },
    { key: 'rmsd_overall', label: 'Overall RMSD', color: '#f87171', family: 'validation' },
    { key: 'rmsd_binder', label: 'Binder RMSD', color: '#fb7185', family: 'validation' },
    { key: 'rmsd_target', label: 'Target RMSD', color: '#f97316', family: 'validation' },
    { key: 'rog', label: 'Radius of Gyration', color: '#ec4899', family: 'validation' },
    { key: 'mpnn_score', label: 'MPNN Score', color: '#14b8a6', family: 'validation' },
    { key: 'binder_length', label: 'Binder Length', color: '#f8fafc', family: 'dynamic' },
    { key: 'cdr_h1_length', label: 'CDR-H1 Length', color: '#fca5a5', family: 'dynamic' },
    { key: 'cdr_h2_length', label: 'CDR-H2 Length', color: '#fdba74', family: 'dynamic' },
    { key: 'cdr_h3_length', label: 'CDR-H3 Length', color: '#fcd34d', family: 'dynamic' },
    { key: 'cdr_l1_length', label: 'CDR-L1 Length', color: '#86efac', family: 'dynamic' },
    { key: 'cdr_l2_length', label: 'CDR-L2 Length', color: '#67e8f9', family: 'dynamic' },
    { key: 'cdr_l3_length', label: 'CDR-L3 Length', color: '#c4b5fd', family: 'dynamic' },
    { key: 'rfd_rog', label: 'RFD Backbone RoG', color: '#a855f7', family: 'rfantibody' },
    { key: 'backbone_id', label: 'Backbone ID', color: '#c084fc', family: 'rfantibody' },
    { key: 'epitope_contact_count', label: 'Epitope Contacts', color: '#84cc16', family: 'rfantibody' },
    { key: 'epitope_min_distance', label: 'Epitope Min Distance', color: '#eab308', family: 'rfantibody' },
    { key: 'epitope_min_atom_distance', label: 'Epitope Atom Distance', color: '#facc15', family: 'rfantibody' },
    { key: 'target_contact_count', label: 'Any-Target Contacts', color: '#65a30d', family: 'rfantibody' },
    { key: 'target_min_distance', label: 'Any-Target Min Distance', color: '#22c55e', family: 'rfantibody' },
    { key: 'target_min_atom_distance', label: 'Any-Target Atom Distance', color: '#16a34a', family: 'rfantibody' },
    { key: 'screening_passed', label: 'Screen Passed', color: '#10b981', family: 'rfantibody' },
    { key: 'rfa_hotspot_covered_count', label: 'Hotspots Covered', color: '#a3e635', family: 'rfantibody' },
    { key: 'rfa_hotspot_min_distance', label: 'Hotspot Min Distance', color: '#84cc16', family: 'rfantibody' },
    { key: 'rfa_hotspot_avg_min_distance', label: 'Hotspot Avg Min Distance', color: '#65a30d', family: 'rfantibody' },
    { key: 'rfa_runtime_seconds', label: 'RFA Runtime', color: '#94a3b8', family: 'rfantibody' },
    { key: 'rfa_plddt_final', label: 'RFA Global pLDDT', color: '#7c3aed', family: 'rfantibody' },
    { key: 'rfa_plddt_selected', label: 'RFA Selected pLDDT', color: '#8b5cf6', family: 'rfantibody' },
    { key: 'rfa_plddt_delta', label: 'RFA pLDDT Delta', color: '#8b5cf6', family: 'rfantibody' },
    { key: 'fampnn_psce', label: 'FA-MPNN avg pSCE', color: '#22c55e', family: 'fampnn' },
    { key: 'caliby_potts_energy', label: 'Caliby Potts Energy', color: '#14b8a6', family: 'caliby' },
    { key: 'maturation_delta_interface', label: 'Global Delta Interface', color: '#e879f9', family: 'ppiflow' },
    { key: 'maturation_selected_delta_interface', label: 'Selected Delta Interface', color: '#f0abfc', family: 'ppiflow' },
    { key: 'maturation_interface_score', label: 'Global Interface Score', color: '#d946ef', family: 'ppiflow' },
    { key: 'maturation_selected_interface_score', label: 'Selected Interface Score', color: '#c026d3', family: 'ppiflow' },
    { key: 'maturation_rmsd', label: 'Global Maturation RMSD', color: '#f472b6', family: 'ppiflow' },
    { key: 'maturation_selected_rmsd', label: 'Selected Maturation RMSD', color: '#f9a8d4', family: 'ppiflow' },
    { key: 'maturation_nonselected_rmsd', label: 'Nonselected RMSD', color: '#fdba74', family: 'ppiflow' },
    { key: 'ppiflow_interface_score_original', label: 'Source Interface Score', color: '#a21caf', family: 'ppiflow' },
    { key: 'ppiflow_interface_score_matured', label: 'Refined Interface Score', color: '#d946ef', family: 'ppiflow' },
    { key: 'ppiflow_sequence_identity', label: 'PPIFlow Sequence Identity', color: '#f0abfc', family: 'ppiflow' },
    { key: 'ppiflow_clash_count_ca', label: 'PPIFlow CA Clash Count', color: '#fb7185', family: 'ppiflow' },
    { key: 'ppiflow_interface_residue_count_original', label: 'Source Interface Residues', color: '#c084fc', family: 'ppiflow' },
    { key: 'ppiflow_interface_residue_count_matured', label: 'Refined Interface Residues', color: '#e879f9', family: 'ppiflow' },
    { key: 'ppiflow_anchor_count', label: 'PPIFlow Anchor Count', color: '#f59e0b', family: 'ppiflow' },
    { key: 'ppiflow_sample_index', label: 'PPIFlow Sample', color: '#f9a8d4', family: 'ppiflow' },
    { key: 'frustration_high_count', label: 'High Frustration Count', color: '#f59e0b', family: 'pytorch_frustratometer' },
    { key: 'frustration_min_count', label: 'Minimal Frustration Count', color: '#f97316', family: 'pytorch_frustratometer' },
    { key: 'frustration_pct_high', label: 'High Frustration Percent', color: '#fb923c', family: 'pytorch_frustratometer' },
    { key: 'protein_iptm', label: 'Protein iPTM', color: '#38bdf8', family: 'protenix' },
    { key: 'ligand_iptm', label: 'Ligand iPTM', color: '#0ea5e9', family: 'protenix' },
    { key: 'complex_iplddt', label: 'Interface pLDDT', color: '#06b6d4', family: 'protenix' },
    { key: 'complex_ipde', label: 'Interface PDE', color: '#f97316', family: 'protenix' },
    { key: 'disorder', label: 'Disorder', color: '#facc15', family: 'protenix' },
    { key: 'num_recycles', label: 'Recycle Count', color: '#94a3b8', family: 'protenix' },
    { key: 'has_clash', label: 'Has Clash', color: '#ef4444', family: 'protenix' },
];

export const CHART_BG = 'transparent';
export const PLOT_BG = '#0f172a';
export const FONT_COLOR = '#e2e8f0';
export const GRID_COLOR = '#334155';
export const AXIS_COLOR = '#94a3b8';
export const MIN_POINT_SIZE = 2;
export const MAX_POINT_SIZE = 12;
export const DEFAULT_POINT_SIZE = 7;

export const DEFAULT_PLOT_CONFIG = {
    responsive: true,
    displayModeBar: true,
    toImageButtonOptions: { format: 'svg' as const },
};

export const LENS_DEFAULT_METRICS: Record<AnalysisLens, {
    custom2d: [string, string, string];
    custom3d: [string, string, string, string];
}> = {
    validation: {
        custom2d: ['plddt_overall', 'ipsae', 'iptm'],
        custom3d: ['plddt_overall', 'ipsae', 'iptm', 'conf_score'],
    },
    rfantibody: {
        custom2d: ['epitope_contact_count', 'rfa_plddt_selected', 'target_contact_count'],
        custom3d: ['epitope_contact_count', 'target_contact_count', 'rfa_plddt_selected', 'backbone_id'],
    },
    boltzgen: {
        custom2d: ['conf_score', 'affinity_score', 'binder_probability'],
        custom3d: ['conf_score', 'affinity_score', 'binder_probability', 'plddt_overall'],
    },
    fampnn: {
        custom2d: ['fampnn_psce', 'plddt_overall', 'iptm'],
        custom3d: ['fampnn_psce', 'plddt_overall', 'iptm', 'conf_score'],
    },
    caliby: {
        custom2d: ['caliby_potts_energy', 'plddt_overall', 'iptm'],
        custom3d: ['caliby_potts_energy', 'plddt_overall', 'iptm', 'conf_score'],
    },
    ppiflow: {
        custom2d: ['maturation_selected_delta_interface', 'maturation_selected_rmsd', 'maturation_selected_interface_score'],
        custom3d: ['maturation_selected_delta_interface', 'maturation_selected_rmsd', 'maturation_selected_interface_score', 'maturation_nonselected_rmsd'],
    },
    pytorch_frustratometer: {
        custom2d: ['frustration_pct_high', 'frustration_high_count', 'plddt_overall'],
        custom3d: ['frustration_high_count', 'frustration_min_count', 'frustration_pct_high', 'iptm'],
    },
    protenix: {
        custom2d: ['ipsae', 'protein_iptm', 'complex_iplddt'],
        custom3d: ['ipsae', 'protein_iptm', 'complex_iplddt', 'complex_ipde'],
    },
};

export function toMetricLabel(key: string): string {
    return key
        .replace(/_mean$/i, ' Mean')
        .replace(/_min$/i, ' Min')
        .replace(/_max$/i, ' Max')
        .replace(/_n$/i, ' Count')
        .replace(/_/g, ' ')
        .replace(/\b\w/g, (token) => token.toUpperCase());
}

export function hashColor(key: string): string {
    let hash = 0;
    for (let index = 0; index < key.length; index += 1) {
        hash = ((hash << 5) - hash) + key.charCodeAt(index);
    }
    const hue = Math.abs(hash) % 360;
    return `hsl(${hue}, 70%, 56%)`;
}

export function inferMetricFamily(key: string): MetricFamily {
    const lower = key.toLowerCase();
    if (
        lower.startsWith('rfa_') ||
        lower.startsWith('epitope_') ||
        lower.startsWith('target_') ||
        lower.startsWith('screening_') ||
        lower.startsWith('hotspot_') ||
        lower.includes('hotspot') ||
        lower.includes('orientation') ||
        lower.includes('angle') ||
        lower.includes('tilt') ||
        lower.includes('rotation') ||
        lower.includes('backbone')
    ) {
        return 'rfantibody';
    }
    if (lower.includes('fampnn') || lower.includes('psce')) return 'fampnn';
    if (lower.includes('caliby') || lower.includes('potts_energy')) return 'caliby';
    if (lower.includes('maturation') || lower.includes('interface_score_matured') || lower.includes('delta_interface')) return 'ppiflow';
    if (lower.includes('frustr')) return 'pytorch_frustratometer';
    if (
        lower.includes('protenix') ||
        lower.includes('disorder') ||
        lower.includes('recycle') ||
        lower.includes('clash') ||
        lower.includes('complex_ip') ||
        lower.includes('protein_iptm') ||
        lower.includes('ligand_iptm')
    ) {
        return 'protenix';
    }
    return 'dynamic';
}

export function pickAvailableMetric(candidates: string[], availableMetricKeys: string[], fallbackIndex = 0): string {
    for (const candidate of candidates) {
        if (availableMetricKeys.includes(candidate)) {
            return candidate;
        }
    }
    return availableMetricKeys[Math.min(fallbackIndex, availableMetricKeys.length - 1)] || '';
}

export function getPpiflowScopeLabel(design: Design): string {
    const provenance = design.provenance && typeof design.provenance === 'object' && !Array.isArray(design.provenance)
        ? design.provenance as Record<string, unknown>
        : {};
    const ppiflow = provenance.ppiflow && typeof provenance.ppiflow === 'object' && !Array.isArray(provenance.ppiflow)
        ? provenance.ppiflow as Record<string, unknown>
        : {};
    const scope = (ppiflow.selected_loop_scope && typeof ppiflow.selected_loop_scope === 'object' && !Array.isArray(ppiflow.selected_loop_scope)
        ? ppiflow.selected_loop_scope
        : provenance.selected_loop_scope && typeof provenance.selected_loop_scope === 'object' && !Array.isArray(provenance.selected_loop_scope)
            ? provenance.selected_loop_scope
            : {}) as Record<string, unknown>;
    const regionMode = String(
        scope.region_mode
        ?? scope.ppiflow_region_mode
        ?? scope.ppiflow_backbone_region_mode
        ?? scope.ppiflow_maturation_region_mode
        ?? ''
    ).trim().toLowerCase();
    const loopValues = Array.isArray(scope.selected_loops)
        ? scope.selected_loops
        : Array.isArray(scope.ppiflow_selected_loops)
            ? scope.ppiflow_selected_loops
            : typeof scope.ppiflow_selected_loops === 'string'
                ? String(scope.ppiflow_selected_loops).split(/[\s,;|]+/)
                : [];
    const loops = loopValues.map((value) => String(value).trim().toUpperCase()).filter(Boolean);
    if (regionMode === 'selected_cdrs') return loops.length ? loops.join(', ') : 'Selected CDRs';
    if (regionMode === 'all_cdrs') return 'All CDRs';
    if (regionMode === 'framework_only') return 'Framework Only';
    if (regionMode === 'all_antibody') return 'Whole Antibody';
    return loops.length ? loops.join(', ') : 'Unspecified Scope';
}

export function resolveLensPrimaryMetricKey(
    resolvedAnalysisLens: AnalysisLens,
    firstAvailableKey: (...candidates: Array<string | null | undefined>) => string | null,
): string | null {
    if (resolvedAnalysisLens === 'rfantibody') {
        return firstAvailableKey(
            'target_contact_count',
            'epitope_contact_count',
            'rfa_hotspot_covered_count',
            'rfa_hotspot_min_distance',
            'rfd_rog',
        );
    }
    if (resolvedAnalysisLens === 'boltzgen') {
        return firstAvailableKey('affinity_score', 'conf_score', 'binder_probability', 'plddt_overall');
    }
    if (resolvedAnalysisLens === 'fampnn') {
        return firstAvailableKey('fampnn_psce', 'mpnn_score');
    }
    if (resolvedAnalysisLens === 'ppiflow') {
        return firstAvailableKey(
            'maturation_selected_delta_interface',
            'maturation_selected_interface_score',
            'maturation_selected_rmsd',
            'maturation_delta_interface',
            'maturation_interface_score',
            'maturation_rmsd',
        );
    }
    if (resolvedAnalysisLens === 'pytorch_frustratometer') {
        return firstAvailableKey('frustration_pct_high', 'frustration_high_count', 'frustration_min_count');
    }
    if (resolvedAnalysisLens === 'protenix') {
        return firstAvailableKey('ipsae', 'protein_iptm', 'complex_iplddt', 'complex_ipde', 'num_recycles');
    }
    return firstAvailableKey('conf_score', 'iptm', 'plddt_overall');
}

export function resolveLensPrimaryMetricDescription(resolvedAnalysisLens: AnalysisLens): string {
    if (resolvedAnalysisLens === 'rfantibody') {
        return 'Contact geometry, hotspot coverage, RFA-native quality.';
    }
    if (resolvedAnalysisLens === 'boltzgen') {
        return 'Generator confidence, affinity priors, then shortlist.';
    }
    if (resolvedAnalysisLens === 'fampnn') {
        return 'Sequence triage should lead with PSCE and related sequence-quality summaries before structural validation exists.';
    }
    if (resolvedAnalysisLens === 'ppiflow') {
        return 'Maturation triage should lead with interface delta and structural drift, not generic confidence first.';
    }
    if (resolvedAnalysisLens === 'pytorch_frustratometer') {
        return 'PyTorch Frustratometer triage should lead with high-frustration burden and low-frustration retention.';
    }
    if (resolvedAnalysisLens === 'protenix') {
        return 'Protenix jobs should lead with validator-native interface, disorder, recycle, and clash signals.';
    }
    return 'Validation jobs still lead with structural confidence and agreement metrics.';
}
