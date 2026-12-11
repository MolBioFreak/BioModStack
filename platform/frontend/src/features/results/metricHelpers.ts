import type { Design, Job, PersistedAnalysisRun } from '../../lib/api';
import {
    getOutputSourceLabel,
    inferDesignOutputSource,
    inferJobOutputSource,
    type OutputSourceFilter,
} from '../../components/designOutputSource';
import { isAntibodyRefinementMode } from '../../lib/antibodyRefinementMode';
import { SCOPED_OUTPUT_SOURCE_FILTERS } from './constants';
import type {
    BindingMetricSummary,
    BindingTierInfo,
    OutputSourceAnalysisLens,
} from './types';

// Formatting helpers
export const formatMetric = (val: number | null | undefined, decimals = 2): string =>
    val != null ? val.toFixed(decimals) : '—';

export const formatMetricRange = (
    avg: number | null | undefined,
    min: number | null | undefined,
    max: number | null | undefined,
    decimals = 1,
    suffix = '',
): string => {
    if (avg == null && min == null && max == null) return '—';
    const averageLabel = avg != null ? `${avg.toFixed(decimals)}${suffix}` : '—';
    if (min == null && max == null) return averageLabel;
    const minLabel = min != null ? min.toFixed(decimals) : '—';
    const maxLabel = max != null ? max.toFixed(decimals) : '—';
    return `${averageLabel} (${minLabel}-${maxLabel}${suffix})`;
};

export const formatPersistedAnalysisStatus = (status: PersistedAnalysisRun['status'] | 'missing'): string => {
    if (status === 'completed') return 'Cached';
    if (status === 'running') return 'Running';
    if (status === 'queued') return 'Queued';
    if (status === 'failed') return 'Failed';
    if (status === 'stale') return 'Stale';
    if (status === 'cancelled') return 'Cancelled';
    return 'Not computed';
};

export const formatApiErrorMessage = (error: unknown, fallback = 'Analysis request failed'): string => {
    if (!error) return fallback;
    const detail = (error as UntypedApiValue)?.response?.data?.detail;
    if (typeof detail === 'string' && detail.trim()) return detail;
    if (Array.isArray(detail)) return detail.join(', ');
    if (detail && typeof detail === 'object') return JSON.stringify(detail);
    const message = (error as UntypedApiValue)?.message;
    if (typeof message === 'string' && message.trim()) return message;
    if (error instanceof Error && error.message.trim()) return error.message;
    return fallback;
};

export const getPersistedAnalysisStatusClass = (status: PersistedAnalysisRun['status'] | 'missing'): string => {
    if (status === 'completed') return 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200';
    if (status === 'running') return 'border-cyan-500/30 bg-cyan-500/10 text-cyan-200';
    if (status === 'queued') return 'border-blue-500/30 bg-blue-500/10 text-blue-200';
    if (status === 'failed' || status === 'cancelled') return 'border-rose-500/30 bg-rose-500/10 text-rose-200';
    if (status === 'stale') return 'border-amber-500/30 bg-amber-500/10 text-amber-200';
    return 'border-slate-700 bg-slate-900/70 text-slate-400';
};

export const getMetricColor = (metric: string, value: number | null): string => {
    if (value == null) return 'text-slate-500';
    if (metric === 'plddt_overall' || metric === 'plddt_binder' || metric === 'plddt_target') {
        if (value >= 90) return 'text-blue-400';
        if (value >= 70) return 'text-cyan-400';
        if (value >= 50) return 'text-yellow-400';
        return 'text-orange-400';
    }
    if (metric === 'pae_overall' || metric === 'pae_interaction') {
        return value <= 5 ? 'text-emerald-400' : value <= 10 ? 'text-amber-400' : 'text-red-400';
    }
    if (metric === 'ptm' || metric === 'conf_score') {
        return value >= 0.7 ? 'text-emerald-400' : value >= 0.5 ? 'text-amber-400' : 'text-red-400';
    }
    if (metric === 'fampnn_psce') {
        return value <= 0.9 ? 'text-emerald-400' : value <= 1.2 ? 'text-cyan-400' : value <= 1.6 ? 'text-amber-400' : 'text-rose-400';
    }
    if (metric === 'fampnn_max_residue_psce') {
        return value <= 1.6 ? 'text-emerald-400' : value <= 2.4 ? 'text-cyan-400' : value <= 3.0 ? 'text-amber-400' : 'text-rose-400';
    }
    if (metric === 'ipsae' || metric === 'ipsae_min') {
        return value >= 0.75 ? 'text-emerald-400' : value >= 0.55 ? 'text-amber-400' : 'text-red-400';
    }
    if (metric === 'pdockq' || metric === 'pdockq2') {
        return value >= 0.5 ? 'text-emerald-400' : value >= 0.23 ? 'text-amber-400' : 'text-red-400';
    }
    if (metric === 'lis') {
        return value >= 0.5 ? 'text-emerald-400' : value >= 0.2 ? 'text-amber-400' : 'text-red-400';
    }
    if (metric === 'interface_ddg') {
        return value <= -20 ? 'text-emerald-400' : value <= -10 ? 'text-cyan-400' : value <= 0 ? 'text-amber-400' : 'text-red-400';
    }
    return 'text-slate-300';
};

