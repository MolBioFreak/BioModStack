import { fastaRoster } from './fastaRoster';

export interface BulkBatchEntry {
    name: string;
    sequence: string;
    chains?: string[];
}

export type BulkBatchFormat = 'empty' | 'fasta' | 'csv' | 'tsv' | 'lines';

export interface SharedPartnerChain {
    index: number;
    label: string;
    sequence: string;
}

export interface ParsedBulkBatch {
    format: BulkBatchFormat;
    entries: BulkBatchEntry[];
    uniqueSequences: string[];
    chainCount: number;
    sharedPartnerChains: SharedPartnerChain[];
    error?: string;
}

export interface BulkBatchParseOptions {
    prefix?: string;
    filename?: string;
}

export interface BatchChunk<T extends { name: string; sequence: string } = BulkBatchEntry> {
    index: number;
    totalChunks: number;
    startIndex: number;
    endIndex: number;
    entries: T[];
}

export interface BatchChunkPlan<T extends { name: string; sequence: string } = BulkBatchEntry> {
    totalEntries: number;
    chunkSize: number;
    chunkCount: number;
    chunks: BatchChunk<T>[];
    summary: string;
}

export const DEFAULT_APO_CHUNK_SIZE = 10;
export const DEFAULT_COMPLEX_CHUNK_SIZE = 5;
export const AUTO_CHUNK_THRESHOLD = 10;

const NAME_HEADER_TOKENS = new Set([
    'name',
    'id',
    'sample',
    'sample_id',
    'sample_name',
    'variant',
    'variant_id',
    'variant_name',
    'design',
    'design_id',
    'design_name',
    'label',
    'title',
    'entry',
    'entry_id',
    'record',
    'record_id',
    'sequence_id',
    'seq_id',
    'protein_id',
    'binder_id',
    'target_id',
    'candidate',
    'candidate_id',
]);

const SEQUENCE_HEADER_TOKENS = new Set([
    'sequence',
    'seq',
    'sequences',
    'aa',
    'aa_seq',
    'aa_sequence',
    'amino_acid',
    'amino_acids',
    'protein',
    'protein_seq',
    'protein_sequence',
    'peptide',
    'peptide_seq',
    'peptide_sequence',
    'binder',
    'binder_seq',
    'binder_sequence',
    'target',
    'target_seq',
    'target_sequence',
    'antigen',
    'antigen_seq',
    'antigen_sequence',
    'heavy',
    'light',
    'vh',
    'vl',
    'hc',
    'lc',
    'chain',
]);

function normalizeHeaderToken(value: string): string {
    return value
        .trim()
        .toLowerCase()
        .replace(/[\s-]+/g, '_');
}

function isNameHeader(value: string): boolean {
    return NAME_HEADER_TOKENS.has(normalizeHeaderToken(value));
}

function isSequenceHeader(value: string): boolean {
    const token = normalizeHeaderToken(value);
    if (!token) return false;
    if (SEQUENCE_HEADER_TOKENS.has(token)) return true;
    return /^(?:chain|seq|sequence|protein|binder|target|partner)_[a-z0-9]+$/.test(token)
        || /^chain[a-z0-9]$/.test(token)
        || /^seq[0-9]+$/.test(token);
}

function stripBom(raw: string): string {
    return raw.startsWith('\uFEFF') ? raw.slice(1) : raw;
}

function cleanSequence(raw: string): string {
    return raw.replace(/\s+/g, '').toUpperCase();
}

function assertValidSequence(raw: string, rowNumber: number, name: string, chainSuffix = ''): string {
    const residues = cleanSequence(raw);
    if (!/^[A-Z]+$/.test(residues)) {
        const label = name ? ` (${name}${chainSuffix})` : chainSuffix ? ` (${chainSuffix.trim()})` : '';
        throw new Error(`Record ${rowNumber}${label} needs a nonempty sequence of letters A–Z.`);
    }
    return residues;
}

function defaultEntryName(prefix: string, index: number): string {
    const cleanPrefix = prefix.trim() || 'variant';
    return `${cleanPrefix}_${String(index + 1).padStart(3, '0')}`;
}

/** RFC 4180 delimited row parser supporting quoted values and escaped quotes. */
export function parseDelimitedRow(line: string, delimiter: ',' | '\t'): string[] {
    const cells: string[] = [];
    let current = '';
    let inQuotes = false;
    for (let i = 0; i < line.length; i += 1) {
        const ch = line[i];
        if (inQuotes) {
            if (ch === '"') {
                if (line[i + 1] === '"') {
                    current += '"';
                    i += 1;
                } else {
                    inQuotes = false;
                }
            } else {
                current += ch;
            }
        } else if (ch === '"' && current.length === 0) {
            inQuotes = true;
        } else if (ch === delimiter) {
            cells.push(current.trim());
            current = '';
        } else {
            current += ch;
        }
    }
    cells.push(current.trim());
    return cells;
}

