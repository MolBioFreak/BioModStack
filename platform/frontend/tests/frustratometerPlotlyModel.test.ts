import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';
import {
    CANONICAL_AMINO_ACIDS,
    FRUSTRATOMETER_THRESHOLDS,
    classifyFrustrationIndex,
    type FrustratometerMutationRow,
    type FrustratometerResidueRow,
    type FrustratometerSummary,
} from '../src/lib/frustratometerApi';
import {
    buildAminoAcidBoxTraces,
    buildFrustratometerPlotlyModel,
    buildModeBoxTraces,
    buildModeHistogramData,
    buildModeHistogramThresholdGuides,
} from '../src/components/frustratometer/frustratometerPlotlyModel';

function sampleResidues(): FrustratometerResidueRow[] {
    return [
        {
            chain: 'A',
            res_idx: 1,
            auth_chain: 'A',
            auth_seq: 10,
            ins_code: '',
            label_chain: 'A',
            label_seq: 1,
            aa: 'A',
            status: 'original',
            is_observed: true,
            frst_index: -1.4,
            frst_state: 'highly',
            native_energy: -3.2,
            label: 'A:10',
            mutational_5adens: {
                total: 10, n_highly: 4, n_neutral: 4, n_minimally: 2,
                rel_highly: 0.4, rel_neutral: 0.4, rel_minimally: 0.2,
            },
            configurational_5adens: {
                total: 8, n_highly: 2, n_neutral: 3, n_minimally: 3,
                rel_highly: 0.25, rel_neutral: 0.375, rel_minimally: 0.375,
            },
        },
        {
            chain: 'A',
            res_idx: 2,
            auth_chain: 'A',
            auth_seq: 11,
            ins_code: 'A',
            label_chain: 'A',
            label_seq: 2,
            aa: 'G',
            status: 'original',
            is_observed: true,
            frst_index: 0.8,
            frst_state: 'minimally',
            native_energy: -5.5,
            label: 'A:11A',
            mutational_5adens: {
                total: 6, n_highly: 1, n_neutral: 2, n_minimally: 3,
                rel_highly: 1 / 6, rel_neutral: 2 / 6, rel_minimally: 3 / 6,
            },
            configurational_5adens: {
                total: 5, n_highly: 0, n_neutral: 2, n_minimally: 3,
                rel_highly: 0, rel_neutral: 0.4, rel_minimally: 0.6,
            },
        },
        {
            chain: 'A',
            res_idx: 3,
            auth_chain: 'A',
            auth_seq: null,
            ins_code: '',
            label_chain: null,
            label_seq: null,
            aa: 'K',
            status: 'gap_inserted',
            is_observed: false,
            frst_index: null,
            frst_state: 'unavailable',
            native_energy: null,
            label: 'A:[gap_inserted:3]',
        },
    ];
}

function sampleMutations(): FrustratometerMutationRow[] {
    const rows: FrustratometerMutationRow[] = [];
    CANONICAL_AMINO_ACIDS.forEach((aa, idx) => {
        const score = aa === 'A' ? -1.4 : Number((-1.5 + idx * 0.15).toFixed(4));
        rows.push({
            chain: 'A',
            res_idx: 1,
            auth_chain: 'A',
            auth_seq: 10,
            ins_code: '',
            label_chain: 'A',
            label_seq: 1,
            status: 'original',
            is_observed: true,
            label: 'A:10',
            aa_native: 'A',
            aa_mutant: aa,
            native_energy: -3.2,
            mutant_energy: Number((-3.2 + idx * 0.1).toFixed(4)),
            frst_index: score,
            frst_state: classifyFrustrationIndex('singleresidue', score),
        });
    });
    CANONICAL_AMINO_ACIDS.forEach((aa, idx) => {
        const score = aa === 'G' ? 0.8 : Number((-1.2 + idx * 0.12).toFixed(4));
        rows.push({
            chain: 'A',
            res_idx: 2,
            auth_chain: 'A',
            auth_seq: 11,
            ins_code: 'A',
            label_chain: 'A',
            label_seq: 2,
            status: 'original',
            is_observed: true,
            label: 'A:11A',
            aa_native: 'G',
            aa_mutant: aa,
            native_energy: -5.5,
            mutant_energy: Number((-5.5 + idx * 0.05).toFixed(4)),
            frst_index: score,
            frst_state: classifyFrustrationIndex('singleresidue', score),
        });
    });
    return rows;
}

