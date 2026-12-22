import { IUPAC_GC_WEIGHTS } from './nucleotides';

export type SequenceDiagnosticMetric =
    | 'gc'
    | 'restriction_density'
    | 'ambiguity_density'
    | 'homopolymer_burden';

export type SequenceSmoothingMethod =
    | 'none'
    | 'moving_average'
    | 'gaussian'
    | 'median'
    | 'savitzky_golay';

export interface SequenceSmoothingOption {
    id: SequenceSmoothingMethod;
    label: string;
    shortLabel: string;
    minSpan: number;
    description: string;
}

export const SEQUENCE_SMOOTHING_OPTIONS: readonly SequenceSmoothingOption[] = [
    {
        id: 'none',
        label: 'None (raw)',
        shortLabel: 'Raw',
        minSpan: 1,
        description: 'Measured window values with no smoothing.',
    },
    {
        id: 'moving_average',
        label: 'Moving average',
        shortLabel: 'Moving avg',
        minSpan: 3,
        description: 'Centered equal-weight mean across adjacent windows.',
    },
    {
        id: 'gaussian',
        label: 'Gaussian',
        shortLabel: 'Gaussian',
        minSpan: 3,
        description: 'Centered Gaussian-weighted average emphasizing nearby windows.',
    },
    {
        id: 'median',
        label: 'Median',
        shortLabel: 'Median',
        minSpan: 3,
        description: 'Rolling median filter; removes isolated spikes while keeping sharp transitions.',
    },
    {
        id: 'savitzky_golay',
        label: 'Savitzky-Golay',
        shortLabel: 'Savitzky-Golay',
        minSpan: 5,
        description: 'Local quadratic polynomial fit; smooths noise while preserving peak height.',
    },
];

export const MAX_SEQUENCE_TRACK_WINDOWS = 2400;

export function shouldComputeRestrictionPositions(metricId: SequenceDiagnosticMetric): boolean {
    return metricId === 'restriction_density';
}

export function countPositionsInRange(positions: number[], start: number, end: number, includeEnd = false): number {
    const bound = (value: number, inclusive: boolean) => {
        let low = 0;
        let high = positions.length;
        while (low < high) {
            const mid = low + Math.floor((high - low) / 2);
            if (positions[mid] < value || (inclusive && positions[mid] === value)) low = mid + 1;
            else high = mid;
        }
        return low;
    };
    return Math.max(0, bound(end, includeEnd) - bound(start, false));
}

export function normalizeSmoothingSpan(method: SequenceSmoothingMethod, rawSpan: number): number {
    if (method === 'none') return 1;
    const minSpan = method === 'savitzky_golay' ? 5 : 3;
    const finite = Number.isFinite(rawSpan) ? Math.round(rawSpan) : minSpan;
    const clamped = Math.min(51, Math.max(minSpan, finite));
    return clamped % 2 === 0 ? Math.min(51, clamped + 1) : clamped;
}

export interface ResolvedWindowStep {
    windowSize: number;
    requestedStepSize: number;
    effectiveStepSize: number;
    stepClamped: boolean;
}

export function resolveWindowAndStep(params: {
    sequenceLength: number;
    spanLength: number;
    defaultWindowSize: number;
    defaultStepSize?: number;
    customWindowSize: number | null;
    customStepSize: number | null;
    maxWindows?: number;
}): ResolvedWindowStep {
    const {
        sequenceLength,
        spanLength,
        defaultWindowSize,
        defaultStepSize,
        customWindowSize,
        customStepSize,
        maxWindows = MAX_SEQUENCE_TRACK_WINDOWS,
    } = params;
    const boundedSpan = Math.max(1, Math.min(Math.max(1, sequenceLength), Math.max(1, spanLength)));
    const rawWindow = customWindowSize ?? defaultWindowSize;
    const windowSize = Math.max(1, Math.min(boundedSpan, Math.round(Number.isFinite(rawWindow) ? rawWindow : 60)));

    let requestedStepSize: number;
    if (customStepSize !== null && Number.isFinite(customStepSize)) {
        requestedStepSize = Math.max(1, Math.min(boundedSpan, Math.round(customStepSize)));
    } else if (customWindowSize === null && defaultStepSize !== undefined && Number.isFinite(defaultStepSize)) {
        requestedStepSize = Math.max(1, Math.round(defaultStepSize));
    } else if (customWindowSize === null) {
        requestedStepSize = windowSize >= 36 ? Math.max(12, Math.floor(windowSize / 3)) : Math.max(1, Math.floor(windowSize / 3));
    } else {
        requestedStepSize = Math.max(1, Math.min(windowSize, Math.floor(windowSize / 3)));
    }

    const travel = Math.max(0, boundedSpan - windowSize);
    const minSafeStep = travel > 0 ? Math.ceil(travel / Math.max(1, maxWindows - 1)) : 1;
    const effectiveStepSize = Math.max(requestedStepSize, minSafeStep);
    return {
        windowSize,
        requestedStepSize,
        effectiveStepSize,
        stepClamped: effectiveStepSize > requestedStepSize,
    };
}

