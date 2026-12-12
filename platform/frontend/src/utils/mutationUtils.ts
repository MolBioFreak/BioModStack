import { findResidueByAuthorNumber, type Chain } from './pdbUtils';

export type MutationType = 'substitution' | 'insertion' | 'deletion';

export interface Mutation {
    position: number;
    from: string;
    to: string;
    type?: MutationType;
}

export interface MutationRegion {
    id: string;
    start: number;
    end: number;
    enabled: boolean;
}

export interface VariantSequence {
    name: string;
    sequence: string;
    mutations: Mutation[];
}

export type MutatedVariant = VariantSequence;

export type SubstitutionStrategy = 'random' | 'conservative' | 'nonconservative' | 'custom';

export const STANDARD_AMINO_ACIDS = ['A', 'C', 'D', 'E', 'F', 'G', 'H', 'I', 'K', 'L', 'M', 'N', 'P', 'Q', 'R', 'S', 'T', 'V', 'W', 'Y'];
export const AMINO_ACIDS = STANDARD_AMINO_ACIDS;

export const AA_GROUPS = {
    aliphatic: ['A', 'V', 'L', 'I', 'M'],
    aromatic: ['F', 'Y', 'W'],
    hydroxyl: ['S', 'T'],
    basic: ['K', 'R', 'H'],
    acidicAmide: ['D', 'E', 'N', 'Q'],
    special: ['C', 'G', 'P'],
} as const;

const CONSERVATIVE_GROUPS: readonly (readonly string[])[] = Object.values(AA_GROUPS);

export interface MutationLibraryOptions {
    customAA?: string[];
    allowedAAs?: string[];
    blockedAAs?: string[];
    excludedPositions?: number[];
    excludeFromResidues?: string[];
    mutationCountMode?: 'range' | 'exact' | 'set';
    mutationCount?: number;
    mutationCountSet?: number[];
    allowInsertions?: boolean;
    allowDeletions?: boolean;
    indelSizes?: number[];
    indelProbability?: number;
    seed?: number;
    maxRetries?: number;
    namePrefix?: string;
}

export interface SsmLibraryOptions {
    customAA?: string[];
    allowedAAs?: string[];
    blockedAAs?: string[];
    excludedPositions?: number[];
    excludeFromResidues?: string[];
    includeWildType?: boolean;
    namePrefix?: string;
}

export interface AlanineScanOptions {
    targetAA?: string;
    alanineFallback?: string;
    excludedPositions?: number[];
    excludeFromResidues?: string[];
    namePrefix?: string;
}

export interface ParsedMutationResult {
    mutations: Mutation[];
    errors: string[];
}

