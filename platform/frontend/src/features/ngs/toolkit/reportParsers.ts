import { inferPercentScaleFromBedText, normalizeModCode } from './methylationParser';
import {
    RELEVANT_METHYLATION_CODES,
    type MethylationLocus,
    type MultimerCandidateRow,
    type SummaryTable,
} from './types';

export function summaryTableLookup(table: SummaryTable | null | undefined): Map<string, string> {
    if (!table || table.header.length === 0) return new Map<string, string>();
    const metricIdx = table.header.findIndex((h) => h.trim().toLowerCase() === 'metric');
    const valueIdx = table.header.findIndex((h) => h.trim().toLowerCase() === 'value');
    if (metricIdx < 0 || valueIdx < 0) return new Map<string, string>();
    const lookup = new Map<string, string>();
    for (const row of table.rows) {
        const key = String(row[metricIdx] ?? '').trim().toLowerCase();
        if (!key) continue;
        lookup.set(key, String(row[valueIdx] ?? '').trim());
    }
    return lookup;
}


export async function fetchTextRange(url: string, maxBytes: number): Promise<string> {
    const response = await fetch(url, {
        headers: {
            Range: `bytes=0-${Math.max(maxBytes - 1, 0)}`,
        },
    });
    if (!response.ok) {
        throw new Error(`Failed to fetch ${url} (${response.status})`);
    }
    return response.text();
}

export function isFetchNotFoundError(error: unknown): boolean {
    const msg = error instanceof Error ? error.message : String(error);
    return /\b404\b/.test(msg);
}

export function parseSummaryTable(text: string): SummaryTable | null {
    const lines = text
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter((line) => line.length > 0 && !line.startsWith('#'));

    if (lines.length === 0) return null;
    const delimiter = lines[0].includes('\t') ? '\t' : (lines[0].includes(',') ? ',' : null);

    // modkit summary commonly emits key-value pairs. Render them as a 2-column table.
    if (!delimiter) {
        const kvRows = lines
            .map((line) => {
                const parts = line.split(/\s+/).filter(Boolean);
                if (parts.length < 2) return null;
                return [parts[0], parts.slice(1).join(' ')];
            })
            .filter((row): row is string[] => row !== null);
        if (kvRows.length > 0) {
            const table = {
                header: ['metric', 'value'],
                rows: kvRows.slice(0, 100),
            };
            return removeDeprecatedSummaryFields(table);
        }
    }

    const splitLine = (line: string): string[] => {
        if (delimiter === '\t' || delimiter === ',') return line.split(delimiter).map((v) => v.trim());
        return line.split(/\s+/).map((v) => v.trim());
    };

    const header = splitLine(lines[0]);
    const rows = lines.slice(1, 101).map(splitLine);
    const table = {
        header,
        rows,
    };
    return removeDeprecatedSummaryFields(table);
}

export function parseNumericMetricsFromSummaryTable(table: SummaryTable | null): Record<string, number> {
    if (!table || table.header.length === 0) return {};
    const firstCol = table.header[0]?.trim().toLowerCase();
    if (firstCol !== 'metric') return {};

    const metrics: Record<string, number> = {};
    for (const row of table.rows) {
        const key = String(row[0] ?? '').trim().toLowerCase();
        const valueRaw = String(row[1] ?? '').trim();
        if (!key) continue;
        const numeric = Number.parseFloat(valueRaw);
        if (Number.isFinite(numeric)) {
            metrics[key] = numeric;
        }
    }
    return metrics;
}

export function parseReadLengths(text: string, maxRows = 250000): number[] {
    const values: number[] = [];
    const lines = text.split(/\r?\n/).map(line => line.trim()).filter(line => line && !line.startsWith('#'));
    const header = lines[0]?.split('\t') || [];
    const nativeLengthColumn = header.indexOf('length_bp');
    for (const line of nativeLengthColumn >= 0 ? lines.slice(1) : lines) {
        // Native QC emits read_id/length_bp; legacy exports contain one length.
        // Do not parse a numeric read-ID prefix as the read length.
        const raw = nativeLengthColumn >= 0 ? line.split('\t')[nativeLengthColumn] : line;
        const value = Number(raw);
        if (!Number.isInteger(value) || value <= 0) continue;
        values.push(value);
        if (values.length >= maxRows) break;
    }
    return values;
}