export const getBindingMetricSummary = (
    design: Pick<Design, 'ipsae' | 'iptm' | 'epitope_contact_count'>,
): BindingMetricSummary => {
    if (typeof design.ipsae === 'number' && Number.isFinite(design.ipsae)) {
        return {
            key: 'ipsae',
            label: 'ipSAE',
            rawValue: design.ipsae,
            scoreValue: design.ipsae,
            contactBonus: 0,
        };
    }

    const iptm = typeof design.iptm === 'number' && Number.isFinite(design.iptm) ? design.iptm : null;
    const contactBonus = iptm != null && (design.epitope_contact_count ?? 0) >= 5 ? 0.05 : 0;
    return {
        key: 'iptm',
        label: 'iPTM',
        rawValue: iptm,
        scoreValue: iptm != null ? iptm + contactBonus : null,
        contactBonus,
    };
};

export const summarizeBindingMetricUsage = (
    designs: Array<Pick<Design, 'ipsae' | 'iptm' | 'epitope_contact_count'>>,
): { label: string; detail: string; thresholds: string } => {
    const metrics = designs.map((design) => getBindingMetricSummary(design));
    const usableCount = metrics.filter((metric) => metric.scoreValue != null).length;
    const ipsaeCount = metrics.filter((metric) => metric.key === 'ipsae' && metric.scoreValue != null).length;
    const iptmCount = metrics.filter((metric) => metric.key === 'iptm' && metric.scoreValue != null).length;

    if (usableCount === 0) {
        return {
            label: 'interface metric',
            detail: 'No interface-confidence metric was available for the current page.',
            thresholds: 'Thresholds: A ≥ 0.75, B ≥ 0.55, C ≥ 0.40, D < 0.40',
        };
    }

    if (ipsaeCount === usableCount) {
        return {
            label: 'ipSAE',
            detail: 'Thresholds: A ≥ 0.75, B ≥ 0.55, C ≥ 0.40, D < 0.40',
            thresholds: 'ipSAE tiers use the raw interface score with no epitope-contact bonus.',
        };
    }

    if (iptmCount === usableCount) {
        return {
            label: 'iPTM',
            detail: 'Thresholds: A ≥ 0.75, B ≥ 0.55, C ≥ 0.40, D < 0.40',
            thresholds: 'iPTM receives a +0.05 bonus for designs with ≥5 epitope contacts.',
        };
    }

    return {
        label: 'interface metric',
        detail: 'Thresholds: A ≥ 0.75, B ≥ 0.55, C ≥ 0.40, D < 0.40',
        thresholds: 'Uses ipSAE when available, otherwise falls back to iPTM (+0.05 for ≥5 epitope contacts).',
    };
};

// Binding quality tier based on the best persisted interface-confidence metric.
export const getBindingTier = (
    design: Pick<Design, 'ipsae' | 'iptm' | 'epitope_contact_count'>,
): BindingTierInfo => {
    const metric = getBindingMetricSummary(design);
    if (metric.scoreValue == null) {
        return {
            tier: '—',
            color: 'text-slate-500',
            bgColor: 'bg-slate-700/50',
            label: 'No data',
            metric,
        };
    }

    if (metric.scoreValue >= 0.75) {
        return { tier: 'A', color: 'text-emerald-300', bgColor: 'bg-emerald-500/30 border-emerald-500/50', label: 'Excellent', metric };
    }
    if (metric.scoreValue >= 0.55) {
        return { tier: 'B', color: 'text-blue-300', bgColor: 'bg-blue-500/30 border-blue-500/50', label: 'Good', metric };
    }
    if (metric.scoreValue >= 0.40) {
        return { tier: 'C', color: 'text-amber-300', bgColor: 'bg-amber-500/30 border-amber-500/50', label: 'Moderate', metric };
    }
    return { tier: 'D', color: 'text-red-300', bgColor: 'bg-red-500/30 border-red-500/50', label: 'Low', metric };
};

