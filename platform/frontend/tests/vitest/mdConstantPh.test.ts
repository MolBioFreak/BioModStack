import { describe, expect, it } from 'vitest';

import {
    parseMDAnalysisReportSet,
    type MDCphmdReplicaReport,
    type MDCphmdTitrationReport,
} from '../../src/lib/api/md';
import {
    DEFAULT_MOLECULAR_DYNAMICS_FORM,
    applyMolecularDynamicsProfileDefaults,
    buildMolecularDynamicsLaunchIntent,
    formatTitrationPhLadder,
    hydrateMolecularDynamicsForm,
    hydrateMolecularDynamicsNative,
    isConstantPhChemistryProfile,
    molecularDynamicsRequestedSettings,
    parseTitrationPhLadder,
    serializeMolecularDynamicsNativeDraft,
    validateMolecularDynamicsForm,
    type MolecularDynamicsChemistryProfile,
    type MolecularDynamicsNativeDraft,
} from '../../src/components/molecularDynamicsUiState';

const SHA_A = 'a'.repeat(64);
const SHA_B = 'b'.repeat(64);
const SHA_C = 'c'.repeat(64);

function makeProfile(id: string, displayName: string): MolecularDynamicsChemistryProfile {
    const isCphmd = id.startsWith('cphmd_');
    return {
        schema: 'bms.md.chemistry-profile.v1',
        id,
        version: '1.0.0',
        profile_sha256: SHA_B,
        display_name: displayName,
        family: id.includes('charmm') ? 'charmm' : 'amber',
        assurance: 'curated_profile',
        legacy: false,
        automatic_preparation: true,
        inventory_class: 'selectable',
        availability_explanation: 'Ready',
        supported_engines: ['gromacs'],
        v1_preparation: {
            force_field: isCphmd ? 'charmm36m' : 'ff19SB',
            water_model: isCphmd ? 'tip3p' : 'opc',
        },
        launch_constraints: {
            input_mode: 'structure',
            replicas: 4,
            engine: 'gromacs',
            force_field: isCphmd ? 'charmm36m' : 'ff19SB',
            water_model: isCphmd ? 'tip3p' : 'opc',
            timestep_fs: 2,
            temperature_k: 300,
            pressure_bar: 1,
            salt_molar: 0.15,
            padding_nm: 1.0,
            max_production_steps: 5_000_000,
            max_minimization_steps: 500_000,
            max_nvt_steps: 500_000,
            max_npt_steps: 500_000,
        },
        scientific_validation: {
            validated: true,
            lane: 'md',
            version: '1.0',
            scope: {
                launch_scope: isCphmd ? 'constant_ph_protein' : 'protein',
                system_classes: ['protein'],
            },
        },
        states: {
            installed: true,
            runtime_validated: true,
            scientifically_validated: true,
            operator_enabled: true,
            asset_probe_success: true,
            selectable: true,
        },
        explicit_exclusions: [],
        runtime_identity: {
            runtime_id: isCphmd ? 'gromacs-constantph-phbuilder' : 'gromacs-2026.2',
            runtime_version: isCphmd ? '2021-cphmd-phbuilder-1.5' : '2026.2',
            sif_sha256: SHA_C,
        },
    };
}

function makeBaseReportSet(overrides: Record<string, unknown> = {}) {
    return {
        schema: 'bms.md.analysis-report-set.v1',
        job_id: '11111111-1111-4111-8111-111111111111',
        status: 'completed',
        bounded: true,
        replica_states: [{ replica: 0, status: 'completed' }],
        reports: [
            {
                schema: 'bms.md.analysis.v1',
                status: 'completed',
                replica: 0,
                inputs: { manifest_sha256: SHA_A },
            },
        ],
        ensemble: {
            statistical_unit: 'replica',
            frame_pooling: false,
            completed_replicas: 1,
            mean_of_replica_mean_rmsd_angstrom: 1.2,
            sample_stdev_of_replica_mean_rmsd_angstrom: null,
            mean_of_replica_final_rmsd_angstrom: 1.3,
            sample_stdev_of_replica_final_rmsd_angstrom: null,
        },
        evidence: {
            status: 'insufficient_evidence',
            reason: 'Single replica',
            frames_are_independent_replicates: false,
        },
        retry: { eligible: false, active: false, reason: 'Completed' },
        ...overrides,
    };
}

