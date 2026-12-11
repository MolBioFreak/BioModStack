import {
    MAX_PLOT_POINTS_PER_CODE,
    MODIFICATION_CODE_LABELS,
    REFERENCE_SEQUENCE_LINE_WIDTH,
    type HighlightedSequenceSegment,
    type MethylationPoint,
    type MethylationSeries,
    type MotifSiteCall,
    type SequenceBaseHighlight,
    type SequenceRow,
} from './types';

export interface ParsedBedRecord {
    chrom: string;
    position: number; // 1-based
    code: string;
    strand: string;
    percentModified: number | null;
    coverage: number | null;
    context: string;
}

export interface FastaRecord {
    id: string;
    sequence: string;
}

export function normalizeModCode(raw: string): string {
    const firstToken = raw.trim().toLowerCase().split(',')[0];
    if (!firstToken) return '';
    if (firstToken === '6ma' || firstToken === 'm6a') return 'a';
    if (firstToken === '5mc' || firstToken === 'm5c') return 'm';
    if (firstToken === '5hmc') return 'h';
    if (firstToken === '4mc') return '21839';
    return firstToken;
}

export function modificationCodeLabel(code: string): string {
    const normalized = normalizeModCode(code);
    return MODIFICATION_CODE_LABELS[normalized] || `Mod ${code || 'unknown'}`;
}

export function parseModkitBedRecords(text: string): ParsedBedRecord[] {
    const rows: ParsedBedRecord[] = [];
    const lines = text.split(/\r?\n/);
    for (const rawLine of lines) {
        const line = rawLine.trim();
        if (!line || line.startsWith('#')) continue;
        const cols = line.split('\t');
        if (cols.length < 11) continue;

        const start0 = Number.parseInt(cols[1] ?? '', 10);
        if (!Number.isFinite(start0)) continue;

        const coverageValue = Number.parseFloat(cols[9] ?? '');
        const coverage = Number.isFinite(coverageValue) ? coverageValue : null;
        const percentValue = Number.parseFloat(cols[10] ?? '');
        const percentModified = Number.isFinite(percentValue) ? percentValue : null;

        rows.push({
            chrom: cols[0] ?? 'unknown',
            position: start0 + 1,
            code: normalizeModCode(cols[3] || ''),
            strand: cols[5] || '.',
            percentModified,
            coverage,
            context: cols[3] || '',
        });
    }
    return rows;
}

export function inferPercentScaleFromBedText(_text: string): number {
    return 1;
}

export function aggregateMethylationSeries(records: ParsedBedRecord[]): MethylationSeries[] {
    const byCode = new Map<string, Map<string, { chrom: string; position: number; weighted: number; weight: number; coverage: number }>>();

    for (const record of records) {
        const code = record.code || 'unknown';
        let codeMap = byCode.get(code);
        if (!codeMap) {
            codeMap = new Map();
            byCode.set(code, codeMap);
        }
        const key = `${record.chrom}:${record.position}`;
        let acc = codeMap.get(key);
        if (!acc) {
            acc = { chrom: record.chrom, position: record.position, weighted: 0, weight: 0, coverage: 0 };
            codeMap.set(key, acc);
        }
        const weight = record.coverage && record.coverage > 0 ? record.coverage : 1;
        if (record.percentModified != null) {
            acc.weighted += record.percentModified * weight;
            acc.weight += weight;
        }
        if (record.coverage != null && record.coverage > acc.coverage) {
            acc.coverage = record.coverage;
        }
    }

    const allSeries: MethylationSeries[] = [];
    for (const [code, pointsMap] of byCode.entries()) {
        let points: MethylationPoint[] = Array.from(pointsMap.values())
            .map((v) => ({
                chrom: v.chrom,
                position: v.position,
                code,
                percentModified: v.weight > 0 ? v.weighted / v.weight : null,
                coverage: v.coverage > 0 ? v.coverage : null,
            }))
            .sort((a, b) => a.position - b.position);

        if (points.length > MAX_PLOT_POINTS_PER_CODE) {
            const stride = Math.ceil(points.length / MAX_PLOT_POINTS_PER_CODE);
            points = points.filter((_, idx) => idx % stride === 0);
        }

        allSeries.push({
            code,
            label: modificationCodeLabel(code),
            points,
        });
    }

    return allSeries.sort((a, b) => a.label.localeCompare(b.label));
}

export function parseFastaRecords(text: string): FastaRecord[] {
    const records: FastaRecord[] = [];
    let currentId: string | null = null;
    let chunks: string[] = [];

    for (const rawLine of text.split(/\r?\n/)) {
        const line = rawLine.trim();
        if (!line) continue;
        if (line.startsWith('>')) {
            if (currentId && chunks.length > 0) {
                records.push({ id: currentId, sequence: chunks.join('').toUpperCase() });
            }
            currentId = line.slice(1).trim().split(/\s+/)[0] || null;
            chunks = [];
        } else if (currentId) {
            chunks.push(line);
        }
    }

    if (currentId && chunks.length > 0) {
        records.push({ id: currentId, sequence: chunks.join('').toUpperCase() });
    }

    return records;
}