export const getRfScreenStatus = (design: Pick<Design, 'passed_screen' | 'screening_reason'>): { label: string; color: string; bgColor: string; tooltip: string } => {
    if (design.passed_screen === true) {
        return {
            label: 'Pass',
            color: 'text-emerald-200',
            bgColor: 'bg-emerald-500/20 border-emerald-500/40',
            tooltip: design.screening_reason || 'Passed workflow screen',
        };
    }
    if (design.passed_screen === false) {
        return {
            label: 'Filtered',
            color: 'text-amber-200',
            bgColor: 'bg-amber-500/20 border-amber-500/40',
            tooltip: design.screening_reason || 'Filtered by workflow screen',
        };
    }
    return {
        label: '—',
        color: 'text-slate-400',
        bgColor: 'bg-slate-700/40 border-slate-600/50',
        tooltip: design.screening_reason || 'No persisted workflow screen result',
    };
};

export const compareRfEngagement = (
    a: Pick<Design, 'target_contact_count' | 'epitope_contact_count' | 'epitope_min_distance' | 'rfa_hotspot_covered_count' | 'plddt_overall'>,
    b: Pick<Design, 'target_contact_count' | 'epitope_contact_count' | 'epitope_min_distance' | 'rfa_hotspot_covered_count' | 'plddt_overall'>,
): number => (
    ((b.target_contact_count ?? 0) - (a.target_contact_count ?? 0)) ||
    ((b.epitope_contact_count ?? 0) - (a.epitope_contact_count ?? 0)) ||
    ((a.epitope_min_distance ?? Number.POSITIVE_INFINITY) - (b.epitope_min_distance ?? Number.POSITIVE_INFINITY)) ||
    ((b.rfa_hotspot_covered_count ?? 0) - (a.rfa_hotspot_covered_count ?? 0)) ||
    ((b.plddt_overall ?? 0) - (a.plddt_overall ?? 0))
);

export const inferPreferredOutputSource = (job: Job | null | undefined): OutputSourceFilter => inferJobOutputSource(job);

export const isScopedOutputSourceFilter = (value: string): value is Exclude<OutputSourceFilter, 'all'> => (
    SCOPED_OUTPUT_SOURCE_FILTERS.includes(value as Exclude<OutputSourceFilter, 'all'>)
);

export const isAnalysisLensOutputSource = (value: OutputSourceFilter): value is OutputSourceAnalysisLens => (
    value !== 'all' && value !== 'imported' && value !== 'confornets' && value !== 'esmfold2'
);

export const hasExplicitBinderTargetRoles = (job: Job | null | undefined): boolean => {
    if (!job) return false;
    const params = job.params && typeof job.params === 'object' ? job.params as Record<string, unknown> : {};
    const modelId = String(job.model_id || '').toLowerCase();
    const mode = String(job.mode || '').toLowerCase();
    const rfdMode = String(params.rfd_mode || '').toLowerCase();

    return (
        isAntibodyRefinementMode(rfdMode) ||
        modelId.includes('antibody') ||
        mode.includes('antibody') ||
        Boolean(params.antibody_chains)
    );
};

export const titleCaseWords = (value: string): string => value.replace(/\b([a-z])/g, (match) => match.toUpperCase());

export const getValidationSourceDisplayName = (
    design: { name: string; source_design_name?: string | null; source_pdb_path?: string | null }
): string | null => {
    const direct = typeof design.source_design_name === 'string' ? design.source_design_name.trim() : '';
    if (direct) return direct;

    const sourceStem = typeof design.source_pdb_path === 'string' && design.source_pdb_path.trim()
        ? design.source_pdb_path.split(/[\/\\]/).pop()?.replace(/\.(pdb|cif|mmcif|json)$/i, '').trim()
        : '';
    if (sourceStem) return sourceStem;

    const duplicateVariantMatch = design.name.match(/^(variant_\d+)_\1_model_(\d+)$/i);
    if (duplicateVariantMatch) {
        return duplicateVariantMatch[1];
    }
    return null;
};

export const formatValidationBaseLabel = (rawName: string): string => {
    const text = rawName.trim();
    if (!text) return 'Validation Output';

    const variantMatch = text.match(/^variant_(\d+)$/i);
    if (variantMatch) return `Variant ${variantMatch[1]}`;

    const snakeReadable = text
        .replace(/^rbx1[_-]/i, 'RBX1 ')
        .replace(/[_-]+/g, ' ')
        .replace(/\bseq\b/gi, 'Seq');

    return titleCaseWords(snakeReadable);
};

export const formatValidationDesignLabel = (
    design: { name: string; source_design_name?: string | null; source_pdb_path?: string | null }
): string => {
    const sourceLabel = formatValidationBaseLabel(getValidationSourceDisplayName(design) || design.name);
    const modelMatch = design.name.match(/_model_(\d+)$/i);
    if (modelMatch) return `${sourceLabel} • Model ${modelMatch[1]}`;
    const sampleMatch = design.name.match(/(?:_sample_(\d+)|_sample(\d+))$/i);
    if (sampleMatch) {
        const sampleIndex = sampleMatch[1] ?? sampleMatch[2];
        return `${sourceLabel} • Sample ${sampleIndex}`;
    }
    return sourceLabel;
};