function createRng(seed?: number): () => number {
    if (seed === undefined || !Number.isFinite(seed)) {
        return Math.random;
    }
    let state = Math.trunc(seed) >>> 0;
    return () => {
        state = (state + 0x6d2b79f5) >>> 0;
        let t = Math.imul(state ^ (state >>> 15), 1 | state);
        t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
        return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
}

function normalizeAaList(list?: readonly string[]): string[] {
    if (!list || list.length === 0) return [];
    const seen = new Set<string>();
    const result: string[] = [];
    for (const raw of list) {
        const aa = String(raw || '').trim().toUpperCase();
        if (aa.length === 1 && STANDARD_AMINO_ACIDS.includes(aa) && !seen.has(aa)) {
            seen.add(aa);
            result.push(aa);
        }
    }
    return result;
}

function parseAuthorToken(token: string, expectedChainId?: string): { resNum: number; iCode?: string } | null {
    const trimmed = token.trim();
    if (!trimmed) return null;

    const colonIdx = trimmed.indexOf(':');
    if (colonIdx !== -1) {
        const prefix = trimmed.slice(0, colonIdx).trim();
        const rest = trimmed.slice(colonIdx + 1).trim();
        if (expectedChainId && prefix && prefix !== expectedChainId) return null;
        const m = rest.match(/^(-?\d+)([A-Za-z]?)$/);
        if (!m) return null;
        return { resNum: Number.parseInt(m[1], 10), iCode: m[2] || undefined };
    }

    const direct = trimmed.match(/^(-?\d+)([A-Za-z]?)$/);
    if (direct) {
        return { resNum: Number.parseInt(direct[1], 10), iCode: direct[2] || undefined };
    }

    if (expectedChainId && trimmed.startsWith(expectedChainId)) {
        const rest = trimmed.slice(expectedChainId.length);
        const prefixed = rest.match(/^(-?\d+)([A-Za-z]?)$/);
        if (prefixed) {
            return { resNum: Number.parseInt(prefixed[1], 10), iCode: prefixed[2] || undefined };
        }
    }

    return null;
}

function compareAuthorOrder(
    a: { resNum: number; iCode?: string },
    b: { resNum: number; iCode?: string },
): number {
    if (a.resNum !== b.resNum) return a.resNum - b.resNum;
    const left = a.iCode || '';
    const right = b.iCode || '';
    if (left === right) return 0;
    return left < right ? -1 : 1;
}

/**
 * Map an author residue specification (e.g. 42, -2, '100A', 'H:100A', 'A42')
 * to its 1-based sequence index within a parsed Chain.
 */
export function mapAuthorSpecToSeqIndex(spec: string | number, chain: Chain): number | null {
    if (typeof spec === 'number') {
        if (!Number.isInteger(spec)) return null;
        const residue = findResidueByAuthorNumber(chain, spec);
        if (!residue) return null;
        return residue.seqIndex ?? (chain.residues.indexOf(residue) + 1);
    }

    const parsed = parseAuthorToken(spec, chain.id);
    if (!parsed) return null;
    const residue = findResidueByAuthorNumber(chain, parsed.resNum, parsed.iCode);
    if (!residue) return null;
    return residue.seqIndex ?? (chain.residues.indexOf(residue) + 1);
}

function splitRangeEndpoints(part: string): [string, string | null] | null {
    const trimmed = part.trim();
    if (!trimmed) return null;

    // Match single token or range separated by '-', '..', or 'to' while preserving negative numbers.
    const match = trimmed.match(
        /^((?:[^:\s]+:)?(?:[A-Za-z]+)?-?\d+[A-Za-z]?)(?:\s*(?:-|\.\.|to)\s*((?:[^:\s]+:)?(?:[A-Za-z]+)?-?\d+[A-Za-z]?))?$/i,
    );
    if (!match) return null;
    return [match[1], match[2] ?? null];
}

// Parse region string "23-42, 67-72" -> deduplicated, normalized Region objects (optionally via Chain author numbering)
export function parseRegions(input: string, chain?: Chain): MutationRegion[] {
    if (!input.trim()) return [];

    const intervals: Array<{ start: number; end: number }> = [];
    const parts = input.split(/[,;\n]+/);

    for (const rawPart of parts) {
        const endpoints = splitRangeEndpoints(rawPart);
        if (!endpoints) continue;
        const [startRaw, endRaw] = endpoints;

        if (chain) {
            if (endRaw === null) {
                const idx = mapAuthorSpecToSeqIndex(startRaw, chain);
                if (idx !== null) {
                    intervals.push({ start: idx, end: idx });
                }
                continue;
            }

            const startIdx = mapAuthorSpecToSeqIndex(startRaw, chain);
            const endIdx = mapAuthorSpecToSeqIndex(endRaw, chain);
            if (startIdx !== null && endIdx !== null) {
                intervals.push({
                    start: Math.min(startIdx, endIdx),
                    end: Math.max(startIdx, endIdx),
                });
                continue;
            }

            // Gap-aware fallback when an endpoint falls in unresolved structure density
            const parsedStart = parseAuthorToken(startRaw, chain.id);
            const parsedEnd = parseAuthorToken(endRaw, chain.id);
            if (!parsedStart || !parsedEnd) continue;
            const [lo, hi] = compareAuthorOrder(parsedStart, parsedEnd) <= 0
                ? [parsedStart, parsedEnd]
                : [parsedEnd, parsedStart];
            let minSeq = Number.POSITIVE_INFINITY;
            let maxSeq = Number.NEGATIVE_INFINITY;
            chain.residues.forEach((residue, idx) => {
                const orderLo = compareAuthorOrder(residue, lo);
                const orderHi = compareAuthorOrder(residue, hi);
                if (orderLo >= 0 && orderHi <= 0) {
                    const seqIdx = residue.seqIndex ?? (idx + 1);
                    if (seqIdx < minSeq) minSeq = seqIdx;
                    if (seqIdx > maxSeq) maxSeq = seqIdx;
                }
            });
            if (Number.isFinite(minSeq) && Number.isFinite(maxSeq)) {
                intervals.push({ start: minSeq, end: maxSeq });
            }
            continue;
        }

        const startMatch = startRaw.match(/^(-?\d+)$/);
        if (!startMatch) continue;
        const startNum = Number.parseInt(startMatch[1], 10);
        let endNum = startNum;
        if (endRaw !== null) {
            const endMatch = endRaw.match(/^(-?\d+)$/);
            if (!endMatch) continue;
            endNum = Number.parseInt(endMatch[1], 10);
        }
        const lo = Math.min(startNum, endNum);
        const hi = Math.max(startNum, endNum);
        if (hi < 1) continue;
        intervals.push({ start: Math.max(1, lo), end: hi });
    }

    if (intervals.length === 0) return [];

    intervals.sort((a, b) => (a.start !== b.start ? a.start - b.start : a.end - b.end));

    const merged: Array<{ start: number; end: number }> = [];
    for (const interval of intervals) {
        const last = merged[merged.length - 1];
        if (last && interval.start <= last.end) {
            last.end = Math.max(last.end, interval.end);
        } else {
            merged.push({ start: interval.start, end: interval.end });
        }
    }

    return merged.map((interval, idx) => ({
        id: `region-${idx}`,
        start: interval.start,
        end: interval.end,
        enabled: true,
    }));
}

export function parsePositionList(input: string, chain?: Chain): number[] {
    const regions = parseRegions(input, chain);
    if (regions.length === 0) return [];
    const positions = new Set<number>();
    for (const region of regions) {
        for (let i = region.start; i <= region.end; i += 1) {
            positions.add(i);
        }
    }
    return Array.from(positions).sort((a, b) => a - b);
}

export function normalizeAminoAcids(input: string): string[] {
    if (!input.trim()) return [];
    const chars = input.toUpperCase().replace(/[^A-Z]/g, '').split('');
    const unique = Array.from(new Set(chars));
    return unique.filter((aa) => STANDARD_AMINO_ACIDS.includes(aa));
}

export function formatMutationLabel(mutation: Mutation): string {
    if (mutation.type === 'insertion') {
        const inserted = mutation.to || '';
        const suffix = inserted.length > 0 ? inserted : '';
        return `ins${mutation.position}${suffix}`;
    }
    if (mutation.type === 'deletion') {
        const len = mutation.from?.length ?? 0;
        if (len > 1) {
            return `del${mutation.position}-${mutation.position + len - 1}`;
        }
        return `del${mutation.position}${mutation.from || ''}`;
    }
    return `${mutation.from}${mutation.position}${mutation.to}`;
}

function collectUniqueTargetPositions(
    baseSequence: string,
    regions: MutationRegion[] | number[],
    excludedPositions: Set<number>,
    excludeFromResidues: Set<string>,
): number[] {
    const seqLen = baseSequence.length;
    const unique = new Set<number>();

    if (regions.length === 0) return [];

    if (typeof regions[0] === 'number') {
        for (const rawPos of regions as number[]) {
            const pos = Math.trunc(rawPos);
            if (Number.isInteger(pos) && pos >= 1 && pos <= seqLen && !excludedPositions.has(pos)) {
                unique.add(pos);
            }
        }
    } else {
        for (const region of regions as MutationRegion[]) {
            if (!region.enabled) continue;
            const lo = Math.min(region.start, region.end);
            const hi = Math.max(region.start, region.end);
            for (let i = lo; i <= hi; i += 1) {
                if (i >= 1 && i <= seqLen && !excludedPositions.has(i)) {
                    unique.add(i);
                }
            }
        }
    }

    return Array.from(unique)
        .filter((pos) => !excludeFromResidues.has(baseSequence[pos - 1].toUpperCase()))
        .sort((a, b) => a - b);
}

function sampleUniquePositions(positions: number[], count: number, rng: () => number): number[] {
    const k = Math.min(Math.max(0, count), positions.length);
    if (k === 0) return [];
    const copy = positions.slice();
    for (let i = 0; i < k; i += 1) {
        const swapIdx = i + Math.floor(rng() * (copy.length - i));
        const tmp = copy[i];
        copy[i] = copy[swapIdx];
        copy[swapIdx] = tmp;
    }
    return copy.slice(0, k);
}

// Generate random mutant library based on regions and strategy
export function generateLibrary(
    baseSequence: string,
    regions: MutationRegion[],
    strategy: SubstitutionStrategy,
    numVariants: number,
    mutationsPerVariant: [number, number],
    options: MutationLibraryOptions = {},
): VariantSequence[] {
    if (!baseSequence || numVariants <= 0) return [];

    const rng = createRng(options.seed);
    const variants: VariantSequence[] = [];
    const activeRegions = regions.filter((r) => r.enabled);
    const allowedAAs = normalizeAaList(options.allowedAAs);
    const blockedAAs = normalizeAaList(options.blockedAAs);
    const customAA = normalizeAaList(options.customAA);
    const excludedPositions = new Set(options.excludedPositions ?? []);
    const excludeFromResidues = new Set((options.excludeFromResidues ?? []).map((aa) => aa.toUpperCase()));
    const mutationCountMode = options.mutationCountMode ?? 'range';
    const mutationCountSet = (options.mutationCountSet ?? []).filter((v) => Number.isFinite(v) && v > 0);
    const allowInsertions = options.allowInsertions ?? false;
    const allowDeletions = options.allowDeletions ?? false;
    const indelSizes = (options.indelSizes && options.indelSizes.length > 0)
        ? options.indelSizes.filter((s) => Number.isInteger(s) && s > 0)
        : [];
    const indelProbability = Math.max(0, Math.min(1, options.indelProbability ?? 0));
    const namePrefix = options.namePrefix ?? 'var';

    const rawPositions = collectUniqueTargetPositions(
        baseSequence,
        activeRegions,
        excludedPositions,
        excludeFromResidues,
    );
    if (rawPositions.length === 0) return [];

    const getPoolForPosition = (originalAA: string): string[] => {
        let pool: readonly string[] = STANDARD_AMINO_ACIDS;
        if (strategy === 'custom') {
            pool = customAA.length > 0 ? customAA : STANDARD_AMINO_ACIDS;
        } else if (strategy === 'conservative') {
            const group = CONSERVATIVE_GROUPS.find((g) => g.includes(originalAA));
            pool = group || STANDARD_AMINO_ACIDS;
        } else if (strategy === 'nonconservative') {
            const group = CONSERVATIVE_GROUPS.find((g) => g.includes(originalAA));
            pool = STANDARD_AMINO_ACIDS.filter((aa) => !group?.includes(aa));
        }

        let filtered = Array.from(pool);
        if (allowedAAs.length > 0) {
            filtered = filtered.filter((aa) => allowedAAs.includes(aa));
        }
        if (blockedAAs.length > 0) {
            filtered = filtered.filter((aa) => !blockedAAs.includes(aa));
        }
        return filtered;
    };

    const getInsertionPool = (): string[] => {
        let pool = STANDARD_AMINO_ACIDS.slice();
        if (allowedAAs.length > 0) {
            pool = pool.filter((aa) => allowedAAs.includes(aa));
        }
        if (blockedAAs.length > 0) {
            pool = pool.filter((aa) => !blockedAAs.includes(aa));
        }
        return pool.length > 0 ? pool : STANDARD_AMINO_ACIDS;
    };

    const positionPools = new Map<number, string[]>();
    const validPositions = rawPositions.filter((pos) => {
        const originalAA = baseSequence[pos - 1].toUpperCase();
        const pool = getPoolForPosition(originalAA).filter((aa) => aa !== originalAA);
        if (pool.length === 0) return false;
        positionPools.set(pos, pool);
        return true;
    });

    if (validPositions.length === 0) return [];

    const regionRanges = activeRegions.map((r) => ({
        start: Math.min(r.start, r.end),
        end: Math.max(r.start, r.end),
    }));
    const allowDeletionAt = (pos: number, size: number) =>
        regionRanges.some((r) => pos >= r.start && (pos + size - 1) <= r.end);
    const allowInsertionAt = (pos: number) =>
        regionRanges.some((r) => pos >= r.start && pos <= r.end);

    const minMuts = Math.max(0, Math.min(mutationsPerVariant[0], mutationsPerVariant[1]));
    const maxMuts = Math.max(minMuts, Math.max(mutationsPerVariant[0], mutationsPerVariant[1]));

    const pickMutationCount = (): number => {
        if (mutationCountMode === 'exact' && Number.isFinite(options.mutationCount) && (options.mutationCount as number) > 0) {
            return Math.trunc(options.mutationCount as number);
        }
        if (mutationCountMode === 'set' && mutationCountSet.length > 0) {
            return Math.trunc(mutationCountSet[Math.floor(rng() * mutationCountSet.length)]);
        }
        return Math.floor(rng() * (maxMuts - minMuts + 1)) + minMuts;
    };

    const seenSequences = new Set<string>([baseSequence]);
    const maxTotalAttempts = options.maxRetries !== undefined
        ? Math.max(numVariants, options.maxRetries)
        : Math.max(numVariants * 20, 500);
    const maxConsecutiveMisses = options.maxRetries !== undefined
        ? Math.max(1, options.maxRetries)
        : Math.min(Math.max(numVariants * 10, 200), 1000);

    let totalAttempts = 0;
    let consecutiveMisses = 0;

    while (
        variants.length < numVariants &&
        totalAttempts < maxTotalAttempts &&
        consecutiveMisses < maxConsecutiveMisses
    ) {
        totalAttempts += 1;
        const numMutations = pickMutationCount();
        const variantSeq = baseSequence.split('');
        const currentMutations: Mutation[] = [];

        let indel: { type: 'insertion' | 'deletion'; position: number; size: number } | null = null;
        if ((allowInsertions || allowDeletions) && indelSizes.length > 0 && indelProbability > 0 && rng() < indelProbability) {
            const indelTypes: Array<'insertion' | 'deletion'> = [];
            if (allowInsertions) indelTypes.push('insertion');
            if (allowDeletions) indelTypes.push('deletion');
            const indelType = indelTypes[Math.floor(rng() * indelTypes.length)];
            const indelSize = indelSizes[Math.floor(rng() * indelSizes.length)];

            if (indelType === 'insertion') {
                const insertionCandidates = validPositions.filter((pos) => allowInsertionAt(pos));
                if (insertionCandidates.length > 0) {
                    const pos = insertionCandidates[Math.floor(rng() * insertionCandidates.length)];
                    const pool = getInsertionPool();
                    const inserted: string[] = [];
                    for (let j = 0; j < indelSize; j += 1) {
                        inserted.push(pool[Math.floor(rng() * pool.length)]);
                    }
                    variantSeq.splice(pos, 0, ...inserted);
                    currentMutations.push({
                        position: pos,
                        from: '',
                        to: inserted.join(''),
                        type: 'insertion',
                    });
                    indel = { type: 'insertion', position: pos, size: indelSize };
                }
            } else {
                const deletionCandidates = validPositions.filter((pos) => allowDeletionAt(pos, indelSize) && pos + indelSize - 1 <= baseSequence.length);
                if (deletionCandidates.length > 0) {
                    const pos = deletionCandidates[Math.floor(rng() * deletionCandidates.length)];
                    const deleted = variantSeq.slice(pos - 1, pos - 1 + indelSize).join('');
                    variantSeq.splice(pos - 1, indelSize);
                    currentMutations.push({
                        position: pos,
                        from: deleted,
                        to: '',
                        type: 'deletion',
                    });
                    indel = { type: 'deletion', position: pos, size: indelSize };
                }
            }
        }

        const isDeletedPosition = (pos: number) => {
            if (!indel || indel.type !== 'deletion') return false;
            return pos >= indel.position && pos <= (indel.position + indel.size - 1);
        };

        const mapPosition = (pos: number) => {
            if (!indel) return pos;
            if (indel.type === 'insertion' && pos > indel.position) return pos + indel.size;
            if (indel.type === 'deletion' && pos > (indel.position + indel.size - 1)) return pos - indel.size;
            return pos;
        };

        const substitutionPositions = validPositions.filter((pos) => !isDeletedPosition(pos));
        const selectedPositions = sampleUniquePositions(substitutionPositions, numMutations, rng);

        for (const pos of selectedPositions) {
            const originalAA = baseSequence[pos - 1].toUpperCase();
            const pool = positionPools.get(pos) ?? getPoolForPosition(originalAA).filter((aa) => aa !== originalAA);
            if (pool.length === 0) continue;
            const targetAA = pool[Math.floor(rng() * pool.length)];
            const mappedPos = mapPosition(pos);
            if (mappedPos > 0 && mappedPos <= variantSeq.length) {
                variantSeq[mappedPos - 1] = targetAA;
                currentMutations.push({
                    position: pos,
                    from: originalAA,
                    to: targetAA,
                    type: 'substitution',
                });
            }
        }

        currentMutations.sort((a, b) => a.position - b.position);
        const sequence = variantSeq.join('');

        if (currentMutations.length === 0 || seenSequences.has(sequence)) {
            consecutiveMisses += 1;
            continue;
        }

        seenSequences.add(sequence);
        consecutiveMisses = 0;
        const label = currentMutations.map(formatMutationLabel).join('_');
        variants.push({
            name: namePrefix ? `${namePrefix}_${variants.length + 1}_${label}` : `${variants.length + 1}_${label}`,
            sequence,
            mutations: currentMutations,
        });
    }

    return variants;
}

export const generateRandomLibrary = generateLibrary;

/**
 * Generate an exhaustive Site-Saturation Mutagenesis (SSM) single-mutant library
 * across every unique valid position in the selected regions or position list.
 */
export function generateSsmLibrary(
    baseSequence: string,
    regions: MutationRegion[] | number[],
    options: SsmLibraryOptions = {},
): VariantSequence[] {
    if (!baseSequence) return [];

    const excludedPositions = new Set(options.excludedPositions ?? []);
    const excludeFromResidues = new Set((options.excludeFromResidues ?? []).map((aa) => aa.toUpperCase()));
    const positions = collectUniqueTargetPositions(
        baseSequence,
        regions,
        excludedPositions,
        excludeFromResidues,
    );
    if (positions.length === 0) return [];

    const customAA = normalizeAaList(options.customAA);
    const allowedAAs = normalizeAaList(options.allowedAAs);
    const blockedAAs = normalizeAaList(options.blockedAAs);
    let alphabet = customAA.length > 0 ? customAA : STANDARD_AMINO_ACIDS.slice();
    if (allowedAAs.length > 0) {
        alphabet = alphabet.filter((aa) => allowedAAs.includes(aa));
    }
    if (blockedAAs.length > 0) {
        alphabet = alphabet.filter((aa) => !blockedAAs.includes(aa));
    }
    if (alphabet.length === 0) return [];

    const includeWildType = options.includeWildType ?? false;
    const namePrefix = options.namePrefix !== undefined ? options.namePrefix : 'ssm';
    const variants: VariantSequence[] = [];

    for (const pos of positions) {
        const originalAA = baseSequence[pos - 1].toUpperCase();
        for (const targetAA of alphabet) {
            if (targetAA === originalAA && !includeWildType) continue;
            const mutation: Mutation = {
                position: pos,
                from: originalAA,
                to: targetAA,
                type: 'substitution',
            };
            const sequence = `${baseSequence.slice(0, pos - 1)}${targetAA}${baseSequence.slice(pos)}`;
            const label = formatMutationLabel(mutation);
            variants.push({
                name: namePrefix ? `${namePrefix}_${label}` : label,
                sequence,
                mutations: [mutation],
            });
        }
    }

    return variants;
}

/**
 * Generate an Alanine Scanning single-mutant library (mutating each non-Ala target residue to Ala,
 * or optionally mutating native Ala to `alanineFallback`).
 */
export function generateAlanineScanLibrary(
    baseSequence: string,
    regions?: MutationRegion[] | number[],
    options: AlanineScanOptions = {},
): VariantSequence[] {
    if (!baseSequence) return [];

    const targetRegions: MutationRegion[] | number[] = regions === undefined
        ? [{ id: 'full', start: 1, end: baseSequence.length, enabled: true }]
        : regions;

    const excludedPositions = new Set(options.excludedPositions ?? []);
    const excludeFromResidues = new Set((options.excludeFromResidues ?? []).map((aa) => aa.toUpperCase()));
    const positions = collectUniqueTargetPositions(
        baseSequence,
        targetRegions,
        excludedPositions,
        excludeFromResidues,
    );
    if (positions.length === 0) return [];

    const targetAA = (options.targetAA ?? 'A').trim().toUpperCase();
    if (!STANDARD_AMINO_ACIDS.includes(targetAA)) return [];
    const fallbackRaw = options.alanineFallback?.trim().toUpperCase();
    const fallbackAA = fallbackRaw && STANDARD_AMINO_ACIDS.includes(fallbackRaw) ? fallbackRaw : undefined;
    const namePrefix = options.namePrefix !== undefined ? options.namePrefix : 'ala';

    const variants: VariantSequence[] = [];
    for (const pos of positions) {
        const originalAA = baseSequence[pos - 1].toUpperCase();
        const toAA = originalAA === targetAA ? fallbackAA : targetAA;
        if (!toAA || toAA === originalAA) continue;
        const mutation: Mutation = {
            position: pos,
            from: originalAA,
            to: toAA,
            type: 'substitution',
        };
        const sequence = `${baseSequence.slice(0, pos - 1)}${toAA}${baseSequence.slice(pos)}`;
        const label = formatMutationLabel(mutation);
        variants.push({
            name: namePrefix ? `${namePrefix}_${label}` : label,
            sequence,
            mutations: [mutation],
        });
    }

    return variants;
}

function parseSingleMutationToken(
    rawToken: string,
    baseSequence?: string,
    chain?: Chain,
): { mutation: Mutation | null; error?: string } {
    const token = rawToken.trim();
    if (!token) return { mutation: null };

    // Deletion: del42, del42A, del42-45, H:del100A, H:del100-101
    const delMatch = token.match(/^(?:([^:\s]+):)?del(-?\d+[A-Za-z]?)(?:(?:-)(-?\d+[A-Za-z]?))?$/i);
    if (delMatch) {
        const chainPrefix = delMatch[1];
        const startToken = delMatch[2];
        const endToken = delMatch[3];
        if (chain && chainPrefix && chainPrefix !== chain.id) {
            return { mutation: null, error: `Chain prefix '${chainPrefix}' does not match chain '${chain.id}' in '${token}'.` };
        }

        let startPos: number | null = null;
        let endPos: number | null = null;
        let explicitFrom = '';

        if (chain) {
            startPos = mapAuthorSpecToSeqIndex(startToken, chain);
            if (startPos === null && !endToken) {
                // Handle del42A where trailing letter is the deleted WT AA rather than an insertion code
                const splitAa = startToken.match(/^(-?\d+)([A-Za-z])$/);
                if (splitAa) {
                    startPos = mapAuthorSpecToSeqIndex(splitAa[1], chain);
                    explicitFrom = splitAa[2].toUpperCase();
                }
            }
            if (endToken) {
                endPos = mapAuthorSpecToSeqIndex(endToken, chain);
            } else {
                endPos = startPos;
            }
        } else {
            const startParts = startToken.match(/^(\d+)([A-Za-z]?)$/);
            if (!startParts) {
                return { mutation: null, error: `Invalid deletion specification '${token}'.` };
            }
            startPos = Number.parseInt(startParts[1], 10);
            if (startParts[2] && !endToken) {
                explicitFrom = startParts[2].toUpperCase();
            }
            if (endToken) {
                const endParts = endToken.match(/^(\d+)$/);
                if (!endParts) {
                    return { mutation: null, error: `Invalid deletion end in '${token}'.` };
                }
                endPos = Number.parseInt(endParts[1], 10);
            } else {
                endPos = startPos;
            }
        }

        if (startPos === null || endPos === null || startPos < 1 || endPos < 1) {
            return { mutation: null, error: `Deletion position not found in '${token}'.` };
        }
        const lo = Math.min(startPos, endPos);
        const hi = Math.max(startPos, endPos);
        if (baseSequence && hi > baseSequence.length) {
            return { mutation: null, error: `Deletion '${token}' exceeds sequence length (${baseSequence.length}).` };
        }
        const fromSeq = baseSequence ? baseSequence.slice(lo - 1, hi).toUpperCase() : (explicitFrom || 'X'.repeat(hi - lo + 1));
        if (explicitFrom && baseSequence && fromSeq !== explicitFrom) {
            return { mutation: null, error: `Wild-type mismatch in '${token}': expected ${fromSeq}, got ${explicitFrom}.` };
        }
        return {
            mutation: {
                position: lo,
                from: fromSeq,
                to: '',
                type: 'deletion',
            },
        };
    }

    // Insertion: ins42GGG or H:ins100:GGG
    const insMatch = token.match(/^(?:([^:\s]+):)?ins(-?\d+[A-Za-z]?)(:)?([A-Za-z]+)$/i);
    if (insMatch) {
        const chainPrefix = insMatch[1];
        if (chain && chainPrefix && chainPrefix !== chain.id) {
            return { mutation: null, error: `Chain prefix '${chainPrefix}' does not match chain '${chain.id}' in '${token}'.` };
        }
        let pos: number | null = null;
        let inserted = '';
        if (insMatch[3] === ':') {
            pos = chain ? mapAuthorSpecToSeqIndex(insMatch[2], chain) : (/^\d+$/.test(insMatch[2]) ? Number.parseInt(insMatch[2], 10) : null);
            inserted = insMatch[4].toUpperCase();
        } else {
            const rawPosAndIns = `${insMatch[2]}${insMatch[4]}`;
            if (chain) {
                const mWithICode = rawPosAndIns.match(/^(-?\d+[A-Za-z])([A-Za-z]+)$/);
                if (mWithICode && mapAuthorSpecToSeqIndex(mWithICode[1], chain) !== null) {
                    pos = mapAuthorSpecToSeqIndex(mWithICode[1], chain);
                    inserted = mWithICode[2].toUpperCase();
                } else {
                    const mNum = rawPosAndIns.match(/^(-?\d+)([A-Za-z]+)$/);
                    if (mNum) {
                        pos = mapAuthorSpecToSeqIndex(mNum[1], chain);
                        inserted = mNum[2].toUpperCase();
                    }
                }
            } else {
                const mNum = rawPosAndIns.match(/^(\d+)([A-Za-z]+)$/);
                if (mNum) {
                    pos = Number.parseInt(mNum[1], 10);
                    inserted = mNum[2].toUpperCase();
                }
            }
        }

        if (pos === null || pos < 0) {
            return { mutation: null, error: `Insertion position not found in '${token}'.` };
        }
        if (baseSequence && pos > baseSequence.length) {
            return { mutation: null, error: `Insertion '${token}' exceeds sequence length (${baseSequence.length}).` };
        }
        if (!inserted || !inserted.split('').every((aa) => STANDARD_AMINO_ACIDS.includes(aa))) {
            return { mutation: null, error: `Invalid inserted amino acid sequence in '${token}'.` };
        }
        return {
            mutation: {
                position: pos,
                from: '',
                to: inserted,
                type: 'insertion',
            },
        };
    }

    // Substitution: A42G, M-2V, G100AA (with chain), H:G100AA
    const subMatch = token.match(/^(?:([^:\s]+):)?([A-Za-z])(-?\d+[A-Za-z]?)([A-Za-z])$/);
    if (!subMatch) {
        return { mutation: null, error: `Unrecognized mutation syntax '${token}'. Expected e.g. A42G, del42, or ins42G.` };
    }

    const chainPrefix = subMatch[1];
    const fromAA = subMatch[2].toUpperCase();
    const posSpec = subMatch[3];
    const toAA = subMatch[4].toUpperCase();

    if (chain && chainPrefix && chainPrefix !== chain.id) {
        return { mutation: null, error: `Chain prefix '${chainPrefix}' does not match chain '${chain.id}' in '${token}'.` };
    }
    if (!STANDARD_AMINO_ACIDS.includes(fromAA) || !STANDARD_AMINO_ACIDS.includes(toAA)) {
        return { mutation: null, error: `Invalid amino acid in '${token}'.` };
    }
    if (fromAA === toAA) {
        return { mutation: null, error: `No-op mutation '${token}' (wild-type and target amino acids are identical).` };
    }

    let position: number | null = null;
    if (chain) {
        position = mapAuthorSpecToSeqIndex(posSpec, chain);
        if (position === null) {
            return { mutation: null, error: `Author residue '${posSpec}' not found in chain '${chain.id}' for '${token}'.` };
        }
    } else {
        if (!/^\d+$/.test(posSpec)) {
            return { mutation: null, error: `Author numbering '${posSpec}' requires a structure chain in '${token}'.` };
        }
        position = Number.parseInt(posSpec, 10);
    }

    if (position < 1) {
        return { mutation: null, error: `Position must be >= 1 in '${token}'.` };
    }
    if (baseSequence) {
        if (position > baseSequence.length) {
            return { mutation: null, error: `Position ${position} in '${token}' exceeds sequence length (${baseSequence.length}).` };
        }
        const actualAA = baseSequence[position - 1].toUpperCase();
        if (actualAA !== fromAA) {
            return { mutation: null, error: `Wild-type mismatch at position ${position} in '${token}': expected ${actualAA}, got ${fromAA}.` };
        }
    }

    return {
        mutation: {
            position,
            from: fromAA,
            to: toAA,
            type: 'substitution',
        },
    };
}

/**
 * Parse a single mutation specification token (e.g. 'A42G', 'del42-44', 'ins42GG') into a Mutation or null.
 */
export function parseMutationSpec(
    spec: string,
    baseSequence?: string,
    chain?: Chain,
): Mutation | null {
    return parseSingleMutationToken(spec, baseSequence, chain).mutation;
}

/**
 * Parse a multi-mutation string (comma/space/plus/slash/semicolon separated) into validated Mutation objects and errors.
 */
export function parseMutationString(
    input: string,
    baseSequence?: string,
    chain?: Chain,
): ParsedMutationResult {
    if (!input.trim()) {
        return { mutations: [], errors: [] };
    }

    const tokens = input
        .split(/[,;+\/\s]+/)
        .map((t) => t.trim())
        .filter(Boolean);

    const mutations: Mutation[] = [];
    const errors: string[] = [];
    const seenSubPositions = new Set<number>();

    for (const token of tokens) {
        const parsed = parseSingleMutationToken(token, baseSequence, chain);
        if (parsed.error) {
            errors.push(parsed.error);
            continue;
        }
        if (!parsed.mutation) continue;
        const mut = parsed.mutation;
        if ((mut.type ?? 'substitution') === 'substitution') {
            if (seenSubPositions.has(mut.position)) {
                errors.push(`Duplicate substitution at position ${mut.position} in '${token}'.`);
                continue;
            }
            seenSubPositions.add(mut.position);
        }
        mutations.push(mut);
    }

    mutations.sort((a, b) => a.position - b.position);
    return { mutations, errors };
}

/**
 * Apply a set of manual mutations (substitutions, insertions, and/or deletions) to a base sequence
 * without coordinate drift across edits.
 */
export function applyManualMutations(
    baseSequence: string,
    mutations: Mutation[],
    name?: string,
): VariantSequence {
    const sorted = mutations.slice().sort((a, b) => a.position - b.position);
    const chars = baseSequence.split('');
    const insertAfter = new Map<number, string>();

    for (const m of sorted) {
        const type = m.type ?? 'substitution';
        if (type === 'substitution') {
            if (m.position >= 1 && m.position <= chars.length) {
                chars[m.position - 1] = m.to;
            }
        } else if (type === 'deletion') {
            const delLen = Math.max(1, m.from?.length ?? 1);
            for (let i = 0; i < delLen; i += 1) {
                const idx = m.position - 1 + i;
                if (idx >= 0 && idx < chars.length) {
                    chars[idx] = '';
                }
            }
        } else if (type === 'insertion') {
            const pos = Math.max(0, Math.min(chars.length, m.position));
            insertAfter.set(pos, `${insertAfter.get(pos) ?? ''}${m.to || ''}`);
        }
    }

    let sequence = insertAfter.get(0) ?? '';
    for (let i = 0; i < chars.length; i += 1) {
        sequence += chars[i];
        const ins = insertAfter.get(i + 1);
        if (ins) sequence += ins;
    }

    const label = sorted.map(formatMutationLabel).join('_');
    return {
        name: name ?? (label ? `manual_${label}` : 'wild_type'),
        sequence,
        mutations: sorted,
    };
}

function escapeCsvField(value: string): string {
    if (/[",\r\n]/.test(value)) {
        return `"${value.replace(/"/g, '""')}"`;
    }
    return value;
}

/**
 * Export variants to RFC 4180 CSV text.
 */
export function variantsToCsv(variants: VariantSequence[]): string {
    const header = 'name,mutations,mutation_count,sequence';
    const rows = variants.map((variant) => {
        const mutationList = variant.mutations.map(formatMutationLabel).join(';');
        return [
            escapeCsvField(variant.name),
            escapeCsvField(mutationList),
            String(variant.mutations.length),
            escapeCsvField(variant.sequence),
        ].join(',');
    });
    return [header, ...rows].join('\n');
}
