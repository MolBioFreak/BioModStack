import { object } from '../components/BioXpMethodFields';
import type { MethodValue } from './bioxpMethods';

const TERMINAL_RUN_STATUSES = new Set([
    'completed', 'succeeded', 'failed', 'aborted', 'stopped', 'interrupted', 'error', 'cancelled',
]);
export const isTerminalRunStatus = (status: unknown): boolean =>
    typeof status === 'string' && TERMINAL_RUN_STATUSES.has(status.toLowerCase());

export const enc = encodeURIComponent;
export const clone = <T,>(v: T): T => v === undefined ? v : JSON.parse(JSON.stringify(v));
export const recordEqual = (a: unknown, b: unknown): boolean => {
    if (a === b) return true;
    if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => recordEqual(v, b[i]));
    if (a && b && typeof a === 'object' && typeof b === 'object') {
        const x = object(a), y = object(b);
        return Object.keys(x).length === Object.keys(y).length && Object.keys(x).every(k => Object.hasOwn(y, k) && recordEqual(x[k], y[k]));
    }
    return false;
};
export function download(value: unknown, filename: string) {
    const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' }));
    const a = document.createElement('a'); a.href = url; a.download = filename; a.click(); URL.revokeObjectURL(url);
}
export const reportProvenance = (report: MethodValue | null): MethodValue[] => {
    const rows = object(object(report?.method_snapshot).compilation).provenance;
    return Array.isArray(rows) ? rows as MethodValue[] : [];
};
export const schemas = (raw: MethodValue) => object(raw.method_schema ?? raw.method ?? raw);
export type RunEntry = {
    jobId: string; key: string; generation: number; snapshot: MethodValue; refused?: boolean;
    name: string; startedAt: string; saved?: { id: string; revision: number } | null;
};
const RUNS_KEY = 'bms.bioxp.method-runs.v2';
export const MAX_RUNS = 25;
const validRun = (value: unknown): value is RunEntry => {
    const v = object(value);
    return typeof v.jobId === 'string' && /^protocol-live-[a-f0-9]{64}$/.test(v.jobId) && typeof v.key === 'string' && typeof v.generation === 'number';
};
export function readRuns(): RunEntry[] {
    try {
        const list = JSON.parse(localStorage.getItem(RUNS_KEY) ?? 'null');
        if (Array.isArray(list)) return list.filter(validRun).slice(0, MAX_RUNS);
        const legacy = JSON.parse(localStorage.getItem('bms.bioxp.method-run.v1') ?? 'null');
        return validRun(legacy) ? [{ ...legacy, name: String(object(object(legacy.snapshot).method).name || 'Method run'), startedAt: legacy.startedAt ?? '' }] : [];
    } catch { return []; }
}
/** Bounded browser list of this browser's runs; robot history stays authoritative. */
export function writeRuns(runs: RunEntry[]): string | null {
    for (let kept = runs.slice(0, MAX_RUNS); kept.length; kept = kept.slice(0, -1)) {
        try {
            localStorage.setItem(RUNS_KEY, JSON.stringify(kept));
            return kept.length < runs.length ? 'Older runs were dropped from this browser list; robot history still has them.' : null;
        } catch { /* try fewer */ }
    }
    return 'Browser run list unavailable; keep the job ID. Submission behavior is unchanged.';
}
export const when = (iso: unknown) => {
    const d = typeof iso === 'string' && iso ? new Date(iso) : null;
    return d && !Number.isNaN(d.getTime()) ? d.toLocaleString() : 'start time not recorded';
};
export const plainContext = (context: unknown) =>
    Object.entries(object(context))
        .filter(([, v]) => v !== null && v !== undefined && typeof v !== 'object')
        .map(([k, v]) => `${k.replaceAll('_', ' ')} ${String(v)}`)
        .join(', ');
