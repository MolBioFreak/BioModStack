import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';

import type { CmLegacyLandscapeRow, CmResults } from '../src/components/conformationalMapping/conformationalMappingApi.js';
import {
    CANONICAL_AMINO_ACIDS,
    candidateLabel,
    candidateStructureArtifact,
    candidateStructureMap,
    canonicalAnalysis,
    canonicalBioEmu2Convergence,
    canonicalBioEmu2Mds,
    canonicalEnsemble,
    canonicalFrustratometerSummary,
    isBioEmu2PropagationEnsemble,
    canonicalRequestFrustratometerRequiredness,
    ensembleCandidates,
    groupLegacyExact20Landscape,
    isFrustratometerSkipped,
    formatCandidatePhysicalityLabel,
    optionalCanonicalAnalysis,
    parseCandidatePhysicality,
    requireApprovedCmResults,
} from '../src/components/conformationalMapping/conformationalMappingSemantics.js';

const sha = (letter: string) => letter.repeat(64);
const coordinate = { backend: 'protenix_v2_ensemble', target_id: 'target-a', ordered_seed: 101, sample_index: 0 };
const candidate = {
    candidate_id: 'candidate-a', backend_coordinates: coordinate,
    authoritative_structure_path: 'native/target-a/structure.cif', authoritative_structure_sha256: sha('b'),
    sidecar_paths: ['native/target-a/confidence.json', 'native/target-a/full-data.json'],
};
const ensemble = {
    schema_name: 'cm_ensemble', schema_version: 1, request_id: 'request-a', request_sha256: sha('a'),
    source_snapshot_sha256: sha('c'), backend: 'protenix_v2_ensemble', runtime_identity: 'runtime',
    container_digest: `sha256:${sha('d')}`, checkpoint_sha256: sha('e'), feature_policy_sha256: sha('f'),
    expected_cardinality: 1, expected_coordinates: [coordinate], candidates: [candidate],
    native_manifest_path: 'cm_native_artifacts_v1.json', native_manifest_sha256: sha('1'), warnings: [], omissions: [],
    terminal_status: 'complete', started_at: '2026-07-19T00:00:00Z', completed_at: '2026-07-19T00:01:00Z',
    resumable: true, resume_key: sha('2'),
};
const baseResults = (): CmResults => ({
    request_id: 'request-a', backend: 'protenix_v2_ensemble', status: 'completed',
    result_contract_id: 'conformational_mapping_protenix_v1',
    records: [{ type: 'ensemble', key: 'primary', sha256: sha('3'), payload: ensemble }],
    artifacts: [{ artifact_id: 'artifact-a', candidate_id: 'candidate-a', role: 'authoritative_cif',
        relative_path: 'native/target-a/structure.cif', sha256: sha('b'), bytes: 20, media_type: 'chemical/x-mmcif' }],
});

test('test_cm13_001_only_approved_contracts_render', () => {
    assert.equal(requireApprovedCmResults(baseResults()).request_id, 'request-a');
});

test('test_cm13_002_unknown_contract_fails_closed', () => {
    const results = baseResults();
    results.result_contract_id = 'conformational_mapping_future_v9';
    assert.throws(() => requireApprovedCmResults(results), /Unknown/);
});

test('test_cm13_003_candidate_order_and_identity', () => {
    assert.deepEqual(ensembleCandidates(baseResults()).map((item) => item.candidate_id), ['candidate-a']);
    const reordered = baseResults();
    (reordered.records[0].payload as typeof ensemble).expected_coordinates = [{ ...coordinate, sample_index: 1 }];
    assert.throws(() => ensembleCandidates(reordered), /order/);
});

test('external-import ensemble admits exactly zero candidate sidecars', () => {
    const results = baseResults();
    const payload = results.records[0].payload as typeof ensemble;
    const imported = {
        backend: 'external_import', target_id: 'target-a', staged_index: 0,
        source_content_sha256: sha('7'), staged_receipt_sha256: sha('8'),
    };
    results.backend = 'external_import';
    results.result_contract_id = 'conformational_mapping_import_v1';
    payload.backend = 'external_import';
    payload.expected_coordinates = [imported];
    payload.candidates[0] = {
        ...payload.candidates[0], backend_coordinates: imported, sidecar_paths: [],
    };
    assert.deepEqual(ensembleCandidates(results)[0].sidecar_paths, []);
    payload.candidates[0].sidecar_paths = ['global-import-receipt.json'];
    assert.throws(() => ensembleCandidates(results), /sidecar authority/);
});

test('test_cm13_004_mapping_overlay_uses_api_identity', () => {
    const results = baseResults();
    results.records.push({ type: 'structure_map', key: 'candidate-a', sha256: sha('4'), payload: {
        schema_name: 'cm_structure_map', schema_version: 1, target_id: 'target-a', candidate_id: 'candidate-a',
        original_cif_sha256: sha('5'), source_format: 'mmcif', source_sha256: sha('5'), source_bytes: 20,
        normalized_pdb_sha256: sha('6'), selected_source_model: 1, altloc_policy: 'highest_occupancy', normalizer_version: 'v1',
        rows: [{ entity_instance_id: 'copy1', source_entity_id: 'protein', source_model: 1, label_asym_id: 'A', auth_asym_id: 'AUTH',
            label_seq_id: 1, auth_seq_id: 7, insertion_code: '', residue_name: 'ALA', sequence_index: 1,
            pdb_chain_id: 'A', pdb_residue_id: 1, pdb_insertion_code: '', backbone_atoms: { N: '1', CA: '2', C: '3', O: '4' },
            selected_altloc: '', model_decision: 'selected_model_1', status: 'mapped', reason: null }],
    } });
    assert.equal(candidateStructureMap(results, 'candidate-a').rows[0].auth_asym_id, 'AUTH');
    assert.equal(candidateStructureArtifact(candidate, results.artifacts).artifact_id, 'artifact-a');
});