export function buildWindowsForRanges(
    ranges: ReadonlyArray<{ start: number; end: number }>,
    windowSize: number,
    stepSize: number,
): Array<{ start: number; end: number }> {
    const safeStep = Math.max(1, Math.round(stepSize));
    const windows: Array<{ start: number; end: number }> = [];
    for (const range of ranges) {
        const length = range.end - range.start;
        if (length <= 0) continue;
        const safeWindow = Math.max(1, Math.min(length, Math.round(windowSize)));
        if (length <= safeWindow) {
            windows.push({ start: range.start, end: range.end });
            continue;
        }
        for (let start = range.start; start <= range.end - safeWindow; start += safeStep) {
            windows.push({ start, end: start + safeWindow });
        }
        const last = windows[windows.length - 1];
        if (!last || last.end < range.end) {
            windows.push({ start: range.end - safeWindow, end: range.end });
        }
    }
    return windows;
}

export interface BasePrefixSums {
    gc: Float64Array;
    valid: Int32Array;
    canonical: Int32Array;
    ambiguous: Int32Array;
}

export function buildBasePrefixSums(normalizedSequence: string): BasePrefixSums {
    const n = normalizedSequence.length;
    const gc = new Float64Array(n + 1);
    const valid = new Int32Array(n + 1);
    const canonical = new Int32Array(n + 1);
    const ambiguous = new Int32Array(n + 1);
    for (let i = 0; i < n; i += 1) {
        const base = normalizedSequence[i].toUpperCase();
        const isCanon = base === 'A' || base === 'C' || base === 'G' || base === 'T' || base === 'U';
        const weight = IUPAC_GC_WEIGHTS[base];
        gc[i + 1] = gc[i] + (weight ?? 0);
        valid[i + 1] = valid[i] + (weight !== undefined ? 1 : 0);
        canonical[i + 1] = canonical[i] + (isCanon ? 1 : 0);
        ambiguous[i + 1] = ambiguous[i] + (isCanon ? 0 : 1);
    }
    return { gc, valid, canonical, ambiguous };
}

export function windowGcFromPrefix(sums: BasePrefixSums, start: number, end: number): number {
    const total = sums.valid[end] - sums.valid[start];
    if (total <= 0) return 0;
    return ((sums.gc[end] - sums.gc[start]) / total) * 100;
}

export function windowAmbiguityFromPrefix(sums: BasePrefixSums, start: number, end: number): number {
    const length = end - start;
    if (length <= 0) return 0;
    return ((sums.ambiguous[end] - sums.ambiguous[start]) / length) * 100;
}

function clampOptional(value: number, range?: readonly [number, number]): number {
    if (!range) return value;
    return Math.min(range[1], Math.max(range[0], value));
}

function fitLocalQuadraticAtZero(values: readonly number[], centerIndex: number, lo: number, hi: number): number {
    let s0 = 0;
    let s1 = 0;
    let s2 = 0;
    let s3 = 0;
    let s4 = 0;
    let t0 = 0;
    let t1 = 0;
    let t2 = 0;
    for (let j = lo; j <= hi; j += 1) {
        const x = j - centerIndex;
        const x2 = x * x;
        const y = values[j];
        s0 += 1;
        s1 += x;
        s2 += x2;
        s3 += x2 * x;
        s4 += x2 * x2;
        t0 += y;
        t1 += x * y;
        t2 += x2 * y;
    }
    if (s0 < 5) {
        return s0 > 0 ? t0 / s0 : values[centerIndex];
    }
    // Symmetric 3x3 normal equations: [s0 s1 s2; s1 s2 s3; s2 s3 s4] * [c0, c1, c2]^T = [t0, t1, t2]^T
    const det =
        s0 * (s2 * s4 - s3 * s3)
        - s1 * (s1 * s4 - s3 * s2)
        + s2 * (s1 * s3 - s2 * s2);
    if (Math.abs(det) < 1e-9) {
        return t0 / s0;
    }
    const num0 =
        t0 * (s2 * s4 - s3 * s3)
        - s1 * (t1 * s4 - s3 * t2)
        + s2 * (t1 * s3 - s2 * t2);
    return num0 / det;
}