function detectDelimiter(lines: string[], filename?: string): ',' | '\t' | null {
    const lowerFile = (filename || '').trim().toLowerCase();
    const fileIsTsv = lowerFile.endsWith('.tsv') || lowerFile.endsWith('.tab');
    const fileIsCsv = lowerFile.endsWith('.csv');

    const allHaveTab = lines.length > 0 && lines.every((line) => parseDelimitedRow(line, '\t').length >= 2);
    if (allHaveTab) return '\t';

    const allHaveComma = lines.length > 0 && lines.every((line) => parseDelimitedRow(line, ',').length >= 2);
    if (allHaveComma) return ',';

    if (fileIsTsv && lines.some((line) => line.includes('\t'))) return '\t';
    if (fileIsCsv && lines.some((line) => line.includes(','))) return ',';

    if ((fileIsCsv || fileIsTsv) && lines.length >= 2 && isSequenceHeader(lines[0])) {
        return fileIsTsv ? '\t' : ',';
    }
    return null;
}

function isLikelyHeaderRow(firstRow: string[], secondRow: string[] | undefined): boolean {
    if (firstRow.length === 0) return false;
    const anySeqHeader = firstRow.some(isSequenceHeader);
    const anyNameHeader = firstRow.some(isNameHeader);
    if (anySeqHeader) return true;
    if (anyNameHeader) {
        if (!secondRow) return true;
        // Treat as header if at least one non-name cell in row 1 is NOT a pure sequence
        // OR matches common non-AA header text while row 2 looks like sequences.
        const secondHasSequence = secondRow.slice(1).some((cell) => /^[A-Za-z\s]+$/.test(cell.trim()) && cell.trim().length >= 1);
        const firstHasNonSeqLabel = firstRow.some((cell) => /[_-\s0-9]/.test(cell.trim()) || isNameHeader(cell));
        if (secondHasSequence && firstHasNonSeqLabel) return true;
    }
    return false;
}

function collectUniqueFromEntries(entries: ReadonlyArray<BulkBatchEntry>): string[] {
    const seen = new Set<string>();
    const result: string[] = [];
    for (const entry of entries) {
        const list = entry.chains && entry.chains.length > 0 ? entry.chains : [entry.sequence];
        for (const seq of list) {
            const cleaned = cleanSequence(seq);
            if (cleaned && !seen.has(cleaned)) {
                seen.add(cleaned);
                result.push(cleaned);
            }
        }
    }
    return result;
}

function detectSharedPartnerChains(
    entries: ReadonlyArray<BulkBatchEntry>,
    chainHeaders: string[],
): SharedPartnerChain[] {
    if (entries.length === 0) return [];
    const maxChains = entries.reduce((max, entry) => Math.max(max, entry.chains?.length ?? 1), 1);
    if (maxChains <= 1) return [];
    const shared: SharedPartnerChain[] = [];
    for (let chainIndex = 1; chainIndex < maxChains; chainIndex += 1) {
        const firstSeq = entries[0].chains?.[chainIndex];
        if (!firstSeq) continue;
        if (entries.every((entry) => entry.chains?.[chainIndex] === firstSeq)) {
            const fallbackLabel = `Chain ${String.fromCharCode(65 + chainIndex)}`;
            shared.push({
                index: chainIndex,
                label: chainHeaders[chainIndex] || fallbackLabel,
                sequence: firstSeq,
            });
        }
    }
    return shared;
}