test('test_cm13_005_independent_hypothesis_label', () => {
    assert.equal(candidateLabel(candidate), 'target-a · seed 101 · sample 1');
    const semantics = readFileSync(resolve(process.cwd(), 'src/components/conformationalMapping/conformationalMappingSemantics.ts'), 'utf8');
    assert.match(semantics, /Independent structural hypotheses/);
});

test('test_cm13_006_no_trajectory_or_thermodynamic_copy', () => {
    const root = resolve(process.cwd(), 'src/components/conformationalMapping');
    const copy = ['ConformationalMappingViewer.tsx', 'ConformationalMappingLauncher.tsx', 'conformationalMappingSemantics.ts']
        .map((name) => readFileSync(resolve(root, name), 'utf8')).join('\n');
    assert.doesNotMatch(copy, /trajectory|equilibrium population|free energy|ΔΔG|beneficial mutation/i);
});

test('test_cm13_007_missing_analysis_is_explicit', () => {
    assert.throws(() => canonicalAnalysis(baseResults()), /explicitly unavailable/);
});

test('test_cm13_008_legacy_viewer_no_regression', () => {
    const resultsViewer = readFileSync(resolve(process.cwd(), 'src/components/ResultsViewer.tsx'), 'utf8');
    assert.match(resultsViewer, /ConformationalMappingViewer/);
    assert.match(resultsViewer, /StructureViewerPane/);
});

test('state-analysis queries suppress retained scientific data after refetch errors', () => {
    const viewer = readFileSync(resolve(process.cwd(), 'src/components/conformationalMapping/ConformationalMappingViewer.tsx'), 'utf8');
    assert.match(viewer, /if \(stateAnalysisSummary\.isError\)/);
    assert.match(viewer, /if \(stateAnalysisPage\.isError\)/);
    assert.match(viewer, /page=\{stateAnalysisPage\.isError \|\| stateAnalysisPageParsed\.error \? null : stateAnalysisRows\}/);
});

test('canonical landscape display requires exact 20 API slots', () => {
    const provenance = {
        raw_csv_sha256: sha('1'),
        checkpoint_sha256: sha('2'),
        tool_sha256: sha('3'),
        threshold_policy_sha256: sha('4'),
    };
    const rows = CANONICAL_AMINO_ACIDS.map((mutation_aa): CmLegacyLandscapeRow => ({
        candidate_id: 'candidate-a', entity_instance_id: 'copy1', auth_asym_id: 'AUTH', auth_seq_id: '7', insertion_code: '',
        sequence_index: 1, wt: 'A', mutation_aa, score: 0, class: 'neutral', scoreable: true, status: 'ok', reason: null,
        provenance,
    }));
    assert.equal(groupLegacyExact20Landscape(rows, 'candidate-a').length, 1);
    const boundaryNeutral = rows.map((row, idx) => idx === 0 ? { ...row, score: 0.55, class: 'neutral' as const } : row);
    assert.equal(groupLegacyExact20Landscape(boundaryNeutral, 'candidate-a').length, 1);
    const boundaryMinimal = rows.map((row, idx) => idx === 0 ? { ...row, score: 0.56, class: 'minimally_frustrated' as const } : row);
    assert.equal(groupLegacyExact20Landscape(boundaryMinimal, 'candidate-a').length, 1);
    const badBoundary = rows.map((row, idx) => idx === 0 ? { ...row, score: 0.56, class: 'neutral' as const } : row);
    assert.throws(() => groupLegacyExact20Landscape(badBoundary, 'candidate-a'), /landscape slot/i);
    assert.throws(() => groupLegacyExact20Landscape(rows.slice(1), 'candidate-a'), /exact-20/);
    for (const [field, value] of [
        ['candidate_id', 'candidate-b'],
        ['auth_asym_id', 'OTHER'],
        ['auth_seq_id', '8'],
        ['insertion_code', 'A'],
        ['wt', 'G'],
    ] as const) {
        const conflicting = rows.map((row) => ({ ...row }));
        conflicting[1] = { ...conflicting[1]!, [field]: value };
        assert.throws(() => groupLegacyExact20Landscape(conflicting, 'candidate-a'), /canonical exact-20 API order|selected candidate/);
    }
    const malformedRows: CmLegacyLandscapeRow[] = [
        { ...rows[0]!, class: 'unknown' as CmLegacyLandscapeRow['class'] },
        { ...rows[0]!, unexpected: true } as CmLegacyLandscapeRow,
        { ...rows[0]!, score: 0.7, class: 'neutral' },
        { ...rows[0]!, score: Number.POSITIVE_INFINITY },
        { ...rows[0]!, status: 'missing_row', scoreable: false, score: null, class: null, reason: null },
        { ...rows[0]!, status: 'missing_row', scoreable: true, score: null, class: null, reason: 'unsupported' },
    ];
    for (const malformed of malformedRows) {
        const conflicting = rows.map((row) => ({ ...row }));
        conflicting[0] = malformed;
        assert.throws(() => groupLegacyExact20Landscape(conflicting, 'candidate-a'), /landscape slot/i);
    }
    for (const malformedProvenance of [
        {},
        { ...provenance, raw_csv_sha256: 'not-a-digest' },
        { ...provenance, unexpected: sha('5') },
        { ...provenance, container_sha256: 'not-a-digest' },
    ]) {
        const malformed = rows.map((row) => ({
            ...row,
            provenance: malformedProvenance as CmLegacyLandscapeRow['provenance'],
        }));
        assert.throws(
            () => groupLegacyExact20Landscape(malformed, 'candidate-a'),
            /provenance/i,
        );
    }
    const optionalContainer = rows.map((row) => ({
        ...row,
        provenance: { ...provenance, container_sha256: sha('5') },
    }));
    assert.equal(groupLegacyExact20Landscape(optionalContainer, 'candidate-a').length, 1);
    for (const malformedScoreable of ['true', 1, null]) {
        const malformed = rows.map((row) => ({
            ...row,
            scoreable: malformedScoreable as unknown as boolean,
        }));
        assert.throws(() => groupLegacyExact20Landscape(malformed, 'candidate-a'), /availability|scoreable/i);
    }
    const unavailable = rows.map((row) => ({
        ...row,
        score: null,
        class: null,
        scoreable: 0 as unknown as boolean,
        status: 'missing_row' as const,
        reason: 'missing',
    }));
    assert.throws(() => groupLegacyExact20Landscape(unavailable, 'candidate-a'), /missingness|scoreable/i);
    const mixedProvenance = rows.map((row) => ({ ...row }));
    mixedProvenance[1] = {
        ...mixedProvenance[1]!,
        provenance: { source: 'foreign' } as unknown as CmLegacyLandscapeRow['provenance'],
    };
    assert.throws(
        () => groupLegacyExact20Landscape(mixedProvenance, 'candidate-a'),
        /provenance/i,
    );
    assert.throws(
        () => groupLegacyExact20Landscape([...rows, ...rows], 'candidate-a'),
        /repeats one residue identity/i,
    );
});


