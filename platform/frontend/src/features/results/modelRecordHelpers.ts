import type { Job } from '../../lib/api';
import type { StageSequenceEntry } from './types';

export const asRecord = (value: unknown): Record<string, UntypedApiValue> | null => (
    value && typeof value === 'object' && !Array.isArray(value)
        ? value as Record<string, UntypedApiValue>
        : null
);

export const getPpiflowRecord = (design: { provenance?: unknown } | null | undefined): Record<string, UntypedApiValue> | null => (
    asRecord(asRecord(design?.provenance)?.ppiflow)
);

export const getPpiflowScoreRecord = (design: { provenance?: unknown } | null | undefined): Record<string, UntypedApiValue> | null => {
    const record = getPpiflowRecord(design);
    return (
        asRecord(record?.maturation_score)
        ?? asRecord(record?.partial_flow_score)
        ?? asRecord(asRecord(record?.maturation_filter)?.score_data)
    );
};

export const getPpiflowAnchorRecord = (design: { provenance?: unknown } | null | undefined): Record<string, UntypedApiValue> | null => (
    asRecord(getPpiflowRecord(design)?.anchors)
);

export const getPpiflowLoopMetricsRecord = (design: { provenance?: unknown; ppiflow_loop_metrics?: unknown } | null | undefined): Record<string, Record<string, UntypedApiValue>> | null => {
    const direct = asRecord(design && 'ppiflow_loop_metrics' in design ? design.ppiflow_loop_metrics : null);
    if (direct) {
        return Object.fromEntries(
            Object.entries(direct).filter(([, value]) => value && typeof value === 'object' && !Array.isArray(value))
        ) as Record<string, Record<string, UntypedApiValue>>;
    }
    const fallback = asRecord(getPpiflowScoreRecord(design)?.loop_metrics);
    if (!fallback) return null;
    return Object.fromEntries(
        Object.entries(fallback).filter(([, value]) => value && typeof value === 'object' && !Array.isArray(value))
    ) as Record<string, Record<string, UntypedApiValue>>;
};

export const getPpiflowLoopEntries = (
    design: { provenance?: unknown; ppiflow_loop_metrics?: unknown } | null | undefined,
): Array<{ loopId: string; metrics: Record<string, UntypedApiValue> }> => {
    const metrics = getPpiflowLoopMetricsRecord(design);
    if (!metrics) return [];
    return Object.entries(metrics)
        .filter(([loopId]) => loopId !== 'SELECTED')
        .map(([loopId, metric]) => ({ loopId, metrics: metric }))
        .sort((a, b) => a.loopId.localeCompare(b.loopId));
};

export const getFampnnRecord = (design: { provenance?: unknown; confidence_metrics?: unknown } | null | undefined): Record<string, UntypedApiValue> | null => (
    asRecord(asRecord(design?.provenance)?.fampnn)
    ?? asRecord(asRecord(getPpiflowRecord(design))?.fampnn)
    ?? asRecord(asRecord(design?.confidence_metrics)?.fampnn)
);

export const getFampnnScalar = (
    design: { provenance?: unknown; confidence_metrics?: unknown } | null | undefined,
    ...keys: string[]
): number | null => {
    const directRecord = asRecord(design as unknown);
    const record = getFampnnRecord(design);
    for (const key of keys) {
        const directValue = directRecord?.[key];
        if (typeof directValue === 'number' && Number.isFinite(directValue)) return directValue;
        const value = record?.[key];
        if (typeof value === 'number' && Number.isFinite(value)) return value;
    }
    return null;
};

export const getFampnnMaxResiduePsce = (design: { provenance?: unknown; confidence_metrics?: unknown } | null | undefined): number | null => (
    getFampnnScalar(design, 'fampnn_max_residue_psce', 'max_residue_psce')
);

export const getCalibyRecord = (design: { provenance?: unknown; confidence_metrics?: unknown } | null | undefined): Record<string, UntypedApiValue> | null => (
    asRecord(asRecord(design?.provenance)?.caliby)
    ?? asRecord(design?.confidence_metrics)
);

