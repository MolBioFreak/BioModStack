/**
 * Helpers for Tier-2 content-addressed externalized payload pointers (__bms_blob_ref__).
 *
 * The backend externalizes large inline payloads (MSAs, rosters, provenance blobs,
 * execution plan snapshots) into content-addressed files under BMS_DATA_DIR/blobs/sha256/
 * and stores compact pointer objects in JSON columns. Frontend inspectors and clone/rerun
 * flows must never render raw pointer JSON, coerce them to "[object Object]", or send
 * raw pointer dicts back in new job submissions.
 */

export const BMS_BLOB_REF_KEY = '__bms_blob_ref__' as const;

export interface BmsBlobRef {
    __bms_blob_ref__: true;
    sha256: string;
    ext?: string;
    encoding?: string;
    kind?: string;
    size_bytes?: number;
    compressed_bytes?: number;
    rel_path?: string;
    summary?: Record<string, unknown>;
}

export function isBmsBlobRef(value: unknown): value is BmsBlobRef {
    if (value === null || typeof value !== 'object' || Array.isArray(value)) return false;
    const rec = value as Record<string, unknown>;
    return rec[BMS_BLOB_REF_KEY] === true && typeof rec.sha256 === 'string' && rec.sha256.length > 0;
}

export function formatBmsBlobRefBytes(bytes: unknown): string | null {
    if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return null;
    if (bytes < 1024) return `${Math.round(bytes)} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatBmsBlobRefSummary(ref: BmsBlobRef): string {
    const parts: string[] = [];
    const sizeLabel = formatBmsBlobRefBytes(ref.size_bytes);
    if (sizeLabel) parts.push(sizeLabel);
    if (typeof ref.rel_path === 'string' && ref.rel_path.trim()) {
        parts.push(ref.rel_path.trim());
    }
    parts.push(`sha256 ${ref.sha256.slice(0, 12)}`);
    const kindLabel = typeof ref.kind === 'string' && ref.kind.trim() ? `${ref.kind.trim()} payload` : 'payload';
    return `Externalized ${kindLabel} (${parts.join(', ')})`;
}

export function blobRefToRelPath(value: unknown): string | undefined {
    if (!isBmsBlobRef(value)) return undefined;
    return typeof value.rel_path === 'string' && value.rel_path.trim() ? value.rel_path.trim() : undefined;
}

export function safeInlineMsaString(value: unknown): string | undefined {
    if (typeof value !== 'string') return undefined;
    return value;
}

export function sanitizeDisplayValue(value: unknown, depth = 0): unknown {
    if (depth > 16 || value === null || value === undefined || typeof value !== 'object') {
        return value;
    }
    if (isBmsBlobRef(value)) {
        return formatBmsBlobRefSummary(value);
    }
    if (Array.isArray(value)) {
        return value.map((item) => sanitizeDisplayValue(item, depth + 1));
    }
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
        out[k] = sanitizeDisplayValue(v, depth + 1);
    }
    return out;
}

const STALE_CLONE_KEYS = new Set(['execution_plan_approval']);

function stripBlobRefsInner(value: unknown, depth: number): unknown {
    if (depth > 16 || value === null || value === undefined || typeof value !== 'object') {
        return value;
    }
    if (isBmsBlobRef(value)) {
        return undefined;
    }
    if (Array.isArray(value)) {
        const cleaned: unknown[] = [];
        for (const item of value) {
            if (isBmsBlobRef(item)) continue;
            cleaned.push(stripBlobRefsInner(item, depth + 1));
        }
        return cleaned;
    }
    const record = value as Record<string, unknown>;
    const out: Record<string, unknown> = {};
    for (const [key, entry] of Object.entries(record)) {
        if (STALE_CLONE_KEYS.has(key)) continue;
        if ((key === 'unpairedMsa' || key === 'pairedMsa') && isBmsBlobRef(entry)) {
            const pathKey = key === 'unpairedMsa' ? 'unpairedMsaPath' : 'pairedMsaPath';
            const relPath = blobRefToRelPath(entry);
            if (relPath && typeof record[pathKey] !== 'string' && out[pathKey] === undefined) {
                out[pathKey] = relPath;
            }
            continue;
        }
        if (isBmsBlobRef(entry)) continue;
        out[key] = stripBlobRefsInner(entry, depth + 1);
    }
    return out;
}

export function stripBlobRefsForResubmission<T>(value: T): T {
    if (value === null || value === undefined || typeof value !== 'object') return value;
    if (isBmsBlobRef(value)) return {} as T;
    return stripBlobRefsInner(value, 0) as T;
}
