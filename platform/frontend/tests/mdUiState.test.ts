import test from 'node:test';
import assert from 'node:assert/strict';

import {
    applyMolecularDynamicsProfileDefaults,
    buildMolecularDynamicsLaunchIntent,
    parseMolecularDynamicsChemistryProfileInventory,
    parseNativeMdp,
    renderNativeMdp,
    resolveMolecularDynamicsCloneSource,
    serializeMolecularDynamicsNativeDraft,
    validateMolecularDynamicsForm,
    type MolecularDynamicsChemistryProfile,
    type MolecularDynamicsForm,
    type MolecularDynamicsNativeDraft,
} from '../src/components/molecularDynamicsUiState.ts';

function sampleForm(): MolecularDynamicsForm {
    return {
        jobName: 'lysozyme-amber19sb',
        replicas: 3,
        productionNs: 10,
        randomSeed: 20261128,
        paddingNm: 1.0,
        saltMolar: 0.15,
        temperatureK: 300,
        pressureBar: 1.0,
        minimizationSteps: 50000,
        nvtPs: 100,
        nptPs: 100,
        timestepFs: 2.0,
        trajectoryIntervalPs: 10,
        energyIntervalPs: 2,
        checkpointIntervalMinutes: 15,
        ntomp: 8,
        neutralize: true,
    };
}

function sampleProfile(): MolecularDynamicsChemistryProfile {
    return {
        schema: 'bms.md.chemistry-profile.v1',
        id: 'amber_ff19sb_opc_protein_v1',
        profile_sha256: 'a'.repeat(64),
        display_name: 'AMBER19SB + OPC (Protein)',
        description: 'Native GROMACS 2026.2 AMBER19SB + OPC',
        automatic_preparation: true,
        supported_engines: ['gromacs'],
        launch_constraints: {
            replicas: 8,
            engine: 'gromacs',
            padding_nm: 1.0,
            salt_molar: 0.15,
            timestep_fs: 2.0,
            temperature_k: 300,
            pressure_bar: 1.0,
            max_production_steps: 50_000_000,
            max_minimization_steps: 50000,
            max_nvt_steps: 250000,
            max_npt_steps: 250000,
        },
        states: { selectable: true },
        scientific_validation: {
            validated: true,
            lane: 'gromacs_2026_native_v2',
            version: '2.0.0',
            scope: { launch_scope: 'protein' },
        },
        reasons: [],
    };
}

test('validateMolecularDynamicsForm accepts custom scientific bounds and rejects out-of-range inputs', () => {
    const profile = sampleProfile();
    const ok = validateMolecularDynamicsForm({
        ...sampleForm(),
        replicas: 4,
        temperatureK: 310,
        pressureBar: 1.0,
        paddingNm: 1.2,
        saltMolar: 0.1,
    }, profile);
    assert.deepEqual(ok, []);

    const overCap = validateMolecularDynamicsForm({ ...sampleForm(), replicas: 9 }, profile);
    assert.ok(overCap.some((m) => m.includes('exceeds') || m.includes('8')));

    const badDt = validateMolecularDynamicsForm({ ...sampleForm(), timestepFs: 4.0 }, profile);
    assert.ok(badDt.length > 0);
});

test('serializeMolecularDynamicsNativeDraft omits blank MDP entries and parses numeric strings', () => {
    const draft: MolecularDynamicsNativeDraft = {
        schema_version: 'bms.md.launch-intent.v2',
        name: 'native-run',
        input: { kind: 'prepared', coordinates: 'sys.gro', topology: 'sys.top' },
        replicas: '3',
        random_seed: '42',
        stages: [{ name: 'prod', mdp: { integrator: 'md', nsteps: 1000, define: '', 'ref-t': '   ' } }],
    };
    const serialized = serializeMolecularDynamicsNativeDraft(draft);
    assert.equal(serialized.replicas, 3);
    assert.equal(serialized.random_seed, 42);
    assert.deepEqual(serialized.stages?.[0].mdp, { integrator: 'md', nsteps: 1000 });
});

test('parseNativeMdp rejects empty values and renderNativeMdp omits blank values', () => {
    assert.deepEqual(parseNativeMdp('integrator = md ; comment\nnsteps = 500\n'), {
        integrator: 'md',
        nsteps: '500',
    });
    assert.throws(() => parseNativeMdp('define =\n'), /empty value/i);
    assert.equal(renderNativeMdp({ integrator: 'md', define: '', nsteps: 500 }), 'integrator = md\nnsteps = 500');
});

test('parseMolecularDynamicsChemistryProfileInventory tolerates optional constraints without structure_sha256', () => {
    const parsed = parseMolecularDynamicsChemistryProfileInventory({
        schema: 'bms.md.chemistry-profile-inventory.v1',
        catalog_digest: 'b'.repeat(64),
        profiles: [sampleProfile()],
        selectable_profile_ids: ['amber_ff19sb_opc_protein_v1'],
        count: 1,
        bounded: true,
    });
    assert.equal(parsed.profiles.length, 1);
    assert.equal(parsed.profiles[0].launch_constraints.replicas, 8);
});

test('applyMolecularDynamicsProfileDefaults and buildMolecularDynamicsLaunchIntent preserve v1 guided intent', () => {
    const profile = sampleProfile();
    const updated = applyMolecularDynamicsProfileDefaults(sampleForm(), profile);
    assert.equal(updated.temperatureK, 300);
    const intent = buildMolecularDynamicsLaunchIntent({
        form: updated,
        source: {
            source_ref: { kind: 'managed_fixture', id: '1aki-admitted-v1' },
            identity: {
                label: '1AKI.pdb',
                format: 'pdb',
                size_bytes: 1234,
                sha256: 'c'.repeat(64),
                pdb_id: '1AKI',
                producer_job_id: null,
                design_id: null,
            },
        },
        profile,
        catalogDigest: 'd'.repeat(64),
    });
    assert.equal(intent.schema_version, 'bms.md.launch-intent.v1');
    assert.equal(intent.chemistry_profile_id, profile.id);
    assert.equal(intent.requested_settings.replicas, updated.replicas);
});

test('resolveMolecularDynamicsCloneSource reopens prior job input without browser paths', () => {
    const cloned = resolveMolecularDynamicsCloneSource({
        source_job_id: '11111111-1111-4111-8111-111111111111',
    });
    assert.deepEqual(cloned, { kind: 'prior_md_input', id: '11111111-1111-4111-8111-111111111111' });
});