export function parseMultimerCandidates(text: string, maxRows = 1000): MultimerCandidateRow[] {
    const rows: MultimerCandidateRow[] = [];
    const lines = text.split(/\r?\n/);
    for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line || line.startsWith('#')) continue;
        const cols = line.split('\t');
        if (cols.length < 2) continue;

        const readIndex = Number.parseInt(cols[0] ?? '', 10);
        const readLength = Number.parseInt(cols[1] ?? '', 10);
        const classification = String(cols[2] ?? '').trim();

        // Skip probable header rows.
        if (!Number.isFinite(readIndex) && !Number.isFinite(readLength) && classification) continue;

        rows.push({
            readIndex: Number.isFinite(readIndex) ? readIndex : null,
            readLength: Number.isFinite(readLength) ? readLength : null,
            classification: classification || 'candidate',
        });

        if (rows.length >= maxRows) break;
    }
    return rows;
}

export function removeDeprecatedSummaryFields(table: SummaryTable): SummaryTable {
    const normalizedHeader = table.header.map((col) => col.trim().toLowerCase());
    const deprecatedColumnIndexes = normalizedHeader
        .map((col, idx) => (col.includes('deprecated') ? idx : -1))
        .filter((idx) => idx >= 0);

    if (deprecatedColumnIndexes.length > 0) {
        const keepIndexes = table.header
            .map((_, idx) => idx)
            .filter((idx) => !deprecatedColumnIndexes.includes(idx));
        return {
            header: keepIndexes.map((idx) => table.header[idx]),
            rows: table.rows.map((row) => keepIndexes.map((idx) => row[idx] ?? '')),
        };
    }

    const metricIndex = normalizedHeader.indexOf('metric');
    if (metricIndex >= 0) {
        return {
            header: table.header,
            rows: table.rows.filter((row) => !String(row[metricIndex] ?? '').toLowerCase().includes('deprecated')),
        };
    }

    return table;
}

export function parseBedTopLoci(text: string, maxRows = 12): MethylationLocus[] {
    const loci: MethylationLocus[] = [];
    const percentScale = inferPercentScaleFromBedText(text);
    const lines = text.split(/\r?\n/);
    for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line || line.startsWith('#')) continue;
        const cols = line.split('\t');
        if (cols.length < 3) continue;

        const start0 = Number.parseInt(cols[1] ?? '', 10);
        const end = Number.parseInt(cols[2] ?? '', 10);
        if (!Number.isFinite(start0) || !Number.isFinite(end)) continue;
        const code = normalizeModCode(cols[3] || '');
        if (!RELEVANT_METHYLATION_CODES.has(code)) continue;

        const coverageValue = Number.parseFloat(cols[9] ?? '');
        const coverage = Number.isFinite(coverageValue) ? coverageValue : null;

        let percentValue = Number.parseFloat(cols[10] ?? '');
        if (!Number.isFinite(percentValue)) {
            percentValue = Number.parseFloat(cols[4] ?? '');
        }
        if (Number.isFinite(percentValue)) {
            percentValue *= percentScale;
        }
        const percentModified = Number.isFinite(percentValue) ? percentValue : null;

        loci.push({
            chrom: cols[0],
            start: start0 + 1,
            end,
            code,
            strand: cols[5] || '.',
            percentModified,
            coverage,
        });
    }

    const withPercent = loci
        .filter((locus) => locus.percentModified != null)
        .sort((a, b) => (b.percentModified ?? -1) - (a.percentModified ?? -1));

    if (withPercent.length > 0) return withPercent.slice(0, maxRows);
    return loci.slice(0, maxRows);
}