test('optional frustratometer summary and request requiredness parse skipped, partial, complete, and fail closed on invalid records', () => {
    const legacy = baseResults();
    assert.equal(canonicalFrustratometerSummary(legacy), null);
    assert.equal(canonicalRequestFrustratometerRequiredness(legacy), null);
    assert.equal(isFrustratometerSkipped(legacy), false);
    assert.throws(() => optionalCanonicalAnalysis(legacy), /explicitly unavailable/);

    const skippedViaSummary = baseResults();
    skippedViaSummary.records.push({
        type: 'frustratometer_summary',
        key: 'cm_frustratometer_summary_v1',
        sha256: sha('9'),
        payload: {
            schema_name: 'cm_frustratometer_summary',
            schema_version: 1,
            requiredness: 'disabled',
            status: 'skipped',
            total_candidates: 1,
            selected_candidate_ids: [],
            scored_candidate_ids: [],
            skipped_candidate_ids: ['candidate-a'],
            max_candidates: null,
            selection_mode: 'all',
            exclude_physicality_rejected: false,
        },
    });
    const parsedSkipped = canonicalFrustratometerSummary(skippedViaSummary);
    assert.equal(parsedSkipped?.status, 'skipped');
    assert.deepEqual(parsedSkipped?.skipped_candidate_ids, ['candidate-a']);
    assert.equal(isFrustratometerSkipped(skippedViaSummary, parsedSkipped), true);
    assert.equal(optionalCanonicalAnalysis(skippedViaSummary, parsedSkipped), null);

    const skippedViaRequest = baseResults();
    skippedViaRequest.records.push({
        type: 'request',
        key: 'primary',
        sha256: sha('8'),
        payload: {
            schema_name: 'cm_request',
            schema_version: 1,
            frustratometer_requiredness: 'disabled',
        },
    });
    assert.equal(canonicalRequestFrustratometerRequiredness(skippedViaRequest), 'disabled');
    assert.equal(isFrustratometerSkipped(skippedViaRequest), true);
    assert.equal(optionalCanonicalAnalysis(skippedViaRequest), null);

    const partial = baseResults();
    partial.records.push({
        type: 'frustratometer_summary',
        key: 'cm_frustratometer_summary_v1',
        sha256: sha('7'),
        payload: {
            schema_name: 'cm_frustratometer_summary',
            schema_version: 1,
            requiredness: 'optional',
            status: 'partial',
            total_candidates: 4,
            selected_candidate_ids: ['candidate-a', 'candidate-c'],
            scored_candidate_ids: ['candidate-a', 'candidate-c'],
            skipped_candidate_ids: ['candidate-b', 'candidate-d'],
            max_candidates: 2,
            selection_mode: 'evenly_spaced',
            exclude_physicality_rejected: false,
        },
    });
    const parsedPartial = canonicalFrustratometerSummary(partial);
    assert.equal(parsedPartial?.status, 'partial');
    assert.equal(parsedPartial?.max_candidates, 2);
    assert.equal(parsedPartial?.selection_mode, 'evenly_spaced');
    assert.equal(isFrustratometerSkipped(partial, parsedPartial), false);
    assert.throws(() => optionalCanonicalAnalysis(partial, parsedPartial), /explicitly unavailable/);

    const complete = baseResults();
    complete.records.push({
        type: 'frustratometer_summary',
        key: 'cm_frustratometer_summary_v1',
        sha256: sha('6'),
        payload: {
            schema_name: 'cm_frustratometer_summary',
            schema_version: 1,
            requiredness: 'required',
            status: 'complete',
            total_candidates: 1,
            selected_candidate_ids: ['candidate-a'],
            scored_candidate_ids: ['candidate-a'],
            skipped_candidate_ids: [],
            max_candidates: null,
            selection_mode: 'all',
            exclude_physicality_rejected: false,
        },
    });
    assert.equal(canonicalFrustratometerSummary(complete)?.status, 'complete');

    const overlapping = baseResults();
    overlapping.records.push({
        type: 'frustratometer_summary',
        key: 'cm_frustratometer_summary_v1',
        sha256: sha('5'),
        payload: {
            schema_name: 'cm_frustratometer_summary',
            schema_version: 1,
            requiredness: 'optional',
            status: 'partial',
            total_candidates: 2,
            selected_candidate_ids: ['candidate-a'],
            scored_candidate_ids: ['candidate-a'],
            skipped_candidate_ids: ['candidate-a'],
            max_candidates: 1,
            selection_mode: 'first_n',
            exclude_physicality_rejected: false,
        },
    });
    assert.throws(() => canonicalFrustratometerSummary(overlapping), /overlaps/);

    const invalidRequiredness = baseResults();
    invalidRequiredness.records.push({
        type: 'request',
        key: 'primary',
        sha256: sha('4'),
        payload: { frustratometer_requiredness: 'unknown' },
    });
    assert.throws(() => canonicalRequestFrustratometerRequiredness(invalidRequiredness), /invalid/);
});