export function findMotifStarts(
    sequence: string,
    motifRegex: RegExp,
    topology: 'circular' | 'linear' = 'linear',
): Array<{ start: number; context: string; originSpanning: boolean }> {
    const seqLen = sequence.length;
    if (seqLen === 0) return [];
    const scanSeq = topology === 'circular' && seqLen >= 4 ? sequence + sequence.slice(0, 4) : sequence;
    const hits: Array<{ start: number; context: string; originSpanning: boolean }> = [];
    const regex = new RegExp(motifRegex.source, motifRegex.flags.includes('g') ? motifRegex.flags : `${motifRegex.flags}g`);
    let match: RegExpExecArray | null;
    while ((match = regex.exec(scanSeq)) !== null) {
        const captured = match[1] || match[0];
        if (!captured) {
            regex.lastIndex += 1;
            continue;
        }
        if (match.index < seqLen) {
            hits.push({
                start: match.index,
                context: captured,
                originSpanning: match.index + captured.length > seqLen,
            });
        }
        if (match.index === regex.lastIndex) {
            regex.lastIndex += 1;
        }
    }
    return hits;
}

/**
 * Strand-aware lookup keyed by chrom:position:code:strand (W4-B2).
 * Keeps '+' and '-' calls distinct instead of merging opposing strands.
 */
export function buildPositionCodeLookup(
    records: ParsedBedRecord[],
): Map<string, { weighted: number; weight: number; coverage: number }> {
    const lookup = new Map<string, { weighted: number; weight: number; coverage: number }>();
    for (const record of records) {
        const strand = record.strand === '+' || record.strand === '-' ? record.strand : '.';
        const key = `${record.chrom}:${record.position}:${record.code}:${strand}`;
        let entry = lookup.get(key);
        if (!entry) {
            entry = { weighted: 0, weight: 0, coverage: 0 };
            lookup.set(key, entry);
        }
        const weight = record.coverage && record.coverage > 0 ? record.coverage : 1;
        if (record.percentModified != null) {
            entry.weighted += record.percentModified * weight;
            entry.weight += weight;
        }
        if (record.coverage != null && record.coverage > entry.coverage) {
            entry.coverage = record.coverage;
        }
    }
    return lookup;
}

export function lookupCodePercent(
    lookup: Map<string, { weighted: number; weight: number; coverage: number }>,
    chrom: string,
    position: number,
    code: string,
    strand?: '+' | '-',
): { percent: number | null; coverage: number | null } {
    const primaryKey = strand ? `${chrom}:${position}:${code}:${strand}` : `${chrom}:${position}:${code}:.`;
    const entry = lookup.get(primaryKey) ?? lookup.get(`${chrom}:${position}:${code}:.`);
    if (!entry) return { percent: null, coverage: null };
    const percent = entry.weight > 0 ? entry.weighted / entry.weight : null;
    const coverage = entry.coverage > 0 ? entry.coverage : null;
    return { percent, coverage };
}

function wrap1Based(pos1Based: number, seqLen: number): number {
    if (seqLen <= 0) return pos1Based;
    return ((pos1Based - 1) % seqLen) + 1;
}

export function buildDamDcmCalls(
    records: ParsedBedRecord[],
    fastaText: string,
    topology: 'circular' | 'linear' = 'circular',
): {
    damSites: MotifSiteCall[];
    dcmSites: MotifSiteCall[];
    referenceName: string | null;
    referenceLength: number | null;
    referenceSequence: string | null;
} {
    const fastaRecords = parseFastaRecords(fastaText);
    if (fastaRecords.length === 0) {
        return { damSites: [], dcmSites: [], referenceName: null, referenceLength: null, referenceSequence: null };
    }

    const chromCounts = new Map<string, number>();
    for (const record of records) {
        chromCounts.set(record.chrom, (chromCounts.get(record.chrom) || 0) + 1);
    }
    const mostFrequentChrom = Array.from(chromCounts.entries()).sort((a, b) => b[1] - a[1])[0]?.[0];
    const selectedRef = fastaRecords.find((rec) => rec.id === mostFrequentChrom) || fastaRecords[0];
    const chrom = selectedRef.id;
    const seqLen = selectedRef.sequence.length;
    const lookup = buildPositionCodeLookup(records);

    const damStarts = findMotifStarts(selectedRef.sequence, /(?=(GATC))/gi, topology);
    const dcmStarts = findMotifStarts(selectedRef.sequence, /(?=(CC[AT]GG))/gi, topology);

    const damSites: MotifSiteCall[] = [];
    for (const hit of damStarts) {
        // GATC plus-strand adenine at start+2 (1-based), opposite-strand adenine at start+3 (wrapped if circular).
        const plusPos = wrap1Based(hit.start + 2, seqLen);
        const minusPos = wrap1Based(hit.start + 3, seqLen);
        const pairKey = `${chrom}:Dam:${hit.start + 1}`;
        const plus = lookupCodePercent(lookup, chrom, plusPos, 'a', '+');
        const minus = lookupCodePercent(lookup, chrom, minusPos, 'a', '-');
        damSites.push({
            chrom,
            motif: 'Dam',
            position: plusPos,
            context: hit.context,
            strand: '+',
            pairKey,
            percentModified: plus.percent,
            coverage: plus.coverage,
        });
        damSites.push({
            chrom,
            motif: 'Dam',
            position: minusPos,
            context: hit.context,
            strand: '-',
            pairKey,
            percentModified: minus.percent,
            coverage: minus.coverage,
        });
    }

    const dcmSites: MotifSiteCall[] = [];
    for (const hit of dcmStarts) {
        // CCWGG second cytosine at start+2 (1-based), opposite-strand second cytosine at start+4 (wrapped if circular).
        const plusPos = wrap1Based(hit.start + 2, seqLen);
        const minusPos = wrap1Based(hit.start + 4, seqLen);
        const pairKey = `${chrom}:Dcm:${hit.start + 1}`;
        // Dcm writes 5mC. 5hmC is a different modification and is never folded into the Dcm figure.
        const plus = lookupCodePercent(lookup, chrom, plusPos, 'm', '+');
        const minus = lookupCodePercent(lookup, chrom, minusPos, 'm', '-');
        dcmSites.push({
            chrom,
            motif: 'Dcm',
            position: plusPos,
            context: hit.context,
            strand: '+',
            pairKey,
            percentModified: plus.percent,
            coverage: plus.coverage,
        });
        dcmSites.push({
            chrom,
            motif: 'Dcm',
            position: minusPos,
            context: hit.context,
            strand: '-',
            pairKey,
            percentModified: minus.percent,
            coverage: minus.coverage,
        });
    }

    return {
        damSites,
        dcmSites,
        referenceName: selectedRef.id,
        referenceLength: seqLen,
        referenceSequence: selectedRef.sequence,
    };
}