export const getCalibyScalar = (
    design: { provenance?: unknown; confidence_metrics?: unknown } | null | undefined,
    ...keys: string[]
): number | null => {
    const directRecord = asRecord(design as unknown);
    const record = getCalibyRecord(design);
    const nestedSelfConsistency = asRecord(record?.self_consistency);
    for (const key of keys) {
        const directValue = directRecord?.[key];
        if (typeof directValue === 'number' && Number.isFinite(directValue)) return directValue;
        const value = record?.[key];
        if (typeof value === 'number' && Number.isFinite(value)) return value;
        const nestedValue = nestedSelfConsistency?.[key];
        if (typeof nestedValue === 'number' && Number.isFinite(nestedValue)) return nestedValue;
    }
    return null;
};

export const getPpiflowSourceName = (design: { name?: string; provenance?: unknown; source_design_name?: string | null } | null | undefined): string | null => {
    if (typeof design?.source_design_name === 'string' && design.source_design_name.trim()) {
        return design.source_design_name.trim();
    }
    const record = getPpiflowRecord(design);
    const sourceName = record?.source_design_name;
    if (typeof sourceName === 'string' && sourceName.trim()) {
        return sourceName.trim();
    }
    if (typeof design?.name === 'string') {
        return design.name.replace(/_ppiflow_sample\d+$/i, '');
    }
    return null;
};

export const getPpiflowSampleIndex = (design: { name?: string; provenance?: unknown } | null | undefined): number | null => {
    const record = getPpiflowRecord(design);
    const direct = record?.sample_index;
    if (typeof direct === 'number' && Number.isFinite(direct)) {
        return direct;
    }
    const match = typeof design?.name === 'string' ? design.name.match(/_ppiflow_sample(\d+)$/i) : null;
    if (!match) return null;
    const parsed = Number(match[1]);
    return Number.isFinite(parsed) ? parsed : null;
};

export const getPpiflowSourceKey = (design: { id?: string; name?: string; provenance?: unknown } | null | undefined): string => (
    getPpiflowSourceName(design) ?? design?.id ?? design?.name ?? ''
);

export const getPpiflowSourceOrdinal = (design: { name?: string; provenance?: unknown } | null | undefined): number | null => {
    const sourceName = getPpiflowSourceName(design);
    const match = typeof sourceName === 'string' ? sourceName.match(/^(\d+)_/) : null;
    if (!match) return null;
    const parsed = Number(match[1]);
    return Number.isFinite(parsed) ? parsed : null;
};

export const formatStageDescriptor = (family: unknown, mode: unknown): string | null => {
    const familyText = typeof family === 'string' ? family.trim() : '';
    const modeText = typeof mode === 'string' ? mode.trim() : '';
    if (!familyText && !modeText) return null;
    if (familyText && modeText) return `${familyText} • ${modeText}`;
    return familyText || modeText || null;
};

export const formatSourceSummary = (job: Job | null | undefined): string | null => {
    if (!job) return null;
    const stageLabel = formatStageDescriptor(job.source_stage_family, job.source_stage_mode);
    const count = typeof job.source_selection_count === 'number' ? job.source_selection_count : null;
    const dataset = typeof job.selection_dataset_name === 'string' && job.selection_dataset_name.trim() ? job.selection_dataset_name.trim() : null;
    const parts = [stageLabel, count != null ? `${count} selected inputs` : null, dataset ? `dataset ${dataset}` : null].filter(Boolean);
    return parts.length > 0 ? parts.join(' • ') : null;
};

export const formatLineagePathSummary = (
    producedFamily: unknown,
    producedMode: unknown,
    sourceFamily: unknown,
    sourceMode: unknown,
): string | null => {
    const produced = formatStageDescriptor(producedFamily, producedMode);
    const source = formatStageDescriptor(sourceFamily, sourceMode);
    if (source && produced) return `${source} → ${produced}`;
    return produced || source || null;
};