test('bioemu2_ensemble coordinates, physicality metadata, and bioemu2_mds parse strictly and fail closed on invalid records', () => {
    const bioCoord0 = { backend: 'bioemu2_ensemble', target_id: 'target-b', ordered_seed: 42, sample_index: 0 };
    const bioCoord1 = { backend: 'bioemu2_ensemble', target_id: 'target-b', ordered_seed: 42, sample_index: 1 };
    const bioCoord2 = { backend: 'bioemu2_ensemble', target_id: 'target-b', ordered_seed: 42, sample_index: 2 };
    const bioCandidates = [
        {
            candidate_id: 'bio-c0',
            backend_coordinates: bioCoord0,
            authoritative_structure_path: 'native/conformers/bio-c0.cif',
            authoritative_structure_sha256: sha('1'),
            sidecar_paths: ['native/target-b/seed_42/physicality.json'],
            physicality: { status: 'passed' as const, reason: null, mode: 'high_quality' as const, checked: true },
        },
        {
            candidate_id: 'bio-c1',
            backend_coordinates: bioCoord1,
            authoritative_structure_path: 'native/conformers/bio-c1.cif',
            authoritative_structure_sha256: sha('2'),
            sidecar_paths: [],
            physicality: { status: 'rejected' as const, reason: 'steric_clash', mode: 'high_quality' as const, checked: true },
        },
        {
            candidate_id: 'bio-c2',
            backend_coordinates: bioCoord2,
            authoritative_structure_path: 'native/conformers/bio-c2.cif',
            authoritative_structure_sha256: sha('3'),
            sidecar_paths: [],
            physicality: { status: 'not_checked' as const, reason: null, mode: 'no_filter' as const, checked: false },
        },
    ];
    const bioResults = (): CmResults => ({
        request_id: 'request-bioemu2',
        result_contract_id: 'conformational_mapping_bioemu2_v1',
        records: [{
            type: 'ensemble',
            key: 'primary',
            sha256: sha('a'),
            payload: {
                schema_name: 'cm_ensemble',
                schema_version: 1,
                request_id: 'request-bioemu2',
                request_sha256: sha('b'),
                source_snapshot_sha256: sha('c'),
                backend: 'bioemu2_ensemble',
                runtime_identity: 'bioemu2-preview',
                container_digest: `sha256:${sha('d')}`,
                checkpoint_sha256: sha('e'),
                feature_policy_sha256: sha('f'),
                expected_cardinality: 3,
                expected_coordinates: [bioCoord0, bioCoord1, bioCoord2],
                candidates: bioCandidates.map((item) => ({ ...item, physicality: { ...item.physicality } })),
                native_manifest_path: 'cm_native_artifacts_v1.json',
                native_manifest_sha256: sha('4'),
                warnings: [],
                omissions: [],
                terminal_status: 'complete',
                started_at: '2026-12-01T00:00:00Z',
                completed_at: '2026-12-01T00:01:00Z',
                resumable: true,
                resume_key: sha('5'),
            },
        }],
        artifacts: bioCandidates.map((item, idx) => ({
            artifact_id: `bio-art-${idx}`,
            candidate_id: item.candidate_id,
            role: 'authoritative_cif',
            relative_path: item.authoritative_structure_path,
            sha256: item.authoritative_structure_sha256,
            bytes: 32,
            media_type: 'chemical/x-mmcif',
            metadata: {},
        })),
    });

    const parsedCandidates = ensembleCandidates(bioResults());
    assert.equal(parsedCandidates.length, 3);
    assert.equal(candidateLabel(parsedCandidates[0]), 'target-b · seed 42 · sample 1');
    assert.equal(formatCandidatePhysicalityLabel(parsedCandidates[0].physicality), 'Physicality: Passed');
    assert.equal(formatCandidatePhysicalityLabel(parsedCandidates[1].physicality), 'Physicality: Rejected (steric_clash)');
    assert.equal(formatCandidatePhysicalityLabel(parsedCandidates[2].physicality), 'Physicality: Not checked');
    assert.equal(formatCandidatePhysicalityLabel(undefined), 'Physicality: Not checked');
    assert.equal(canonicalBioEmu2Mds(bioResults()), null);

    // Invalid BioEmu2 coordinates fail closed
    const badSeed = bioResults();
    const badSeedCoord = { ...bioCoord0, ordered_seed: 2147483648 };
    (badSeed.records[0].payload as Record<string, unknown>).expected_coordinates = [badSeedCoord, bioCoord1, bioCoord2];
    ((badSeed.records[0].payload as Record<string, unknown>).candidates as Array<Record<string, unknown>>)[0].backend_coordinates = badSeedCoord;
    assert.throws(() => ensembleCandidates(badSeed), /signed 32-bit range/);

    const badSample = bioResults();
    const badSampleCoord = { ...bioCoord0, sample_index: -1 };
    (badSample.records[0].payload as Record<string, unknown>).expected_coordinates = [badSampleCoord, bioCoord1, bioCoord2];
    ((badSample.records[0].payload as Record<string, unknown>).candidates as Array<Record<string, unknown>>)[0].backend_coordinates = badSampleCoord;
    assert.throws(() => ensembleCandidates(badSample), /BioEmu2 sample coordinate/);

    // Physicality strict parser checks
    assert.deepEqual(parseCandidatePhysicality({ status: 'passed', reason: null, mode: 'no_violations', checked: true }), {
        status: 'passed', reason: null, mode: 'no_violations', checked: true,
    });
    assert.throws(() => parseCandidatePhysicality(null), /malformed/);
    assert.throws(() => parseCandidatePhysicality({ status: 'passed', reason: null, mode: 'high_quality', checked: true, extra: 1 }), /unknown keys/);
    assert.throws(() => parseCandidatePhysicality({ status: 'unknown', reason: null, mode: 'high_quality', checked: true }), /status is invalid/);
    assert.throws(() => parseCandidatePhysicality({ status: 'rejected', reason: '   ', mode: 'high_quality', checked: true }), /reason must be null or a non-empty string/);
    assert.throws(() => parseCandidatePhysicality({ status: 'passed', reason: null, mode: 'bad_mode', checked: true }), /mode is invalid/);
    assert.throws(() => parseCandidatePhysicality({ status: 'passed', reason: null, mode: 'high_quality', checked: 'yes' }), /checked flag/);

    const malformedCandidatePhys = bioResults();
    ((malformedCandidatePhys.records[0].payload as Record<string, unknown>).candidates as Array<Record<string, unknown>>)[1].physicality = null;
    assert.throws(() => ensembleCandidates(malformedCandidatePhys), /physicality/);

    // Available bioemu2_mds record
    const withMds = bioResults();
    withMds.records.push({
        type: 'bioemu2_mds',
        key: 'cm_bioemu2_mds_v1',
        sha256: sha('6'),
        payload: {
            status: 'available',
            stats_run: { run_id: 'stats-run-123', tool_id: 'multivariate.distance_clustering' },
            candidate_ids: ['bio-c0', 'bio-c1', 'bio-c2'],
            coordinates: [
                { candidate_id: 'bio-c0', x: -0.5, y: 0.25, cluster_id: 0 },
                { candidate_id: 'bio-c1', x: 0.4, y: -0.1, cluster_id: 1 },
                { candidate_id: 'bio-c2', x: 0.1, y: -0.15, cluster_id: 1 },
            ],
            cluster_summary: { cluster_count: 2, silhouette: 0.62, medoid_candidate_ids: ['bio-c0', 'bio-c1'] },
        },
    });
    const parsedMds = canonicalBioEmu2Mds(withMds);
    assert.equal(parsedMds?.status, 'available');
    assert.equal(parsedMds?.stats_run?.run_id, 'stats-run-123');
    assert.equal(parsedMds?.coordinates.length, 3);
    assert.equal(parsedMds?.coordinates[0].cluster_id, 0);
    assert.equal(parsedMds?.cluster_summary?.cluster_count, 2);

    // Unavailable bioemu2_mds record
    const unavailableMds = bioResults();
    unavailableMds.records.push({
        type: 'bioemu2_mds',
        key: 'cm_bioemu2_mds_v1',
        sha256: sha('7'),
        payload: {
            status: 'unavailable',
            reason: 'stats_toolkit_unavailable',
            stats_run: null,
            candidate_ids: ['bio-c0', 'bio-c1', 'bio-c2'],
            coordinates: [],
        },
    });
    const parsedUnavailable = canonicalBioEmu2Mds(unavailableMds);
    assert.equal(parsedUnavailable?.status, 'unavailable');
    assert.equal(parsedUnavailable?.reason, 'stats_toolkit_unavailable');
    assert.deepEqual(parsedUnavailable?.coordinates, []);

    // Unavailable with fallback coordinates must fail closed
    const illegalFallback = bioResults();
    illegalFallback.records.push({
        type: 'bioemu2_mds',
        key: 'cm_bioemu2_mds_v1',
        sha256: sha('8'),
        payload: {
            status: 'unavailable',
            reason: 'stats_toolkit_unavailable',
            candidate_ids: ['bio-c0'],
            coordinates: [{ candidate_id: 'bio-c0', x: 0, y: 0 }],
        },
    });
    assert.throws(() => canonicalBioEmu2Mds(illegalFallback), /fallback coordinates/);

    // Non-finite coordinate fails closed
    const badCoord = bioResults();
    badCoord.records.push({
        type: 'bioemu2_mds',
        key: 'cm_bioemu2_mds_v1',
        sha256: sha('9'),
        payload: {
            status: 'available',
            candidate_ids: ['bio-c0'],
            coordinates: [{ candidate_id: 'bio-c0', x: Number.NaN, y: 0 }],
        },
    });
    assert.throws(() => canonicalBioEmu2Mds(badCoord), /finite numbers/);

    // Invalid stats_run without run_id fails closed
    const badStatsRun = bioResults();
    badStatsRun.records.push({
        type: 'bioemu2_mds',
        key: 'cm_bioemu2_mds_v1',
        sha256: sha('0'),
        payload: {
            status: 'available',
            stats_run: { tool_id: 'multivariate.distance_clustering' },
            candidate_ids: [],
            coordinates: [],
        },
    });
    assert.throws(() => canonicalBioEmu2Mds(badStatsRun), /run_id/);
});