function parseDelimitedBatch(
    lines: string[],
    delimiter: ',' | '\t',
    prefix: string,
): ParsedBulkBatch {
    const format: BulkBatchFormat = delimiter === '\t' ? 'tsv' : 'csv';
    const rows = lines.map((line) => parseDelimitedRow(line, delimiter));
    const hasHeader = isLikelyHeaderRow(rows[0], rows[1]);
    const headerRow = hasHeader ? rows[0] : null;
    const dataRows = hasHeader ? rows.slice(1) : rows;

    if (dataRows.length === 0) {
        return {
            format,
            entries: [],
            uniqueSequences: [],
            chainCount: 0,
            sharedPartnerChains: [],
            error: 'No sequence rows found after the header row.',
        };
    }

    let nameColIndex = -1;
    let seqColIndices: number[] = [];
    let chainHeaders: string[] = [];

    if (headerRow) {
        nameColIndex = headerRow.findIndex(isNameHeader);
        seqColIndices = headerRow
            .map((cell, idx) => (isSequenceHeader(cell) ? idx : -1))
            .filter((idx) => idx >= 0 && idx !== nameColIndex);

        if (seqColIndices.length === 0) {
            if (headerRow.length === 1) {
                seqColIndices = [0];
                nameColIndex = -1;
            } else {
                const resolvedNameCol = nameColIndex >= 0 ? nameColIndex : 0;
                nameColIndex = resolvedNameCol;
                seqColIndices = headerRow
                    .map((_, idx) => idx)
                    .filter((idx) => idx !== resolvedNameCol);
            }
        }
        chainHeaders = seqColIndices.map((idx) => headerRow[idx]?.trim() || '');
    } else {
        const width = Math.max(...dataRows.map((row) => row.length));
        if (width === 1) {
            nameColIndex = -1;
            seqColIndices = [0];
        } else {
            nameColIndex = 0;
            seqColIndices = Array.from({ length: width - 1 }, (_, offset) => offset + 1);
        }
    }

    const entries: BulkBatchEntry[] = [];
    for (let i = 0; i < dataRows.length; i += 1) {
        const row = dataRows[i];
        const rowNumber = hasHeader ? i + 2 : i + 1;
        const rawName = nameColIndex >= 0 ? (row[nameColIndex] ?? '').trim() : '';
        const name = rawName || defaultEntryName(prefix, i);

        const rawChains = seqColIndices
            .map((colIdx, chainPos) => ({ raw: (row[colIdx] ?? '').trim(), chainPos }))
            .filter((item, idx) => idx === 0 || item.raw.length > 0);

        if (rawChains.length === 0 || !rawChains[0].raw) {
            throw new Error(`Record ${rowNumber} (${name}) needs a nonempty sequence of letters A–Z.`);
        }

        const validatedChains = rawChains.map((item) =>
            assertValidSequence(
                item.raw,
                rowNumber,
                name,
                rawChains.length > 1 ? ` chain ${item.chainPos + 1}` : '',
            ),
        );

        entries.push(
            validatedChains.length > 1
                ? { name, sequence: validatedChains[0], chains: validatedChains }
                : { name, sequence: validatedChains[0] },
        );
    }

    const chainCount = entries.reduce((max, entry) => Math.max(max, entry.chains?.length ?? 1), 0);
    return {
        format,
        entries,
        uniqueSequences: collectUniqueFromEntries(entries),
        chainCount,
        sharedPartnerChains: detectSharedPartnerChains(entries, chainHeaders),
    };
}

/**
 * Parse multi-FASTA, CSV/TSV (`name,sequence` or multi-chain `name,chain_a,chain_b,...`),
 * or plain line-separated sequences into normalized batch entries.
 */
export function parseBulkSequenceInput(
    raw: string,
    options: BulkBatchParseOptions = {},
): ParsedBulkBatch {
    const prefix = options.prefix ?? 'variant';
    const text = stripBom(raw).trim();
    if (!text) {
        return {
            format: 'empty',
            entries: [],
            uniqueSequences: [],
            chainCount: 0,
            sharedPartnerChains: [],
        };
    }

    try {
        if (/^>/m.test(text)) {
            const rows = fastaRoster(text, 'protein').rows.map(({ header, sequence }, index) => {
                const name = header.trim();
                if (!name) {
                    throw new Error(`FASTA record ${index + 1} needs a name.`);
                }
                return {
                    name,
                    sequence: assertValidSequence(sequence, index + 1, name),
                };
            });
            return {
                format: 'fasta',
                entries: rows,
                uniqueSequences: collectUniqueFromEntries(rows),
                chainCount: rows.length > 0 ? 1 : 0,
                sharedPartnerChains: [],
            };
        }

        const lines = text
            .split(/\r?\n/)
            .map((line) => line.trim())
            .filter(Boolean);

        const delimiter = detectDelimiter(lines, options.filename);
        if (delimiter) {
            return parseDelimitedBatch(lines, delimiter, prefix);
        }

        const rows: BulkBatchEntry[] = lines.map((line, index) => {
            const named = /^([^:]+?):\s*(.*)$/.exec(line) ?? /^(\S+)\s+(.+)$/.exec(line);
            const name = named?.[1].trim() || defaultEntryName(prefix, index);
            const seqRaw = named ? named[2] : line;
            return {
                name,
                sequence: assertValidSequence(seqRaw, index + 1, name),
            };
        });

        return {
            format: 'lines',
            entries: rows,
            uniqueSequences: collectUniqueFromEntries(rows),
            chainCount: rows.length > 0 ? 1 : 0,
            sharedPartnerChains: [],
        };
    } catch (error) {
        return {
            format: 'lines',
            entries: [],
            uniqueSequences: [],
            chainCount: 0,
            sharedPartnerChains: [],
            error: error instanceof Error ? error.message : 'Invalid sequence input.',
        };
    }
}

export function getDefaultBatchChunkSize(complexMode: boolean): number {
    return complexMode ? DEFAULT_COMPLEX_CHUNK_SIZE : DEFAULT_APO_CHUNK_SIZE;
}