export const formatSequenceViewerText = (entries: StageSequenceEntry[]): string => {
    if (entries.length === 0) return '';
    const groupsPerLine = 5;
    const residuesPerGroup = 10;
    const residuesPerLine = groupsPerLine * residuesPerGroup;
    const totalLengthWidth = String(Math.max(...entries.map((entry) => entry.length))).length;

    return entries.map((entry) => {
        const chainHeader = /^chain\s+/i.test(entry.chain) ? entry.chain : `Chain ${entry.chain}`;
        const lines: string[] = [chainHeader];
        for (let start = 0; start < entry.sequence.length; start += residuesPerLine) {
            const chunk = entry.sequence.slice(start, start + residuesPerLine);
            const grouped = chunk.match(new RegExp(`.{1,${residuesPerGroup}}`, 'g'))?.join(' ') ?? chunk;
            const lineStart = String(start + 1).padStart(totalLengthWidth, ' ');
            const lineEnd = String(Math.min(start + residuesPerLine, entry.sequence.length)).padStart(totalLengthWidth, ' ');
            lines.push(`${lineStart}-${lineEnd}  ${grouped}`);
        }
        return lines.join('\n');
    }).join('\n\n');
};

export const parseChainIdList = (value: unknown): string[] => {
    if (typeof value !== 'string') return [];
    return value
        .split(/[|,]/)
        .map((token) => token.trim())
        .filter(Boolean);
};

export const filterStageSequenceToBinderChains = (
    sequenceValue: string,
    chainAvgValue: unknown,
    binderChainHint: unknown,
): string => {
    const binderChains = new Set(parseChainIdList(binderChainHint));
    if (!sequenceValue || binderChains.size === 0) return '';
    const filtered = parseStageSequenceEntries(sequenceValue, chainAvgValue)
        .filter((entry) => binderChains.has(entry.chain));
    if (!filtered.length) return '';
    return filtered.map((entry) => `${entry.chain}:${entry.sequence}`).join('|');
};

export const parseStageSequenceEntries = (
    sequenceValue: unknown,
    chainAvgValue: unknown,
    chainLabelsValue?: unknown,
): StageSequenceEntry[] => {
    if (typeof sequenceValue !== 'string' || !sequenceValue.trim()) return [];
    const chainAvg = asRecord(chainAvgValue);
    const chainLabels = typeof chainLabelsValue === 'string'
        ? chainLabelsValue
            .split(/[|,]/)
            .map((token) => token.trim())
            .filter(Boolean)
        : [];
    return sequenceValue
        .split('|')
        .map((token) => token.trim())
        .filter(Boolean)
        .map((token, index) => {
            const [chainLabel, rawSequence] = token.includes(':')
                ? token.split(':', 2)
                : [chainLabels[index] || (chainLabels.length === 1 ? chainLabels[0] : `Chain ${index + 1}`), token];
            const chain = String(chainLabel || '?').trim() || '?';
            const sequence = String(rawSequence || '').trim();
            const psceRaw = chainAvg?.[chain];
            return {
                chain,
                sequence,
                length: sequence.length,
                psce: typeof psceRaw === 'number' ? psceRaw : (typeof psceRaw === 'string' ? Number(psceRaw) : null),
            };
        })
        .filter((entry) => entry.sequence.length > 0);
};

export const getAvailableCdrLoopIds = (job: Job | null | undefined): string[] => {
    const selectedLoops = job?.params?.selected_cdr_loops;
    if (Array.isArray(selectedLoops) && selectedLoops.length > 0) {
        return selectedLoops.map((loopId) => String(loopId).trim().toUpperCase()).filter(Boolean);
    }
    const rawLoops = job?.params?.antibody_design_loops;
    if (typeof rawLoops === 'string' && rawLoops.trim()) {
        return rawLoops.split(',').map((loopId) => loopId.trim().toUpperCase()).filter(Boolean);
    }
    return ['H1', 'H2', 'H3'];
};