test('bioemu2_ensemble propagation coordinates (endpoints and rollout), ensemble metadata, and candidateLabel parse strictly and fail closed', () => {
    const x0ShaA = sha('a');
    const x0ShaB = sha('b');
    const x0Sources = [
        {
            x0_index: 0,
            source_id: 'cm_src_x0_prior',
            content_sha256: x0ShaA,
            x0_candidate_id: 'cm_be2_prior_cand_1',
            x0_source_request_id: 'req-eq-prior',
            label: 'Prior equilibrium state',
        },
        {
            x0_index: 1,
            source_id: 'cm_src_x0_upload',
            content_sha256: x0ShaB,
            x0_candidate_id: null,
            x0_source_request_id: null,
            label: 'Uploaded holo mmCIF',
        },
    ];
    const makePropCoord = (overrides: Record<string, unknown> = {}) => ({
        backend: 'bioemu2_ensemble',
        target_id: 'target-b',
        ordered_seed: 42,
        sample_index: 0,
        sampling_kind: 'propagation',
        propagation_mode: 'endpoints',
        x0_index: 0,
        x0_source_sha256: x0ShaA,
        x0_candidate_id: 'cm_be2_prior_cand_1',
        lag_time_ns: 10,
        step_index: 1,
        time_ns: 10,
        ...overrides,
    });
    const makeResults = (
        coords: Array<Record<string, unknown>>,
        extraEnsemble: Record<string, unknown> = {},
    ): CmResults => ({
        request_id: 'request-prop',
        result_contract_id: 'conformational_mapping_bioemu2_v1',
        records: [{
            type: 'ensemble',
            key: 'primary',
            sha256: sha('3'),
            payload: {
                ...ensemble,
                request_id: 'request-prop',
                backend: 'bioemu2_ensemble',
                runtime_identity: 'bioemu2-preview',
                expected_cardinality: coords.length,
                expected_coordinates: coords,
                candidates: coords.map((backend_coordinates, idx) => ({
                    candidate_id: `prop-c${idx}`,
                    backend_coordinates,
                    authoritative_structure_path: `native/target-b/cand_${idx}.cif`,
                    authoritative_structure_sha256: sha(String((idx % 9) + 1)),
                    sidecar_paths: [],
                })),
                ...extraEnsemble,
            },
        }],
        artifacts: coords.map((_, idx) => ({
            artifact_id: `art-prop-${idx}`,
            candidate_id: `prop-c${idx}`,
            role: 'authoritative_cif',
            relative_path: `native/target-b/cand_${idx}.cif`,
            sha256: sha(String((idx % 9) + 1)),
            bytes: 32,
            media_type: 'chemical/x-mmcif',
            metadata: {},
        })),
    });

    // Equilibrium BioEmu2 stays unchanged
    const eqEnsemble = canonicalEnsemble(makeResults([
        { backend: 'bioemu2_ensemble', target_id: 'target-b', ordered_seed: 42, sample_index: 0 },
    ]));
    assert.equal(isBioEmu2PropagationEnsemble(eqEnsemble), false);
    assert.equal(candidateLabel(eqEnsemble.candidates[0]), 'target-b · seed 42 · sample 1');

    // Endpoints propagation
    const endpointsRes = makeResults(
        [
            makePropCoord({ x0_index: 0, x0_source_sha256: x0ShaA, x0_candidate_id: 'cm_be2_prior_cand_1', lag_time_ns: 10, step_index: 1, time_ns: 10 }),
            makePropCoord({ x0_index: 1, x0_source_sha256: x0ShaB, x0_candidate_id: null, sample_index: 1, lag_time_ns: 10, step_index: 1, time_ns: 10 }),
        ],
        {
            sampling_kind: 'propagation',
            propagation: { propagation_mode: 'endpoints', lag_time_ns: 10, rollout_steps: 1, x0_sources: x0Sources },
        },
    );
    const parsedEndpoints = canonicalEnsemble(endpointsRes);
    assert.equal(isBioEmu2PropagationEnsemble(parsedEndpoints), true);
    assert.equal(candidateLabel(parsedEndpoints.candidates[0]), 'target-b · x0 #1 · seed 42 · sample 1 · t=10 ns');
    assert.equal(candidateLabel(parsedEndpoints.candidates[1]), 'target-b · x0 #2 · seed 42 · sample 2 · t=10 ns');

    // Rollout propagation (steps 0..2)
    const rolloutRes = makeResults(
        [0, 1, 2].map((step) => makePropCoord({
            propagation_mode: 'rollout',
            lag_time_ns: 12.5,
            step_index: step,
            time_ns: step * 12.5,
        })),
        {
            sampling_kind: 'propagation',
            propagation: { propagation_mode: 'rollout', lag_time_ns: 12.5, rollout_steps: 2, x0_sources: [x0Sources[0]] },
        },
    );
    const parsedRollout = canonicalEnsemble(rolloutRes);
    assert.equal(isBioEmu2PropagationEnsemble(parsedRollout), true);
    assert.equal(candidateLabel(parsedRollout.candidates[0]), 'target-b · x0 #1 · seed 42 · rollout 1 · step 0 (t=0 ns)');
    assert.equal(candidateLabel(parsedRollout.candidates[1]), 'target-b · x0 #1 · seed 42 · rollout 1 · step 1 (t=12.5 ns)');
    assert.equal(candidateLabel(parsedRollout.candidates[2]), 'target-b · x0 #1 · seed 42 · rollout 1 · step 2 (t=25 ns)');

    // Fail-closed: partially populated propagation coordinate
    assert.throws(
        () => ensembleCandidates(makeResults([{
            backend: 'bioemu2_ensemble', target_id: 'target-b', ordered_seed: 42, sample_index: 0,
            sampling_kind: 'propagation', lag_time_ns: 10,
        }])),
        /partially populated/,
    );
    // Fail-closed: unknown coordinate key
    assert.throws(
        () => ensembleCandidates(makeResults([makePropCoord({ extra_key: true })])),
        /unknown keys/,
    );
    // Fail-closed: invalid x0_source_sha256
    assert.throws(
        () => ensembleCandidates(makeResults([makePropCoord({ x0_source_sha256: 'not-a-sha' })])),
        /x0_source_sha256/,
    );
    // Fail-closed: invalid lag_time_ns
    assert.throws(
        () => ensembleCandidates(makeResults([makePropCoord({ lag_time_ns: 0, time_ns: 0 })])),
        /lag_time_ns/,
    );
    // Fail-closed: endpoints step_index != 1
    assert.throws(
        () => ensembleCandidates(makeResults([makePropCoord({ propagation_mode: 'endpoints', step_index: 2, time_ns: 20 })])),
        /step_index must equal 1/,
    );
    // Fail-closed: mismatched time_ns vs step_index * lag_time_ns
    assert.throws(
        () => ensembleCandidates(makeResults([makePropCoord({ propagation_mode: 'rollout', lag_time_ns: 10, step_index: 2, time_ns: 15 })])),
        /time_ns/,
    );
    // Fail-closed: mixed equilibrium and propagation coordinates
    assert.throws(
        () => ensembleCandidates(makeResults([
            { backend: 'bioemu2_ensemble', target_id: 'target-b', ordered_seed: 42, sample_index: 0 },
            makePropCoord({ sample_index: 1 }),
        ])),
        /cannot mix equilibrium and propagation/,
    );
    // Fail-closed: x0 provenance mismatch between coordinate and ensemble x0_sources
    assert.throws(
        () => canonicalEnsemble(makeResults(
            [makePropCoord({ x0_index: 0, x0_source_sha256: x0ShaB })],
            {
                sampling_kind: 'propagation',
                propagation: { propagation_mode: 'endpoints', lag_time_ns: 10, rollout_steps: 1, x0_sources: [x0Sources[0]] },
            },
        )),
        /x0 provenance/,
    );
    // Fail-closed: raw host absolute path in x0_sources staged_path
    assert.throws(
        () => canonicalEnsemble(makeResults(
            [makePropCoord()],
            {
                sampling_kind: 'propagation',
                propagation: {
                    propagation_mode: 'endpoints',
                    lag_time_ns: 10,
                    rollout_steps: 1,
                    x0_sources: [{ ...x0Sources[0], staged_path: '/etc/passwd' }],
                },
            },
        )),
        /staged_path/,
    );
});