const SAMPLE_CPHMD_REPLICA: MDCphmdReplicaReport = {
    schema: 'bms.md.cphmd-analysis.v1',
    backend: 'phbuilder',
    ph: 6.0,
    cutoff_deprotonated: 0.2,
    cutoff_protonated: 0.8,
    discard_fraction: 0.1,
    sites: [
        {
            site_index: 0,
            label: 'A:HIS15',
            resname: 'HIS',
            resid: 15,
            chain: 'A',
            sample_count: 500,
            protonated_count: 310,
            deprotonated_count: 150,
            unphysical_count: 40,
            protonated_fraction: 0.674,
            deprotonated_fraction: 0.326,
            unphysical_fraction: 0.08,
            transition_count: 18,
            mean_lambda: 0.64,
            block_sem: 0.03,
            tautomer_hse_fraction: 0.61,
            tautomer_hsd_fraction: 0.39,
            points: [
                { time_ps: 10.0, lambda_p: 0.92 },
                { time_ps: 20.0, lambda_p: 0.12 },
            ],
        },
        {
            site_index: 1,
            label: 'A:GLU35',
            resname: 'GLU',
            resid: 35,
            chain: 'A',
            sample_count: 500,
            protonated_count: 25,
            deprotonated_count: 455,
            unphysical_count: 20,
            protonated_fraction: 0.052,
            deprotonated_fraction: 0.948,
            unphysical_fraction: 0.04,
            transition_count: 6,
            mean_lambda: 0.09,
            block_sem: 0.01,
            tautomer_hse_fraction: null,
            tautomer_hsd_fraction: null,
        },
    ],
};

const SAMPLE_CPHMD_TITRATION: MDCphmdTitrationReport = {
    schema: 'bms.md.cphmd-titration.v1',
    status: 'completed',
    backend: 'phbuilder',
    ph_values: [4.0, 5.0, 6.0, 7.0],
    sites: [
        {
            site_index: 0,
            label: 'A:HIS15',
            resname: 'HIS',
            resid: 15,
            chain: 'A',
            pka: 6.32,
            pka_stderr: 0.11,
            hill_n: 0.94,
            hill_n_stderr: 0.07,
            pka_fixed_hill: 6.3,
            pka_fixed_hill_stderr: 0.09,
            r_squared: 0.992,
            fit_status: 'fitted',
            points: [
                { ph: 4.0, protonated_fraction: 0.99, sem: 0.01, n_replicates: 1 },
                { ph: 5.0, protonated_fraction: 0.94, sem: 0.02, n_replicates: 1 },
                { ph: 6.0, protonated_fraction: 0.67, sem: 0.03, n_replicates: 1 },
                { ph: 7.0, protonated_fraction: 0.19, sem: 0.02, n_replicates: 1 },
            ],
        },
    ],
};