export function clampBatchChunkSize(raw: unknown, fallback = DEFAULT_APO_CHUNK_SIZE): number {
    const parsed = Number.parseInt(String(raw ?? fallback), 10);
    if (!Number.isFinite(parsed) || parsed < 1) return fallback;
    return Math.min(500, parsed);
}

export function buildBatchChunkPlan<T extends { name: string; sequence: string }>(
    entries: readonly T[],
    requestedChunkSize: number,
): BatchChunkPlan<T> {
    const totalEntries = entries.length;
    const chunkSize = Number.isFinite(requestedChunkSize) && requestedChunkSize >= 1
        ? Math.trunc(requestedChunkSize)
        : Math.max(1, totalEntries);

    if (totalEntries === 0) {
        return {
            totalEntries: 0,
            chunkSize,
            chunkCount: 0,
            chunks: [],
            summary: '0 entries',
        };
    }

    const totalChunks = Math.ceil(totalEntries / chunkSize);
    const chunks: BatchChunk<T>[] = [];
    for (let i = 0; i < totalChunks; i += 1) {
        const startIndex = i * chunkSize;
        const endIndex = Math.min(totalEntries, startIndex + chunkSize);
        chunks.push({
            index: i,
            totalChunks,
            startIndex,
            endIndex,
            entries: entries.slice(startIndex, endIndex),
        });
    }

    const summary = totalChunks === 1
        ? `${totalEntries} ${totalEntries === 1 ? 'entry' : 'entries'} -> 1 chunk`
        : `${totalEntries} entries -> ${totalChunks} chunks of up to ${chunkSize}`;

    return {
        totalEntries,
        chunkSize,
        chunkCount: totalChunks,
        chunks,
        summary,
    };
}

export function formatBatchJobChunkPreview(totalEntries: number, chunkSize: number, autoSplit = true): string {
    if (totalEntries <= 0) return '0 sequences';
    const seqLabel = totalEntries === 1 ? 'sequence' : 'sequences';
    if (!autoSplit || !Number.isFinite(chunkSize) || chunkSize < 1 || totalEntries <= Math.trunc(chunkSize)) {
        return `${totalEntries} ${seqLabel} -> 1 job`;
    }
    const effective = Math.trunc(chunkSize);
    const jobs = Math.ceil(totalEntries / effective);
    return `${totalEntries} ${seqLabel} -> ${jobs} jobs of up to ${effective}`;
}

export function formatEntriesAsFasta(entries: ReadonlyArray<{ name: string; sequence: string }>): string {
    return entries
        .filter((entry) => entry && typeof entry.sequence === 'string' && entry.sequence.trim().length > 0)
        .map((entry, idx) => `>${(entry.name || `variant_${idx + 1}`).trim()}\n${cleanSequence(entry.sequence)}`)
        .join('\n');
}

export interface UniqueProteinExtractionInput {
    primarySequence?: string | null;
    batchEntries?: ReadonlyArray<{ sequence?: string | null; chains?: ReadonlyArray<string | null | undefined> }>;
    complexComponents?: ReadonlyArray<{ id?: string | null; type?: string | null; sequence?: string | null }>;
    complexMode?: boolean;
    batchComponentId?: string | null;
}

/**
 * Extract deduplicated unique protein monomer sequences needed for MSA prefetch
 * across the current primary/batch entries and complex protein/peptide components.
 */
export function extractUniqueProteinSequences(input: UniqueProteinExtractionInput): string[] {
    const seen = new Set<string>();
    const unique: string[] = [];

    const add = (raw: string | null | undefined) => {
        if (typeof raw !== 'string') return;
        const cleaned = raw.toUpperCase().replace(/[^A-Z]/g, '');
        if (!cleaned || seen.has(cleaned)) return;
        seen.add(cleaned);
        unique.push(cleaned);
    };

    const batchEntries = input.batchEntries ?? [];
    const hasBatch = batchEntries.length > 0;
    const replacedId = (input.batchComponentId || '').trim();

    if (hasBatch) {
        for (const entry of batchEntries) {
            if (entry.chains && entry.chains.length > 0) {
                for (const chainSeq of entry.chains) {
                    add(chainSeq);
                }
            } else {
                add(entry.sequence);
            }
        }
    } else {
        add(input.primarySequence);
    }

    if (input.complexMode && input.complexComponents) {
        for (const comp of input.complexComponents) {
            const compType = String(comp?.type || '').trim().toLowerCase();
            if (compType !== 'protein' && compType !== 'peptide') continue;
            const compId = String(comp?.id || '').trim();
            if (hasBatch && replacedId && compId === replacedId) continue;
            add(comp.sequence);
        }
    }

    return unique;
}