test('canonicalBioEmu2Convergence parses available, insufficient_frames, unavailable, not_computed, failed and rejects fake fallback stats', () => {
    const x0Sha = sha('a');
    const baseRolloutResults = (): CmResults => ({
        request_id: 'request-conv',
        result_contract_id: 'conformational_mapping_bioemu2_v1',
        records: [{
            type: 'ensemble',
            key: 'primary',
            sha256: sha('3'),
            payload: {
                ...ensemble,
                request_id: 'request-conv',
                backend: 'bioemu2_ensemble',
                runtime_identity: 'bioemu2-preview',
                expected_cardinality: 1,
                expected_coordinates: [{
                    backend: 'bioemu2_ensemble', target_id: 'target-b', ordered_seed: 42, sample_index: 0,
                    sampling_kind: 'propagation', propagation_mode: 'rollout', x0_index: 0,
                    x0_source_sha256: x0Sha, x0_candidate_id: null, lag_time_ns: 10, step_index: 0, time_ns: 0,
                }],
                candidates: [{
                    candidate_id: 'conv-c0',
                    backend_coordinates: {
                        backend: 'bioemu2_ensemble', target_id: 'target-b', ordered_seed: 42, sample_index: 0,
                        sampling_kind: 'propagation', propagation_mode: 'rollout', x0_index: 0,
                        x0_source_sha256: x0Sha, x0_candidate_id: null, lag_time_ns: 10, step_index: 0, time_ns: 0,
                    },
                    authoritative_structure_path: 'native/target-b/c0.cif',
                    authoritative_structure_sha256: sha('1'),
                    sidecar_paths: [],
                }],
            },
        }],
        artifacts: [{
            artifact_id: 'art-conv-0',
            candidate_id: 'conv-c0',
            role: 'authoritative_cif',
            relative_path: 'native/target-b/c0.cif',
            sha256: sha('1'),
            bytes: 32,
            media_type: 'chemical/x-mmcif',
            metadata: {},
        }],
    });

    // Absent returns null
    assert.equal(canonicalBioEmu2Convergence(baseRolloutResults()), null);

    const withConvergence = (payload: Record<string, unknown>): CmResults => {
        const res = baseRolloutResults();
        res.records.push({
            type: 'bioemu2_convergence',
            key: 'cm_bioemu2_convergence_v1',
            sha256: sha('7'),
            payload,
        });
        return res;
    };

    // Valid available convergence record
    const parsedAvail = canonicalBioEmu2Convergence(withConvergence({
        schema_name: 'cm_bioemu2_convergence',
        schema_version: 1,
        status: 'available',
        reason: null,
        minimum_frames: 12,
        lag_time_ns: 10.0,
        stats_backend: 'stats_toolkit',
        stats_tool_id: 'timeseries.convergence_diagnostics',
        stats_method_version: '1.0.0',
        stats_run: { run_id: 'stats-conv-1', tool_id: 'timeseries.convergence_diagnostics' },
        stats_runs: [{ run_id: 'stats-conv-1', tool_id: 'timeseries.convergence_diagnostics' }],
        analysis_run_id: 'ar-conv-1',
        rollouts: [
            {
                rollout_id: 'x0_s42_r0',
                target_id: 'target-b',
                x0_index: 0,
                x0_source_sha256: x0Sha,
                x0_candidate_id: 'cm_be2_prior_1',
                ordered_seed: 42,
                sample_index: 0,
                n_frames: 13,
                status: 'available',
                reason: null,
                stats_run: { run_id: 'stats-conv-1' },
                autocorrelation_time: 1.5,
                effective_sample_size: 8.2,
                block_sem: 0.14,
                converged: true,
                diagnostics: { method: 'block_averaging' },
            },
        ],
        errors: [],
    }));
    assert.ok(parsedAvail);
    assert.equal(parsedAvail.status, 'available');
    assert.equal(parsedAvail.rollouts[0].autocorrelation_time, 1.5);
    assert.equal(parsedAvail.rollouts[0].effective_sample_size, 8.2);
    assert.equal(parsedAvail.rollouts[0].block_sem, 0.14);
    assert.equal(parsedAvail.rollouts[0].converged, true);

    // Valid insufficient_frames record
    const parsedInsufficient = canonicalBioEmu2Convergence(withConvergence({
        schema_name: 'cm_bioemu2_convergence',
        schema_version: 1,
        status: 'unavailable',
        reason: 'insufficient_frames',
        minimum_frames: 12,
        lag_time_ns: 10.0,
        stats_backend: 'stats_toolkit',
        stats_tool_id: 'timeseries.convergence_diagnostics',
        stats_run: null,
        stats_runs: [],
        analysis_run_id: null,
        rollouts: [
            {
                rollout_id: 'x0_s42_r0',
                target_id: 'target-b',
                x0_index: 0,
                x0_source_sha256: x0Sha,
                x0_candidate_id: null,
                ordered_seed: 42,
                sample_index: 0,
                n_frames: 5,
                status: 'insufficient_frames',
                reason: 'insufficient_frames',
                stats_run: null,
                autocorrelation_time: null,
                effective_sample_size: null,
                block_sem: null,
                converged: null,
                diagnostics: null,
            },
        ],
        errors: [],
    }));
    assert.ok(parsedInsufficient);
    assert.equal(parsedInsufficient.reason, 'insufficient_frames');
    assert.equal(parsedInsufficient.rollouts[0].n_frames, 5);

    // Valid unavailable Stats Toolkit record
    const parsedUnavailable = canonicalBioEmu2Convergence(withConvergence({
        schema_name: 'cm_bioemu2_convergence',
        schema_version: 1,
        status: 'unavailable',
        reason: 'stats_toolkit_unavailable',
        minimum_frames: 12,
        lag_time_ns: 10.0,
        stats_backend: 'stats_toolkit',
        stats_tool_id: 'timeseries.convergence_diagnostics',
        stats_run: null,
        stats_runs: [],
        analysis_run_id: null,
        rollouts: [],
        errors: [],
    }));
    assert.ok(parsedUnavailable);
    assert.equal(parsedUnavailable.status, 'unavailable');
    assert.equal(parsedUnavailable.reason, 'stats_toolkit_unavailable');

    // Fail-closed: unavailable record sneaking in fake fallback stats
    assert.throws(
        () => canonicalBioEmu2Convergence(withConvergence({
            schema_name: 'cm_bioemu2_convergence',
            schema_version: 1,
            status: 'unavailable',
            reason: 'stats_toolkit_unavailable',
            minimum_frames: 12,
            lag_time_ns: 10.0,
            stats_backend: 'stats_toolkit',
            stats_tool_id: 'timeseries.convergence_diagnostics',
            stats_run: null,
            stats_runs: [],
            analysis_run_id: null,
            rollouts: [
                {
                    rollout_id: 'x0_s42_r0',
                    target_id: 'target-b',
                    x0_index: 0,
                    x0_source_sha256: x0Sha,
                    x0_candidate_id: null,
                    ordered_seed: 42,
                    sample_index: 0,
                    n_frames: 13,
                    status: 'failed',
                    reason: 'stats_toolkit_unavailable',
                    stats_run: null,
                    autocorrelation_time: 1.5,
                    effective_sample_size: null,
                    block_sem: null,
                    converged: null,
                    diagnostics: null,
                },
            ],
            errors: [],
        })),
        /fallback stats/,
    );

    // Fail-closed: available rollout with fewer frames than minimum_frames
    assert.throws(
        () => canonicalBioEmu2Convergence(withConvergence({
            schema_name: 'cm_bioemu2_convergence',
            schema_version: 1,
            status: 'available',
            reason: null,
            minimum_frames: 12,
            lag_time_ns: 10.0,
            stats_backend: 'stats_toolkit',
            stats_tool_id: 'timeseries.convergence_diagnostics',
            stats_run: { run_id: 'stats-conv-1' },
            stats_runs: [{ run_id: 'stats-conv-1' }],
            analysis_run_id: null,
            rollouts: [
                {
                    rollout_id: 'x0_s42_r0',
                    target_id: 'target-b',
                    x0_index: 0,
                    x0_source_sha256: x0Sha,
                    x0_candidate_id: null,
                    ordered_seed: 42,
                    sample_index: 0,
                    n_frames: 8,
                    status: 'available',
                    reason: null,
                    stats_run: { run_id: 'stats-conv-1' },
                    autocorrelation_time: 1.1,
                    effective_sample_size: 6.0,
                    block_sem: 0.2,
                    converged: false,
                    diagnostics: null,
                },
            ],
            errors: [],
        })),
        /fewer frames/,
    );

    // Fail-closed: available rollout without Stats Toolkit run identity
    assert.throws(
        () => canonicalBioEmu2Convergence(withConvergence({
            schema_name: 'cm_bioemu2_convergence',
            schema_version: 1,
            status: 'available',
            reason: null,
            minimum_frames: 12,
            lag_time_ns: 10.0,
            stats_backend: 'stats_toolkit',
            stats_tool_id: 'timeseries.convergence_diagnostics',
            stats_run: null,
            stats_runs: [],
            analysis_run_id: null,
            rollouts: [
                {
                    rollout_id: 'x0_s42_r0',
                    target_id: 'target-b',
                    x0_index: 0,
                    x0_source_sha256: x0Sha,
                    x0_candidate_id: null,
                    ordered_seed: 42,
                    sample_index: 0,
                    n_frames: 13,
                    status: 'available',
                    reason: null,
                    stats_run: null,
                    autocorrelation_time: 1.1,
                    effective_sample_size: 6.0,
                    block_sem: 0.2,
                    converged: true,
                    diagnostics: null,
                },
            ],
            errors: [],
        })),
        /Stats Toolkit run identity/,
    );

    // Fail-closed: non-finite metric
    assert.throws(
        () => canonicalBioEmu2Convergence(withConvergence({
            schema_name: 'cm_bioemu2_convergence',
            schema_version: 1,
            status: 'available',
            reason: null,
            minimum_frames: 12,
            lag_time_ns: 10.0,
            stats_backend: 'stats_toolkit',
            stats_tool_id: 'timeseries.convergence_diagnostics',
            stats_run: { run_id: 'stats-conv-1' },
            stats_runs: [{ run_id: 'stats-conv-1' }],
            analysis_run_id: null,
            rollouts: [
                {
                    rollout_id: 'x0_s42_r0',
                    target_id: 'target-b',
                    x0_index: 0,
                    x0_source_sha256: x0Sha,
                    x0_candidate_id: null,
                    ordered_seed: 42,
                    sample_index: 0,
                    n_frames: 13,
                    status: 'available',
                    reason: null,
                    stats_run: { run_id: 'stats-conv-1' },
                    autocorrelation_time: 1.1,
                    effective_sample_size: 6.0,
                    block_sem: Number.NaN,
                    converged: true,
                    diagnostics: null,
                },
            ],
            errors: [],
        })),
        /finite number/,
    );
});