export function formatSequenceContext(sequence: string, position: number, flank = 12): { text: string; start: number; end: number } {
    const clampedPos = Math.max(1, Math.min(sequence.length, position));
    const start = Math.max(1, clampedPos - flank);
    const end = Math.min(sequence.length, clampedPos + flank);
    const prefix = sequence.slice(start - 1, clampedPos - 1);
    const base = sequence.charAt(clampedPos - 1) || 'N';
    const suffix = sequence.slice(clampedPos, end);
    return { text: `${prefix}[${base}]${suffix}`, start, end };
}

export function buildSequenceRows(sequence: string, lineWidth = REFERENCE_SEQUENCE_LINE_WIDTH): SequenceRow[] {
    if (!sequence) return [];
    const rows: SequenceRow[] = [];
    for (let start = 1; start <= sequence.length; start += lineWidth) {
        const end = Math.min(sequence.length, start + lineWidth - 1);
        rows.push({ start, end, bases: sequence.slice(start - 1, end) });
    }
    return rows;
}

export function clampNumber(value: number, min: number, max: number): number {
    return Math.min(max, Math.max(min, value));
}

export function toAlphaColor(color: string, alpha: number): string {
    const clampedAlpha = clampNumber(alpha, 0, 1);
    const normalized = color.trim();
    const hex = normalized.startsWith('#') ? normalized.slice(1) : normalized;
    if (/^[0-9a-fA-F]{3}$/.test(hex)) {
        const r = parseInt(hex[0] + hex[0], 16);
        const g = parseInt(hex[1] + hex[1], 16);
        const b = parseInt(hex[2] + hex[2], 16);
        return `rgba(${r}, ${g}, ${b}, ${clampedAlpha.toFixed(3)})`;
    }
    if (/^[0-9a-fA-F]{6}$/.test(hex)) {
        const r = parseInt(hex.slice(0, 2), 16);
        const g = parseInt(hex.slice(2, 4), 16);
        const b = parseInt(hex.slice(4, 6), 16);
        return `rgba(${r}, ${g}, ${b}, ${clampedAlpha.toFixed(3)})`;
    }
    return normalized;
}

export function percentToHighlightAlpha(percentModified: number): number {
    const normalized = clampNumber(percentModified, 0, 100) / 100;
    return 0.12 + (0.72 * normalized);
}

export function buildHighlightedSequenceSegments(
    row: SequenceRow,
    highlightsByPosition: Map<number, SequenceBaseHighlight>,
    selectedPosition: number | null,
): HighlightedSequenceSegment[] {
    const segments: HighlightedSequenceSegment[] = [];
    let plainBuffer = '';
    let plainStartPos = row.start;

    const flushPlain = () => {
        if (!plainBuffer) return;
        segments.push({ text: plainBuffer, position: plainStartPos, highlight: null, isSelected: false });
        plainBuffer = '';
    };

    for (let offset = 0; offset < row.bases.length; offset += 1) {
        const position = row.start + offset;
        const base = row.bases.charAt(offset);
        const highlight = highlightsByPosition.get(position) || null;
        const isSelected = selectedPosition != null && selectedPosition === position;
        if (!highlight && !isSelected) {
            if (plainBuffer.length === 0) plainStartPos = position;
            plainBuffer += base;
            continue;
        }
        flushPlain();
        segments.push({ text: base, position, highlight, isSelected });
    }

    flushPlain();
    return segments;
}