describe('parseMDAnalysisReportSet constant-pH support', () => {
    it('preserves standard report sets without constant_ph or cphmd_titration', () => {
        const parsed = parseMDAnalysisReportSet(makeBaseReportSet());
        expect(parsed.cphmd_titration).toBeUndefined();
        expect(parsed.reports[0].constant_ph).toBeUndefined();
    });

    it('validates and preserves replica constant_ph and top-level cphmd_titration', () => {
        const raw = makeBaseReportSet({
            reports: [
                {
                    schema: 'bms.md.analysis.v1',
                    status: 'completed',
                    replica: 0,
                    window_id: 'ph_6.0',
                    inputs: { manifest_sha256: SHA_A },
                    constant_ph: SAMPLE_CPHMD_REPLICA,
                },
            ],
            cphmd_titration: SAMPLE_CPHMD_TITRATION,
        });

        const parsed = parseMDAnalysisReportSet(raw);
        expect(parsed.reports[0].constant_ph).toEqual(SAMPLE_CPHMD_REPLICA);
        expect(parsed.cphmd_titration).toEqual(SAMPLE_CPHMD_TITRATION);
    });

    it('accepts FMM constant_ph and insufficient_windows titration with null fields', () => {
        const fmmReplica: MDCphmdReplicaReport = {
            schema: 'bms.md.cphmd-analysis.v1',
            backend: 'fmm',
            ph: 7.0,
            sites: [
                {
                    site_index: 0,
                    label: 'A:ASP52',
                    resname: 'ASP',
                    resid: null,
                    chain: 'A',
                    sample_count: 100,
                    protonated_count: 0,
                    deprotonated_count: 100,
                    unphysical_count: 0,
                    protonated_fraction: null,
                    deprotonated_fraction: null,
                    unphysical_fraction: 0,
                    transition_count: 0,
                    mean_lambda: null,
                    block_sem: null,
                },
            ],
        };
        const incompleteTitration: MDCphmdTitrationReport = {
            schema: 'bms.md.cphmd-titration.v1',
            status: 'insufficient_windows',
            backend: null,
            ph_values: [7.0],
            sites: [
                {
                    site_index: 0,
                    label: 'A:ASP52',
                    resname: 'ASP',
                    resid: null,
                    chain: 'A',
                    pka: null,
                    pka_stderr: null,
                    hill_n: null,
                    hill_n_stderr: null,
                    pka_fixed_hill: null,
                    pka_fixed_hill_stderr: null,
                    r_squared: null,
                    fit_status: 'insufficient_points',
                    points: [{ ph: 7.0, protonated_fraction: 0.02, sem: null, n_replicates: 1 }],
                },
            ],
        };

        const parsed = parseMDAnalysisReportSet(
            makeBaseReportSet({
                reports: [
                    {
                        schema: 'bms.md.analysis.v1',
                        status: 'completed',
                        replica: 0,
                        inputs: { manifest_sha256: SHA_A },
                        constant_ph: fmmReplica,
                    },
                ],
                cphmd_titration: incompleteTitration,
            }),
        );
        expect(parsed.reports[0].constant_ph?.backend).toBe('fmm');
        expect(parsed.cphmd_titration?.status).toBe('insufficient_windows');
        expect(parsed.cphmd_titration?.backend).toBeNull();
    });

    it('rejects malformed constant_ph or cphmd_titration payloads', () => {
        expect(() =>
            parseMDAnalysisReportSet(
                makeBaseReportSet({
                    reports: [
                        {
                            schema: 'bms.md.analysis.v1',
                            status: 'completed',
                            replica: 0,
                            inputs: { manifest_sha256: SHA_A },
                            constant_ph: { ...SAMPLE_CPHMD_REPLICA, backend: 'invalid' },
                        },
                    ],
                }),
            ),
        ).toThrow();

        expect(() =>
            parseMDAnalysisReportSet(
                makeBaseReportSet({
                    reports: [
                        {
                            schema: 'bms.md.analysis.v1',
                            status: 'completed',
                            replica: 0,
                            inputs: { manifest_sha256: SHA_A },
                            constant_ph: { ...SAMPLE_CPHMD_REPLICA, ph: 15.0 },
                        },
                    ],
                }),
            ),
        ).toThrow();

        expect(() =>
            parseMDAnalysisReportSet(
                makeBaseReportSet({
                    cphmd_titration: { ...SAMPLE_CPHMD_TITRATION, schema: 'wrong.schema' },
                }),
            ),
        ).toThrow();

        expect(() =>
            parseMDAnalysisReportSet(
                makeBaseReportSet({
                    cphmd_titration: {
                        ...SAMPLE_CPHMD_TITRATION,
                        sites: [{ ...SAMPLE_CPHMD_TITRATION.sites[0], fit_status: 'bogus' }],
                    },
                }),
            ),
        ).toThrow();
    });
});