function makeReadySummary(): FrustratometerSummary {
    const perAminoAcid = Object.fromEntries(
        CANONICAL_AMINO_ACIDS.map((aa, idx) => [
            aa,
            {
                count: 2,
                mean: Number((3.0 + idx * 0.01).toFixed(4)),
                median: Number((5.555 + idx * 0.01).toFixed(4)),
                std: Number((1.414 + idx * 0.01).toFixed(4)),
                min: Number((-4.444 - idx * 0.01).toFixed(4)),
                max: Number((9.123 + idx * 0.01).toFixed(4)),
                q1: Number((2.222 + idx * 0.01).toFixed(4)),
                q3: Number((7.777 + idx * 0.01).toFixed(4)),
                iqr: 5.555,
                histogram: null,
            },
        ]),
    );
    return {
        contract: 'pytorch_frustratometer.summary.v1',
        model_id: 'pytorch_frustratometer',
        stats_status: 'ready',
        stats_unavailable_reason: null,
        stats_run: { run_id: 'tk-sentinel-1', tool_id: 'descriptive.summary' },
        stale: false,
        analysis_run_id: 'ar-sentinel-1',
        histogram_bins: 10,
        shared_bins: false,
        job_id: 'job-1',
        job_status: 'completed',
        job_name: '1UBQ',
        prefix: '1UBQ.pdb',
        settings: null,
        source: null,
        package_version: '0.1.0',
        image_digest: null,
        passes: [],
        thresholds: { ...FRUSTRATOMETER_THRESHOLDS },
        available_modes: ['singleresidue', 'mutational', 'configurational', 'smooth'],
        available_scans: { singleresidue_mutations: true, mutational_contact_mutations: false },
        chains: ['A'],
        mode_summaries: {
            singleresidue: {
                total: 3, scored: 2, unavailable: 1,
                highly_count: 1, neutral_count: 0, minimally_count: 1,
                highly_fraction: 0.5, neutral_fraction: 0, minimally_fraction: 0.5,
                mean_frst_index: 4.321,
                median_frst_index: 7.777,
                std_frst_index: 2.222,
                min_frst_index: -9.999,
                max_frst_index: 9.999,
                q1_frst_index: -3.141,
                q3_frst_index: 8.888,
                iqr_frst_index: 12.029,
                histogram: { edges: [-2.0, -1.0, 0.0, 1.0], bin_edges: [-2.0, -1.0, 0.0, 1.0], counts: [1, 0, 1] },
            },
            mutational: {
                total: 12, scored: 12, unavailable: 0,
                highly_count: 3, neutral_count: 5, minimally_count: 4,
                highly_fraction: 0.25, neutral_fraction: 5 / 12, minimally_fraction: 4 / 12,
                mean_frst_index: 0.111,
                median_frst_index: 0.222,
                std_frst_index: 0.888,
                min_frst_index: -2.5,
                max_frst_index: 2.5,
                q1_frst_index: -0.5,
                q3_frst_index: 0.9,
                iqr_frst_index: 1.4,
                histogram: { bin_edges: [-2.5, 0.0, 2.5], counts: [5, 7] },
            },
            configurational: {
                total: 10, scored: 10, unavailable: 0,
                highly_count: 2, neutral_count: 4, minimally_count: 4,
                highly_fraction: 0.2, neutral_fraction: 0.4, minimally_fraction: 0.4,
                mean_frst_index: 0.3,
                median_frst_index: 0.4,
                std_frst_index: 0.7,
                min_frst_index: -1.8,
                max_frst_index: 2.1,
                q1_frst_index: -0.3,
                q3_frst_index: 1.0,
                iqr_frst_index: 1.3,
                histogram: { edges: [-2.0, 0.0, 2.0], counts: [4, 6] },
            },
            smooth: {
                total: 8, scored: 8, unavailable: 0,
                highly_count: 2, neutral_count: 4, minimally_count: 2,
                highly_fraction: 0.25, neutral_fraction: 0.5, minimally_fraction: 0.25,
                mean_frst_index: -0.1,
                median_frst_index: -0.2,
                std_frst_index: 0.9,
                min_frst_index: -2.0,
                max_frst_index: 1.6,
                q1_frst_index: -1.1,
                q3_frst_index: 0.7,
                iqr_frst_index: 1.8,
                histogram: { edges: [-2.0, -1.2, 0.8, 2.0], bin_edges: [-2.0, -1.2, 0.8, 2.0], counts: [2, 4, 2] },
            },
        },
        mutation_scan_statistics: {
            per_amino_acid: perAminoAcid,
            per_residue_alternatives: {
                'A:1': { count: 19, mean: 0.5, median: 4.321, std: 1.1, min: -1.5, max: 1.35, q1: -0.5, q3: 0.8, iqr: 1.3 },
                'A:2': { count: 19, mean: -0.2, median: -6.789, std: 0.9, min: -1.2, max: 1.08, q1: -0.7, q3: 0.4, iqr: 1.1 },
            },
            per_residue_alternatives_truncated: false,
        },
        hotspots: [],
        repair: { total: 3, observed: 2, gap_inserted: 1, excluded: 0 },
        artifacts: [],
    };
}