export function smoothSeries(
    values: readonly number[],
    method: SequenceSmoothingMethod,
    span: number,
    clampRange?: readonly [number, number],
): { values: number[]; effectiveSpan: number } {
    const n = values.length;
    if (method === 'none' || n <= 2) {
        return { values: Array.from(values), effectiveSpan: 1 };
    }
    const requestedSpan = normalizeSmoothingSpan(method, span);
    const maxOdd = n % 2 === 1 ? n : n - 1;
    const minSpan = method === 'savitzky_golay' ? 5 : 3;
    if (maxOdd < minSpan) {
        return { values: Array.from(values), effectiveSpan: 1 };
    }
    const effectiveSpan = Math.min(requestedSpan, maxOdd);
    const half = Math.floor(effectiveSpan / 2);
    const out = new Array<number>(n);

    if (method === 'moving_average') {
        // O(n) prefix sum for centered uniform moving average
        const prefix = new Float64Array(n + 1);
        for (let i = 0; i < n; i += 1) prefix[i + 1] = prefix[i] + values[i];
        for (let i = 0; i < n; i += 1) {
            const lo = Math.max(0, i - half);
            const hi = Math.min(n - 1, i + half);
            out[i] = clampOptional((prefix[hi + 1] - prefix[lo]) / (hi - lo + 1), clampRange);
        }
        return { values: out, effectiveSpan };
    }

    if (method === 'gaussian') {
        const sigma = Math.max(0.6, half / 2);
        const inv2Sig2 = 0.5 / (sigma * sigma);
        const kernel = new Float64Array(half + 1);
        for (let d = 0; d <= half; d += 1) {
            kernel[d] = Math.exp(-d * d * inv2Sig2);
        }
        for (let i = 0; i < n; i += 1) {
            const lo = Math.max(0, i - half);
            const hi = Math.min(n - 1, i + half);
            let weightedSum = 0;
            let weightTotal = 0;
            for (let j = lo; j <= hi; j += 1) {
                const w = kernel[Math.abs(j - i)];
                weightedSum += values[j] * w;
                weightTotal += w;
            }
            out[i] = clampOptional(weightTotal > 0 ? weightedSum / weightTotal : values[i], clampRange);
        }
        return { values: out, effectiveSpan };
    }

    if (method === 'median') {
        const scratch: number[] = [];
        for (let i = 0; i < n; i += 1) {
            const lo = Math.max(0, i - half);
            const hi = Math.min(n - 1, i + half);
            scratch.length = 0;
            for (let j = lo; j <= hi; j += 1) scratch.push(values[j]);
            scratch.sort((a, b) => a - b);
            const m = scratch.length;
            const med = m % 2 === 1 ? scratch[(m - 1) / 2] : (scratch[m / 2 - 1] + scratch[m / 2]) / 2;
            out[i] = clampOptional(med, clampRange);
        }
        return { values: out, effectiveSpan };
    }

    // savitzky_golay (local degree-2 polynomial)
    // Precompute exact interior weights for speed; use full 3x3 least-squares at boundaries.
    let s2 = 0;
    let s4 = 0;
    for (let d = -half; d <= half; d += 1) {
        const d2 = d * d;
        s2 += d2;
        s4 += d2 * d2;
    }
    const denom = effectiveSpan * s4 - s2 * s2;
    const interiorWeights = new Float64Array(effectiveSpan);
    for (let k = 0; k < effectiveSpan; k += 1) {
        const d = k - half;
        interiorWeights[k] = (s4 - s2 * d * d) / denom;
    }
    for (let i = 0; i < n; i += 1) {
        if (i >= half && i <= n - 1 - half) {
            let acc = 0;
            for (let k = 0; k < effectiveSpan; k += 1) {
                acc += values[i - half + k] * interiorWeights[k];
            }
            out[i] = clampOptional(acc, clampRange);
        } else {
            const lo = i < half ? 0 : n - effectiveSpan;
            const hi = i < half ? effectiveSpan - 1 : n - 1;
            out[i] = clampOptional(fitLocalQuadraticAtZero(values, i, lo, hi), clampRange);
        }
    }
    return { values: out, effectiveSpan };
}
