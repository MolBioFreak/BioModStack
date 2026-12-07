import type { OntRunUntilCriteria } from '../../lib/api';

export const count = (value: number) => value.toLocaleString('en-US');

export const bases = (value: number) => {
    if (value >= 1e9) return `${(value / 1e9).toFixed(2)} Gb`;
    if (value >= 1e6) return `${(value / 1e6).toFixed(2)} Mb`;
    if (value >= 1e3) return `${(value / 1e3).toFixed(1)} kb`;
    return `${value} b`;
};

export const formatBytes = (value: number) => {
    if (value >= 1e12) return `${(value / 1e12).toFixed(2)} TB`;
    if (value >= 1e9) return `${(value / 1e9).toFixed(2)} GB`;
    if (value >= 1e6) return `${(value / 1e6).toFixed(1)} MB`;
    if (value >= 1e3) return `${(value / 1e3).toFixed(1)} KB`;
    return `${value} B`;
};

export const percent = (value: number) => `${Math.round(value * 100)}%`;

export const ACTIVITY = [
    { key: 'sequencing', label: 'Sequencing', color: '#7ed321' },
    { key: 'pore', label: 'Open pore', color: '#2e7d32' },
    { key: 'recovering', label: 'Recovering', color: '#1565c0' },
    { key: 'inactive', label: 'Inactive', color: '#81d4fa' },
    { key: 'unclassified', label: 'Unclassified', color: '#6b7280' },
] as const;

export const CUMULATIVE = [
    { key: 'estimated_selected_bases', label: 'Estimated', color: '#60a5fa' },
    { key: 'basecalled_pass_bases', label: 'Basecalled, passed', color: '#7ed321' },
    { key: 'basecalled_fail_bases', label: 'Basecalled, failed', color: '#f87171' },
] as const;

export const CHANNEL_LEGEND = [
    { key: 'sequencing', label: 'Sequencing / Strand', color: '#7ed321' },
    { key: 'pore', label: 'Single / Open pore', color: '#2e7d32' },
    { key: 'recovering', label: 'Recovering / Adapter', color: '#1565c0' },
    { key: 'inactive', label: 'Unavailable / Saturated', color: '#f59e0b' },
    { key: 'zero', label: 'Zero / Dead', color: '#64748b' },
    { key: 'other', label: 'Other / Unclassified', color: '#475569' },
] as const;

export const W = 560;
export const H = 170;
export const PAD = { left: 62, right: 12, top: 12, bottom: 22 };
export const plotW = W - PAD.left - PAD.right;
export const plotH = H - PAD.top - PAD.bottom;
export const CELL_CLASS = 'px-2 py-1 text-right tabular-nums';

export const runTime = (seconds: number) => {
    const safe = Math.max(0, Math.round(seconds));
    const hours = Math.floor(safe / 3600);
    const minutes = Math.floor((safe % 3600) / 60);
    return hours ? `${hours}h ${minutes}m` : `${minutes}m`;
};

export function formatPhaseLabel(phase?: string | null): string | null {
    if (!phase) return null;
    const cleaned = phase
        .replace(/^PHASE_/, '')
        .replace(/^PROTOCOL_/, '')
        .toLowerCase()
        .replace(/_/g, ' ');
    return cleaned.charAt(0).toUpperCase() + cleaned.slice(1);
}

export function errorDetail(error: unknown, fallback: string): string {
    if (error && typeof error === 'object') {
        const resp = (error as { response?: { data?: { detail?: unknown } } }).response;
        const detail = resp?.data?.detail;
        if (typeof detail === 'string') return detail;
        if (detail && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string') {
            return (detail as { message: string }).message;
        }
        if (error instanceof Error) return error.message;
    }
    return fallback;
}

export function classifyChannelColor(state: string, group: string): { key: string; color: string } {
    const s = `${group} ${state}`.toLowerCase();
    if (s.includes('strand') || s.includes('sequenc')) return { key: 'sequencing', color: '#7ed321' };
    if (s.includes('pore') && !s.includes('no_pore') && !s.includes('unavailable')) return { key: 'pore', color: '#2e7d32' };
    if (s.includes('recover') || s.includes('adapter') || s.includes('unblock') || s.includes('pending')) return { key: 'recovering', color: '#1565c0' };
    if (s.includes('saturat') || s.includes('multiple') || s.includes('unavail') || s.includes('inactive')) return { key: 'inactive', color: '#f59e0b' };
    if (s.includes('zero') || s.includes('dead') || s.includes('disabled')) return { key: 'zero', color: '#64748b' };
    return { key: 'other', color: '#475569' };
}

export interface RunUntilDraft {
    runtimeHours: string;
    estimatedBasesGb: string;
    passedBasesGb: string;
    availablePoresPercent: string;
    numberAvailablePores: string;
    readCount: string;
    coverage: string;
}

export const emptyRunUntilDraft = (): RunUntilDraft => ({
    runtimeHours: '',
    estimatedBasesGb: '',
    passedBasesGb: '',
    availablePoresPercent: '',
    numberAvailablePores: '',
    readCount: '',
    coverage: '',
});

export function criteriaToDraft(criteria?: OntRunUntilCriteria | null): RunUntilDraft {
    if (!criteria) return emptyRunUntilDraft();
    return {
        runtimeHours: criteria.runtime_seconds != null ? String(Number((criteria.runtime_seconds / 3600).toFixed(2))) : '',
        estimatedBasesGb: criteria.estimated_bases != null ? String(Number((criteria.estimated_bases / 1e9).toFixed(3))) : '',
        passedBasesGb: criteria.passed_basecalled_bases != null ? String(Number((criteria.passed_basecalled_bases / 1e9).toFixed(3))) : '',
        availablePoresPercent: criteria.available_pores_percent != null ? String(criteria.available_pores_percent) : '',
        numberAvailablePores: criteria.number_available_pores != null ? String(criteria.number_available_pores) : '',
        readCount: criteria.read_count != null ? String(criteria.read_count) : '',
        coverage: criteria.coverage != null ? String(criteria.coverage) : '',
    };
}

export function draftToCriteria(draft: RunUntilDraft): OntRunUntilCriteria | undefined {
    const out: OntRunUntilCriteria = {};
    if (draft.runtimeHours.trim() !== '' && Number(draft.runtimeHours) > 0) {
        out.runtime_seconds = Math.round(Number(draft.runtimeHours) * 3600);
    }
    if (draft.estimatedBasesGb.trim() !== '' && Number(draft.estimatedBasesGb) > 0) {
        out.estimated_bases = Math.round(Number(draft.estimatedBasesGb) * 1e9);
    }
    if (draft.passedBasesGb.trim() !== '' && Number(draft.passedBasesGb) > 0) {
        out.passed_basecalled_bases = Math.round(Number(draft.passedBasesGb) * 1e9);
    }
    if (draft.availablePoresPercent.trim() !== '' && Number(draft.availablePoresPercent) >= 0) {
        out.available_pores_percent = Number(draft.availablePoresPercent);
    }
    if (draft.numberAvailablePores.trim() !== '' && Number(draft.numberAvailablePores) >= 0) {
        out.number_available_pores = Math.round(Number(draft.numberAvailablePores));
    }
    if (draft.readCount.trim() !== '' && Number(draft.readCount) > 0) {
        out.read_count = Math.round(Number(draft.readCount));
    }
    if (draft.coverage.trim() !== '' && Number(draft.coverage) > 0) {
        out.coverage = Number(draft.coverage);
    }
    return Object.keys(out).length ? out : undefined;
}