test('mode box-and-whisker and histograms strictly consume Stats Toolkit sentinels and native thresholds', () => {
    const summary = makeReadySummary();
    const model = buildFrustratometerPlotlyModel(summary, sampleResidues(), 'configurational', sampleMutations());

    assert.equal(model.statsReady, true);
    assert.equal(model.hasAnyModeBoxStats, true);
    assert.equal(model.hasAnyModeHistogram, true);
    assert.equal(model.densityMode, 'configurational');
    assert.deepEqual(model.densityHighly, [2, 0, 0]);
    assert.deepEqual(model.thresholds, { highlyMax: -1.0, minimallyMin: 0.55 });

    const boxTraces = buildModeBoxTraces(model.modeDistributions) as Array<Record<string, unknown>>;
    assert.equal(boxTraces.length, 4);
    assert.deepEqual(boxTraces[0].q1, [-3.141]);
    assert.deepEqual(boxTraces[0].median, [7.777]);
    assert.deepEqual(boxTraces[0].q3, [8.888]);
    assert.deepEqual(boxTraces[0].lowerfence, [-9.999]);
    assert.deepEqual(boxTraces[0].upperfence, [9.999]);
    assert.deepEqual(boxTraces[0].mean, [4.321]);
    assert.deepEqual(boxTraces[0].sd, [2.222]);
    assert.equal(boxTraces[0].boxpoints, false);

    const srHist = buildModeHistogramData(model.modeDistributions[0]) as Array<Record<string, unknown>>;
    assert.deepEqual(srHist[0].x, [-1.5, -0.5, 0.5]);
    assert.deepEqual(srHist[0].y, [1, 0, 1]);
    assert.deepEqual(srHist[0].width, [1, 1, 1]);

    const mutHist = buildModeHistogramData(model.modeDistributions[1]) as Array<Record<string, unknown>>;
    assert.deepEqual(mutHist[0].x, [-1.25, 1.25]);
    assert.deepEqual(mutHist[0].y, [5, 7]);

    const srGuides = buildModeHistogramThresholdGuides(model.modeDistributions[0]);
    assert.equal(srGuides.shapes[0].x0, -1.0);
    assert.equal(srGuides.shapes[1].x0, 0.55);

    const mutGuides = buildModeHistogramThresholdGuides(model.modeDistributions[1]);
    assert.equal(mutGuides.shapes[0].x0, -1.0);
    assert.equal(mutGuides.shapes[1].x0, 0.78);

    const smoothEntry = model.modeDistributions.find((m) => m.mode === 'smooth')!;
    const smoothGuides = buildModeHistogramThresholdGuides(smoothEntry);
    assert.equal(smoothGuides.shapes[0].x0, 0.8);
    assert.equal(smoothGuides.shapes[1].x0, -1.2);
    assert.match(String(smoothGuides.annotations[0].text), /inverted/i);
    assert.match(String(smoothGuides.annotations[1].text), /inverted/i);
});

