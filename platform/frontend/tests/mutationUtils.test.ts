import assert from 'node:assert/strict';
import test from 'node:test';

import {
    AA_GROUPS,
    AMINO_ACIDS,
    STANDARD_AMINO_ACIDS,
    applyManualMutations,
    formatMutationLabel,
    generateAlanineScanLibrary,
    generateLibrary,
    generateRandomLibrary,
    generateSsmLibrary,
    mapAuthorSpecToSeqIndex,
    normalizeAminoAcids,
    parseMutationSpec,
    parseMutationString,
    parsePositionList,
    parseRegions,
    variantsToCsv,
    type MutationRegion,
} from '../src/utils/mutationUtils';
import type { Chain } from '../src/utils/pdbUtils';

const KABAT_CHAIN: Chain = {
    id: 'H',
    sequence: 'MGAYWK',
    length: 6,
    residues: [
        { chainId: 'H', resNum: -2, resName: 'MET', aa: 'M', seqIndex: 1 },
        { chainId: 'H', resNum: 100, resName: 'GLY', aa: 'G', seqIndex: 2 },
        { chainId: 'H', resNum: 100, iCode: 'A', resName: 'ALA', aa: 'A', seqIndex: 3 },
        { chainId: 'H', resNum: 100, iCode: 'B', resName: 'TYR', aa: 'Y', seqIndex: 4 },
        { chainId: 'H', resNum: 101, resName: 'TRP', aa: 'W', seqIndex: 5 },
        { chainId: 'H', resNum: 105, resName: 'LYS', aa: 'K', seqIndex: 6 },
    ],
};

test('preserves canonical amino acid exports, groups, normalization, and label formatting', () => {
    assert.equal(STANDARD_AMINO_ACIDS.length, 20);
    assert.deepEqual(AMINO_ACIDS, STANDARD_AMINO_ACIDS);
    assert.equal(Object.values(AA_GROUPS).flat().length, 20);
    assert.deepEqual(normalizeAminoAcids('a, k, z, 1, A, m'), ['A', 'K', 'M']);

    assert.equal(formatMutationLabel({ position: 42, from: 'A', to: 'G', type: 'substitution' }), 'A42G');
    assert.equal(formatMutationLabel({ position: 10, from: '', to: 'GS', type: 'insertion' }), 'ins10GS');
    assert.equal(formatMutationLabel({ position: 10, from: 'M', to: '', type: 'deletion' }), 'del10M');
    assert.equal(formatMutationLabel({ position: 10, from: 'MKT', to: '', type: 'deletion' }), 'del10-12');
});

test('parseRegions normalizes reversed ranges, deduplicates overlaps, and preserves non-overlapping regions', () => {
    assert.deepEqual(parseRegions(''), []);
    assert.deepEqual(parseRegions('42-23'), [
        { id: 'region-0', start: 23, end: 42, enabled: true },
    ]);
    assert.deepEqual(parseRegions('10-12, 10-12'), [
        { id: 'region-0', start: 10, end: 12, enabled: true },
    ]);
    assert.deepEqual(parseRegions('10-15, 12-18, 25-20'), [
        { id: 'region-0', start: 10, end: 18, enabled: true },
        { id: 'region-1', start: 20, end: 25, enabled: true },
    ]);
    assert.deepEqual(parseRegions('10-12, 13-15'), [
        { id: 'region-0', start: 10, end: 12, enabled: true },
        { id: 'region-1', start: 13, end: 15, enabled: true },
    ]);
    assert.deepEqual(parsePositionList('12-10, 10-11'), [10, 11, 12]);
});