export const getFriendlyDesignName = (design: { name: string; pdb_path?: string | null; confidence_metrics?: Record<string, UntypedApiValue> | null }): string => {
    const source = inferDesignOutputSource(design);
    const sampleMatch = design.name.match(/(?:_sample_(\d+)|_ppiflow_sample(\d+))$/i);
    const sampleIndex = sampleMatch?.[1] ?? sampleMatch?.[2] ?? null;
    const seqMatch = design.name.match(/_seq_(\d+)/);
    if (source === 'validation' && sampleMatch) {
        return seqMatch
            ? `Seq ${seqMatch[1]} • ${getOutputSourceLabel(design)} Sample ${sampleIndex}`
            : `${getOutputSourceLabel(design)} Sample ${sampleIndex}`;
    }
    if (source === 'validation') return formatValidationDesignLabel(design as UntypedApiValue);
    if (source === 'boltzgen') {
        const inputMatch = design.name.match(/boltzgen_input_(\d+)/i);
        const variantMatch = design.name.match(/variant_(\d+)/i);
        if (inputMatch) return `BoltzGen Candidate ${inputMatch[1]}`;
        if (variantMatch) return `BoltzGen Variant ${variantMatch[1]}`;
        return 'BoltzGen Candidate';
    }
    if (source === 'fampnn') return seqMatch ? `FAMPNN Seq ${seqMatch[1]}` : 'FAMPNN Candidate';
    if (source === 'esmfold2') return sampleIndex !== null ? `ESMFold2 Sample ${sampleIndex}` : 'ESMFold2 Prediction';
    if (source === 'ppiflow') {
        const ppiflowRecord = (
            design && typeof design === 'object' && 'provenance' in design && design.provenance && typeof design.provenance === 'object'
                ? ((design.provenance as Record<string, UntypedApiValue>).ppiflow as Record<string, UntypedApiValue> | undefined)
                : undefined
        );
        const sourceName = typeof ppiflowRecord?.source_design_name === 'string' ? ppiflowRecord.source_design_name.trim() : '';
        const backboneMatch = sourceName.match(/^(\d+)_/);
        const backboneLabel = backboneMatch ? `BB ${backboneMatch[1]}` : (sourceName || 'PPIFlow');
        if (sampleIndex !== null) return `${backboneLabel} • Sample ${sampleIndex}`;
        return backboneLabel;
    }
    if (source === 'rfantibody') {
        const jobMatch = design.name.match(/job[_-]?(\d+)/i);
        return jobMatch ? `RFantibody Backbone ${jobMatch[1]}` : 'RFantibody Backbone';
    }
    return design.name;
};

export const getDesignSelectorMetricLabel = (design: Design): string | null => {
    const source = inferDesignOutputSource(design);
    if (source === 'rfantibody' && typeof design.plddt_overall === 'number') {
        return `RF pLDDT ${design.plddt_overall.toFixed(0)}`;
    }
    if (source === 'boltzgen') {
        if (typeof design.affinity_score === 'number') {
            return `Affinity ${design.affinity_score.toFixed(2)}`;
        }
        if (typeof design.conf_score === 'number') {
            return `Conf ${design.conf_score.toFixed(2)}`;
        }
        if (typeof design.plddt_overall === 'number') {
            return `pLDDT ${design.plddt_overall.toFixed(0)}`;
        }
    }
    if (source === 'validation' && typeof design.plddt_overall === 'number') {
        return `pLDDT ${design.plddt_overall.toFixed(0)}`;
    }
    if (source === 'esmfold2' && typeof design.plddt_overall === 'number') {
        return `pLDDT ${design.plddt_overall.toFixed(0)}`;
    }
    if (source === 'fampnn' && typeof design.fampnn_psce === 'number') {
        return `pSCE ${design.fampnn_psce.toFixed(2)}`;
    }
    if (source === 'ppiflow') {
        const deltaIface = design.maturation_selected_delta_interface ?? design.maturation_delta_interface;
        if (typeof deltaIface === 'number') {
            return `ΔIface ${deltaIface.toFixed(2)}`;
        }
    }
    return null;
};

export const getErrorMessage = (error: unknown): string => {
    const detail = (error as UntypedApiValue)?.response?.data?.detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) return detail.join(', ');
    if (detail && typeof detail === 'object') return JSON.stringify(detail);
    if (error instanceof Error) return error.message;
    return 'Launch failed';
};