test('full 20-AA mutation landscape uses Stats Toolkit sentinel AA quantiles and per-residue medians with zero local median math', () => {
    const summary = makeReadySummary();
    const model = buildFrustratometerPlotlyModel(summary, sampleResidues(), 'mutational', sampleMutations());
    const ml = model.mutationLandscape!;
    assert.ok(ml);

    assert.equal(ml.heatmapScores.length, 20);
    assert.ok(ml.heatmapScores.every((row) => row.length === 3));
    assert.ok(ml.heatmapScores.every((row) => row[2] === null));

    const hoverA0 = ml.heatmapHoverText[0][0];
    assert.ok(hoverA0.includes('Residue A:10'));
    assert.ok(hoverA0.includes('WT A → A (native WT)'));
    assert.ok(hoverA0.includes('Single-residue FrstIndex: -1.400'));
    assert.ok(hoverA0.includes('Delta vs native: +0.000'));
    assert.ok(hoverA0.includes('Native energy: -3.200'));
    assert.ok(hoverA0.includes('Mutant energy: -3.200'));
    assert.ok(hoverA0.includes('Class: Highly frustrated'));
    assert.deepEqual(ml.heatmapCustomData[1][0], ['A:1', 'C']);

    assert.equal(ml.hasAnyAminoAcidBoxStats, true);
    const aaBoxes = buildAminoAcidBoxTraces(ml.aminoAcidDistributions) as Array<Record<string, unknown>>;
    assert.equal(aaBoxes.length, 20);
    assert.equal(aaBoxes[0].name, 'A');
    assert.deepEqual(aaBoxes[0].q1, [2.222]);
    assert.deepEqual(aaBoxes[0].median, [5.555]);
    assert.deepEqual(aaBoxes[0].q3, [7.777]);
    assert.deepEqual(aaBoxes[0].lowerfence, [-4.444]);
    assert.deepEqual(aaBoxes[0].upperfence, [9.123]);
    assert.deepEqual(aaBoxes[0].mean, [3.0]);
    assert.deepEqual(aaBoxes[0].sd, [1.414]);
    assert.deepEqual(aaBoxes[0].y, [[-1.4, -1.2]]);

    assert.ok(Math.abs(ml.bestAlternativeDeltas[0]! - (1.35 - (-1.4))) < 1e-9);
    assert.ok(Math.abs(ml.worstAlternativeDeltas[0]! - (-1.35 - (-1.4))) < 1e-9);
    assert.equal(ml.bestAlternativeDeltas[2], null);
    assert.equal(ml.worstAlternativeDeltas[2], null);

    assert.equal(ml.hasAnyMedianAlternative, true);
    assert.deepEqual(ml.medianAlternativeScores, [4.321, -6.789, null]);

    assert.ok(Math.abs(ml.highAlternativeFractions[0]! - (3 / 19)) < 1e-12);
    assert.ok(Math.abs(ml.minimalAlternativeFractions[0]! - (6 / 19)) < 1e-12);
    assert.equal(ml.highAlternativeFractions[2], null);

    for (const aa of CANONICAL_AMINO_ACIDS) {
        const frac = ml.substitutionClassFractions[aa];
        assert.equal(frac.total, 3);
        assert.ok(Math.abs(frac.unavailable - (1 / 3)) < 1e-12);
        assert.ok(Math.abs(frac.highly + frac.neutral + frac.minimally + frac.unavailable - 1) < 1e-12);
    }
});

test('emits zero client-side median/quartile/histogram fallbacks when stats_status !== ready or truncated', () => {
    const notComputed: FrustratometerSummary = {
        ...makeReadySummary(),
        stats_status: 'not_computed',
        mutation_scan_statistics: null,
    };
    const modelPending = buildFrustratometerPlotlyModel(notComputed, sampleResidues(), 'mutational', sampleMutations());
    assert.equal(modelPending.statsReady, false);
    assert.equal(modelPending.hasAnyModeBoxStats, false);
    assert.equal(modelPending.hasAnyModeHistogram, false);
    assert.deepEqual(buildModeBoxTraces(modelPending.modeDistributions), []);
    assert.equal(modelPending.mutationLandscape?.hasAnyAminoAcidBoxStats, false);
    assert.deepEqual(buildAminoAcidBoxTraces(modelPending.mutationLandscape!.aminoAcidDistributions), []);
    assert.deepEqual(modelPending.mutationLandscape?.medianAlternativeScores, [null, null, null]);
    assert.equal(modelPending.mutationLandscape?.hasAnyMedianAlternative, false);

    const truncated: FrustratometerSummary = {
        ...makeReadySummary(),
        mutation_scan_statistics: {
            per_amino_acid: makeReadySummary().mutation_scan_statistics!.per_amino_acid,
            per_residue_alternatives: {},
            per_residue_alternatives_truncated: true,
        },
    };
    const modelTrunc = buildFrustratometerPlotlyModel(truncated, sampleResidues(), 'mutational', sampleMutations());
    assert.equal(modelTrunc.mutationLandscape?.perResidueAlternativesTruncated, true);
    assert.equal(modelTrunc.mutationLandscape?.hasAnyMedianAlternative, false);
    assert.deepEqual(modelTrunc.mutationLandscape?.medianAlternativeScores, [null, null, null]);
});

test('source enforces zero local statistical reducers, InspectablePlot wrapping, and descriptive delta labeling', () => {
    const modelSrc = readFileSync(resolve('src/components/frustratometer/frustratometerPlotlyModel.ts'), 'utf8');
    const analyticsSrc = readFileSync(resolve('src/components/frustratometer/FrustratometerPlotlyAnalytics.tsx'), 'utf8');
    const bannedStatsPattern = new RegExp('function (mean|median|std|quantile|percentile|pearson|spearman|histogram)\b|const (mean|median|quantile|pearson|histogram)\s*=');
    assert.doesNotMatch(modelSrc, bannedStatsPattern);
    assert.doesNotMatch(analyticsSrc, bannedStatsPattern);
    assert.ok(!analyticsSrc.includes('<Plot '));
    assert.ok(analyticsSrc.includes('<InspectablePlot'));
    assert.match(analyticsSrc, /not a redesign recommendation/i);
});