test('mapAuthorSpecToSeqIndex and parseRegions support Chain author numbering, insertion codes, negatives, and gaps', () => {
    assert.equal(mapAuthorSpecToSeqIndex(-2, KABAT_CHAIN), 1);
    assert.equal(mapAuthorSpecToSeqIndex('100', KABAT_CHAIN), 2);
    assert.equal(mapAuthorSpecToSeqIndex('100A', KABAT_CHAIN), 3);
    assert.equal(mapAuthorSpecToSeqIndex('H:100B', KABAT_CHAIN), 4);
    assert.equal(mapAuthorSpecToSeqIndex('H101', KABAT_CHAIN), 5);
    assert.equal(mapAuthorSpecToSeqIndex('L:100A', KABAT_CHAIN), null);
    assert.equal(mapAuthorSpecToSeqIndex('999', KABAT_CHAIN), null);

    assert.deepEqual(parseRegions('100-101', KABAT_CHAIN), [
        { id: 'region-0', start: 2, end: 5, enabled: true },
    ]);
    assert.deepEqual(parseRegions('101-100A', KABAT_CHAIN), [
        { id: 'region-0', start: 3, end: 5, enabled: true },
    ]);
    assert.deepEqual(parseRegions('-2-100A', KABAT_CHAIN), [
        { id: 'region-0', start: 1, end: 3, enabled: true },
    ]);
    // Unresolved density gap (residues 102-104 missing) still resolves 101..103 to seqIndex 5
    assert.deepEqual(parseRegions('101-103', KABAT_CHAIN), [
        { id: 'region-0', start: 5, end: 5, enabled: true },
    ]);
    assert.deepEqual(parseRegions('L:100-101', KABAT_CHAIN), []);
});

test('generateLibrary / generateRandomLibrary prevents infinite loops on overlapping regions and deduplicates variants with bounded retries', () => {
    assert.equal(generateRandomLibrary, generateLibrary);

    const overlappingRegions: MutationRegion[] = [
        { id: 'r1', start: 1, end: 2, enabled: true },
        { id: 'r2', start: 2, end: 1, enabled: true },
    ];
    // Previously hung forever because validPositions had length 4 ([1,2,1,2]) while only 2 unique positions existed
    const variants = generateRandomLibrary('MKTGV', overlappingRegions, 'random', 10, [4, 4], { seed: 7 });
    assert.equal(variants.length, 10);
    for (const v of variants) {
        assert.equal(v.mutations.length, 2);
        assert.notEqual(v.sequence, 'MKTGV');
    }
    assert.equal(new Set(variants.map((v) => v.sequence)).size, 10);

    // Single position has only 19 unique mutants; requesting 80 terminates cleanly with <= 19 unique variants
    const singlePos = generateRandomLibrary('MKTGV', [{ id: 'p1', start: 1, end: 1, enabled: true }], 'random', 80, [1, 1], { seed: 42 });
    assert.equal(singlePos.length, 19);
    assert.equal(new Set(singlePos.map((v) => v.sequence)).size, 19);
    assert.equal(singlePos.some((v) => v.sequence === 'MKTGV'), false);
});

test('generateRandomLibrary deterministic seeding produces identical results for same seed and diverges across seeds', () => {
    const regions: MutationRegion[] = [{ id: 'r0', start: 1, end: 10, enabled: true }];
    const base = 'ACDEFGHIKLMNPQRSTVWY';

    const runA = generateRandomLibrary(base, regions, 'conservative', 12, [2, 3], { seed: 12345 });
    const runB = generateRandomLibrary(base, regions, 'conservative', 12, [2, 3], { seed: 12345 });
    const runC = generateRandomLibrary(base, regions, 'conservative', 12, [2, 3], { seed: 99999 });

    assert.deepEqual(runA, runB);
    assert.notDeepEqual(runA.map((v) => v.sequence), runC.map((v) => v.sequence));

    // Also verify indels are deterministic under seed
    const indelA = generateRandomLibrary(base, regions, 'random', 6, [1, 1], {
        seed: 77,
        allowInsertions: true,
        allowDeletions: true,
        indelSizes: [1, 2],
        indelProbability: 0.75,
    });
    const indelB = generateRandomLibrary(base, regions, 'random', 6, [1, 1], {
        seed: 77,
        allowInsertions: true,
        allowDeletions: true,
        indelSizes: [1, 2],
        indelProbability: 0.75,
    });
    assert.deepEqual(indelA, indelB);
});

test('generateSsmLibrary generates exhaustive unique single-mutants across regions and respects AA/position filters', () => {
    const seq = 'MAKGV';
    const variants = generateSsmLibrary(seq, [{ id: 'r1', start: 3, end: 1, enabled: true }]);
    assert.equal(variants.length, 3 * 19);
    assert.equal(new Set(variants.map((v) => v.sequence)).size, 57);
    assert.equal(variants.some((v) => v.sequence === seq), false);
    assert.equal(variants[0].name, 'ssm_M1A');
    assert.equal(variants[0].sequence, 'AAKGV');

    const filtered = generateSsmLibrary(seq, [2, 4, 2], {
        allowedAAs: ['A', 'G', 'V'],
        excludedPositions: [4],
        namePrefix: '',
    });
    // Position 2 is 'A' -> allowed {A,G,V} minus WT 'A' => G, V
    assert.deepEqual(filtered.map((v) => v.name), ['A2G', 'A2V']);
    assert.deepEqual(filtered.map((v) => v.sequence), ['MGKGV', 'MVKGV']);
});