describe('guided and native constant-pH intent serialization/hydration', () => {
    const amberProfile = makeProfile('amber_ff19sb_opc_protein_v1', 'AMBER ff19SB + OPC');
    const cphmdProfile = makeProfile('cphmd_phbuilder_charmm36m_tip3p_v1', 'CpHMD PME CHARMM36m');
    const fmmProfile = makeProfile('cphmd_fmm_charmm36m_tip3p_v1', 'CpHMD FMM CHARMM36m');
    const source = {
        source_ref: { kind: 'managed_fixture' as const, id: '1aki-admitted-v1' },
        identity: {
            label: '1AKI',
            format: 'pdb' as const,
            size_bytes: 1024,
            sha256: SHA_A,
            pdb_id: '1AKI',
            producer_job_id: null,
            design_id: null,
        },
    };

    it('keeps default ph null on AMBER profiles and defaults ph to 7.0 on cphmd_* profiles', () => {
        expect(DEFAULT_MOLECULAR_DYNAMICS_FORM.ph).toBeNull();
        expect(isConstantPhChemistryProfile(amberProfile)).toBe(false);
        expect(isConstantPhChemistryProfile(cphmdProfile)).toBe(true);
        expect(isConstantPhChemistryProfile(fmmProfile)).toBe(true);

        const amberForm = applyMolecularDynamicsProfileDefaults(DEFAULT_MOLECULAR_DYNAMICS_FORM, amberProfile);
        expect(amberForm.ph).toBeNull();
        expect(amberForm.ph_values).toBeNull();
        const amberSettings = molecularDynamicsRequestedSettings(amberForm);
        expect('ph' in amberSettings).toBe(false);
        expect('ph_values' in amberSettings).toBe(false);

        const cphmdForm = applyMolecularDynamicsProfileDefaults(DEFAULT_MOLECULAR_DYNAMICS_FORM, cphmdProfile);
        expect(cphmdForm.ph).toBe(7.0);
        expect(molecularDynamicsRequestedSettings(cphmdForm).ph).toBe(7.0);

        const switchedBack = applyMolecularDynamicsProfileDefaults(
            { ...cphmdForm, ph: 5.5, ph_values: [4.0, 5.0, 6.0], titratable_groups: ['ASP', 'HIS'] },
            amberProfile,
        );
        expect(switchedBack.ph).toBe(5.5);
        expect(switchedBack.ph_values).toBeNull();
        expect(switchedBack.titratable_groups).toBeNull();
    });

    it('serializes static pH on AMBER and dynamic pH + ph_values on CpHMD launch intents', () => {
        const amberIntent = buildMolecularDynamicsLaunchIntent({
            form: { ...DEFAULT_MOLECULAR_DYNAMICS_FORM, ph: 6.5 },
            source,
            profile: amberProfile,
            catalogDigest: SHA_C,
        });
        expect(amberIntent.requested_settings.ph).toBe(6.5);
        expect(amberIntent.requested_settings.ph_values).toBeUndefined();

        const cphmdIntent = buildMolecularDynamicsLaunchIntent({
            form: {
                ...DEFAULT_MOLECULAR_DYNAMICS_FORM,
                ph: 7.0,
                ph_values: [4.0, 5.0, 6.0, 7.0],
                titratable_groups: ['ASP', 'GLU', 'HIS'],
            },
            source,
            profile: cphmdProfile,
            catalogDigest: SHA_C,
        });
        expect(cphmdIntent.requested_settings.ph).toBe(7.0);
        expect(cphmdIntent.requested_settings.ph_values).toEqual([4.0, 5.0, 6.0, 7.0]);
        expect(cphmdIntent.requested_settings.titratable_groups).toEqual(['ASP', 'GLU', 'HIS']);
    });

    it('validates pH bounds and profile compatibility', () => {
        expect(validateMolecularDynamicsForm({ ...DEFAULT_MOLECULAR_DYNAMICS_FORM, ph: 14.5 }, amberProfile)).toContain(
            'pH must be between 0 and 14.',
        );
        expect(
            validateMolecularDynamicsForm({ ...DEFAULT_MOLECULAR_DYNAMICS_FORM, ph_values: [4.0, 7.0] }, amberProfile),
        ).toContain('Titration pH ladder is only supported for constant-pH (cphmd_*) chemistry profiles.');
        expect(
            validateMolecularDynamicsForm({ ...DEFAULT_MOLECULAR_DYNAMICS_FORM, ph: null, ph_values: null }, cphmdProfile),
        ).toContain('Target pH (0–14) or a titration pH ladder is required for constant-pH chemistry profiles.');
    });

    it('hydrates ph, ph_values, and titratable_groups from launch-intent.v1, job.v3, and md_form drafts', () => {
        const fromIntent = hydrateMolecularDynamicsForm({
            intent: {
                schema_version: 'bms.md.launch-intent.v1',
                name: 'cphmd_titration_run',
                requested_settings: {
                    ph: 6.5,
                    ph_values: [4.5, 5.5, 6.5, 7.5],
                    titratable_groups: ['HIS', 'GLU'],
                },
            },
        });
        expect(fromIntent.ph).toBe(6.5);
        expect(fromIntent.ph_values).toEqual([4.5, 5.5, 6.5, 7.5]);
        expect(fromIntent.titratable_groups).toEqual(['HIS', 'GLU']);

        const fromJobV3 = hydrateMolecularDynamicsForm({
            md_job_spec: {
                schema: 'bms.md.job.v3',
                preparation: {
                    padding_nm: 1.2,
                    salt_molar: 0.15,
                    neutralize: true,
                    constant_ph: { backend: 'fmm', ph: 7.0, titratable_groups: ['ASP', 'GLU'] },
                },
                windows: [
                    { id: 'ph_4.0', ph: 4.0 },
                    { id: 'ph_7.0', ph: 7.0 },
                ],
            },
        });
        expect(fromJobV3.ph).toBe(7.0);
        expect(fromJobV3.ph_values).toEqual([4.0, 7.0]);
        expect(fromJobV3.titratable_groups).toEqual(['ASP', 'GLU']);

        const fromDraft = hydrateMolecularDynamicsForm({
            intent: { schema_version: 'bms.md.launch-intent.v1', requested_settings: { ph: 7.0 } },
            md_form: { ph: 5.2, ph_values: [4.0, 5.0] },
        });
        expect(fromDraft.ph).toBe(5.2);
        expect(fromDraft.ph_values).toEqual([4.0, 5.0]);

        const clearedDraft = hydrateMolecularDynamicsForm({
            intent: { schema_version: 'bms.md.launch-intent.v1', requested_settings: { ph: 7.0 } },
            md_form: { ph: null, ph_values: null },
        });
        expect(clearedDraft.ph).toBeNull();
        expect(clearedDraft.ph_values).toBeNull();
    });

    it('serializes and hydrates native guided drafts with ph and ph_values', () => {
        const draft: MolecularDynamicsNativeDraft = {
            schema_version: 'bms.md.launch-intent.v2',
            name: 'native_cphmd',
            input: {
                kind: 'guided',
                padding_nm: '1.0',
                salt_molar: '0.15',
                neutralize: true,
                ph: '6.8',
                ph_values: ['4.0', '5.0', '6.0', '7.0'],
                titratable_groups: ['ASP', 'HIS'],
            },
            stages: [],
            replicas: '1',
            random_seed: '42',
            execution: { ntmpi: '1', ntomp: '8', gpu_offload: 'auto', pin: 'on' },
        };
        const serialized = serializeMolecularDynamicsNativeDraft(draft);
        expect(serialized.input.ph).toBe(6.8);
        expect(serialized.input.ph_values).toEqual([4.0, 5.0, 6.0, 7.0]);
        expect(serialized.input.titratable_groups).toEqual(['ASP', 'HIS']);

        const blankPh = serializeMolecularDynamicsNativeDraft({
            ...draft,
            input: { ...draft.input, ph: '' },
        });
        expect(blankPh.input.ph).toBeNull();

        const hydrated = hydrateMolecularDynamicsNative({
            name: 'cloned_cphmd',
            md_job_spec: {
                schema: 'bms.md.job.v3',
                input: { structure: 'input.pdb' },
                preparation: {
                    padding_nm: 1.0,
                    salt_molar: 0.15,
                    neutralize: true,
                    protonation_method: 'cphmd',
                    constant_ph: { backend: 'phbuilder', ph: 6.5, titratable_groups: ['GLU', 'HIS'] },
                },
                chemistry: {
                    profile_id: 'cphmd_phbuilder_charmm36m_tip3p_v1',
                    profile_sha256: SHA_B,
                    catalog_digest: SHA_C,
                },
                stages: [],
                windows: [
                    { id: 'ph_5.0', ph: 5.0 },
                    { id: 'ph_6.5', ph: 6.5 },
                ],
                replicas: 1,
                random_seed: 42,
                execution: { ntmpi: 1, ntomp: 8, gpu_offload: 'auto', pin: 'on' },
            },
        });
        expect(hydrated?.input.ph).toBe(6.5);
        expect(hydrated?.input.ph_values).toEqual([5.0, 6.5]);
        expect(hydrated?.input.titratable_groups).toEqual(['GLU', 'HIS']);
        expect('constant_ph' in (hydrated?.input ?? {})).toBe(false);
        expect('protonation_method' in (hydrated?.input ?? {})).toBe(false);
    });

    it('parses and formats comma-separated titration pH ladders', () => {
        expect(parseTitrationPhLadder('')).toEqual({ values: null, error: null });
        expect(parseTitrationPhLadder('4.0, 5.0, 6.0, 7.0')).toEqual({ values: [4, 5, 6, 7], error: null });
        expect(formatTitrationPhLadder([4, 5.5, 7])).toBe('4, 5.5, 7');
        expect(parseTitrationPhLadder('4.0, 15.0').error).toContain('Invalid pH value');
        expect(parseTitrationPhLadder('4.0, abc').error).toContain('Invalid pH value');
    });
});
