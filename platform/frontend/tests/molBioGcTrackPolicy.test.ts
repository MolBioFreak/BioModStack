import assert from 'node:assert/strict';
import test from 'node:test';

import {
    buildBasePrefixSums,
    buildWindowsForRanges,
    normalizeSmoothingSpan,
    resolveWindowAndStep,
    shouldComputeRestrictionPositions,
    smoothSeries,
    windowAmbiguityFromPrefix,
    windowGcFromPrefix,
} from '../src/components/MolBioToolkit/utils/gcTrackPolicy.js';

test('restriction-site scans run only for the restriction-density metric', () => {
    assert.equal(shouldComputeRestrictionPositions('gc'), false);
    assert.equal(shouldComputeRestrictionPositions('ambiguity_density'), false);
    assert.equal(shouldComputeRestrictionPositions('homopolymer_burden'), false);
    assert.equal(shouldComputeRestrictionPositions('restriction_density'), true);
});

test('prefix sums compute exact GC and ambiguity percentages over arbitrary windows', () => {
    const sums = buildBasePrefixSums('GGCCAAANN');
    assert.equal(windowGcFromPrefix(sums, 0, 4), 100);
    assert.equal(windowGcFromPrefix(sums, 2, 7), 40);
    // Ambiguous N bases are excluded from the GC denominator
    assert.equal(windowGcFromPrefix(sums, 0, 9), (4 / 7) * 100);
    assert.equal(windowGcFromPrefix(sums, 7, 9), 0);
    assert.equal(windowAmbiguityFromPrefix(sums, 0, 9), (2 / 9) * 100);
    assert.equal(windowAmbiguityFromPrefix(sums, 0, 7), 0);
});

test('resolveWindowAndStep scales auto step with custom window and caps extreme window counts', () => {
    const autoDefault = resolveWindowAndStep({
        sequenceLength: 1000,
        spanLength: 1000,
        defaultWindowSize: 60,
        customWindowSize: null,
        customStepSize: null,
    });
    assert.equal(autoDefault.windowSize, 60);
    assert.equal(autoDefault.effectiveStepSize, 20);
    assert.equal(autoDefault.stepClamped, false);

    const fineCustom = resolveWindowAndStep({
        sequenceLength: 1000,
        spanLength: 1000,
        defaultWindowSize: 60,
        customWindowSize: 12,
        customStepSize: null,
    });
    assert.equal(fineCustom.windowSize, 12);
    assert.equal(fineCustom.effectiveStepSize, 4);
    assert.equal(fineCustom.stepClamped, false);

    const capped = resolveWindowAndStep({
        sequenceLength: 50000,
        spanLength: 50000,
        defaultWindowSize: 60,
        customWindowSize: 10,
        customStepSize: 1,
        maxWindows: 1000,
    });
    assert.equal(capped.requestedStepSize, 1);
    assert.equal(capped.stepClamped, true);
    assert.ok(capped.effectiveStepSize >= 50);
});

test('buildWindowsForRanges covers selected subregions including terminal bases', () => {
    const wins = buildWindowsForRanges([{ start: 100, end: 112 }], 5, 4);
    assert.deepEqual(wins, [
        { start: 100, end: 105 },
        { start: 104, end: 109 },
        { start: 107, end: 112 },
    ]);
});

test('smoothSeries supports moving average, gaussian, median, and exact quadratic savitzky-golay', () => {
    assert.equal(normalizeSmoothingSpan('moving_average', 4), 5);
    assert.equal(normalizeSmoothingSpan('savitzky_golay', 3), 5);

    const raw = [10, 10, 90, 10, 10, 10, 10];
    const none = smoothSeries(raw, 'none', 5, [0, 100]);
    assert.deepEqual(none.values, raw);
    assert.equal(none.effectiveSpan, 1);

    const ma = smoothSeries(raw, 'moving_average', 3, [0, 100]);
    assert.equal(ma.effectiveSpan, 3);
    assert.ok(Math.abs(ma.values[2] - (110 / 3)) < 1e-9);

    const med = smoothSeries(raw, 'median', 3, [0, 100]);
    assert.deepEqual(med.values, [10, 10, 10, 10, 10, 10, 10]);

    const gauss = smoothSeries(raw, 'gaussian', 5, [0, 100]);
    assert.ok(gauss.values[2] > ma.values[2] && gauss.values[2] < 90);

    // Exact quadratic polynomial y = 20 + 3x + 0.5x^2 must be reproduced everywhere by Savitzky-Golay
    const quad = Array.from({ length: 9 }, (_, x) => 20 + 3 * x + 0.5 * x * x);
    const sg = smoothSeries(quad, 'savitzky_golay', 5, [0, 100]);
    assert.equal(sg.effectiveSpan, 5);
    quad.forEach((expected, i) => {
        assert.ok(Math.abs(sg.values[i] - expected) < 1e-9, `index ${i}: ${sg.values[i]} vs ${expected}`);
    });

    // Clamp protects against overshoot outside [0, 100]
    const step = [0, 0, 0, 100, 100, 100, 100];
    const sgStep = smoothSeries(step, 'savitzky_golay', 5, [0, 100]);
    for (const v of sgStep.values) {
        assert.ok(v >= 0 && v <= 100, `out of range: ${v}`);
    }
});