test('generateAlanineScanLibrary mutates non-Ala residues to Ala and supports optional alanineFallback', () => {
    const seq = 'MAKG';
    const fullScan = generateAlanineScanLibrary(seq);
    assert.deepEqual(fullScan.map((v) => v.name), ['ala_M1A', 'ala_K3A', 'ala_G4A']);
    assert.deepEqual(fullScan.map((v) => v.sequence), ['AAKG', 'MAAG', 'MAKA']);

    const withFallback = generateAlanineScanLibrary(seq, undefined, { alanineFallback: 'G' });
    assert.deepEqual(withFallback.map((v) => v.name), ['ala_M1A', 'ala_A2G', 'ala_K3A', 'ala_G4A']);
    assert.deepEqual(withFallback.map((v) => v.sequence), ['AAKG', 'MGKG', 'MAAG', 'MAKA']);

    const scoped = generateAlanineScanLibrary(seq, [{ id: 'r', start: 2, end: 3, enabled: true }]);
    assert.deepEqual(scoped.map((v) => v.name), ['ala_K3A']);
    assert.deepEqual(generateAlanineScanLibrary(seq, []), []);
});

test('parseMutationSpec, parseMutationString, and applyManualMutations handle substitutions, indels, author numbering, and validation errors', () => {
    const seq = 'MGAYWK';

    assert.deepEqual(parseMutationSpec('M1V', seq), { position: 1, from: 'M', to: 'V', type: 'substitution' });
    assert.equal(parseMutationSpec('A1V', seq), null);

    const parsed = parseMutationString('M1V, K6E+G2A/del4-5 ins3GG', seq);
    assert.deepEqual(parsed.errors, []);
    assert.equal(parsed.mutations.length, 5);
    const applied = applyManualMutations(seq, parsed.mutations);
    // M1->V, G2->A, A3 + ins GG, del 4-5 (YW), K6->E => VAAGGE
    assert.equal(applied.sequence, 'VAAGGE');

    // Author-numbered mutations with insertion code and negative resNum
    const authorParsed = parseMutationString('M-2V, H:A100AG, Y100BF', KABAT_CHAIN.sequence, KABAT_CHAIN);
    assert.deepEqual(authorParsed.errors, []);
    assert.deepEqual(authorParsed.mutations.map((m) => `${m.from}${m.position}${m.to}`), ['M1V', 'A3G', 'Y4F']);
    assert.equal(applyManualMutations(KABAT_CHAIN.sequence, authorParsed.mutations).sequence, 'VGGFWK');

    // Error reporting for invalid tokens, WT mismatches, no-ops, out-of-range, and duplicate positions
    const bad = parseMutationString('M1M, K1V, M99A, M1V, M1L, nonsense', seq);
    assert.equal(bad.mutations.length, 1);
    assert.equal(bad.errors.length, 5);
    assert.match(bad.errors.join(' | '), /No-op/);
    assert.match(bad.errors.join(' | '), /Wild-type mismatch/);
    assert.match(bad.errors.join(' | '), /exceeds sequence length/);
    assert.match(bad.errors.join(' | '), /Duplicate substitution/);
    assert.match(bad.errors.join(' | '), /Unrecognized mutation syntax/);
});

test('variantsToCsv emits valid RFC 4180 CSV with escaped fields', () => {
    const variants = [
        applyManualMutations('MAKG', [
            { position: 1, from: 'M', to: 'V', type: 'substitution' },
            { position: 3, from: 'K', to: 'E', type: 'substitution' },
        ], 'var, "quoted"'),
    ];
    const csv = variantsToCsv(variants);
    const lines = csv.split('\n');
    assert.equal(lines[0], 'name,mutations,mutation_count,sequence');
    assert.equal(lines[1], '"var, ""quoted""",M1V;K3E,2,VAEG');
});
