import assert from 'node:assert/strict';
import test from 'node:test';
import { switchTransferMode, transferMode } from '../src/lib/repairWorkspaceTransfer.ts';

const baseManual = {
    step_id: 't1',
    type: 'action',
    action: 'transfer',
    inputs: {
        source: { station: 'LOC_RC', location_id: 3, wells: ['A1'] },
        destination: { station: 'LOC_OC', location_id: 1, wells: ['A1'] },
        channels: [0, 1, 2, 3],
        volume_ul: '50',
        aspirate_speed: '50',
        dispense_speed: '100',
    },
};

test('switchTransferMode injects default liquid_detection on first manual-to-class switch and round-trips cleanly', () => {
    const classNode = switchTransferMode(baseManual, 'class');
    assert.equal(transferMode(classNode), 'class');
    assert.deepEqual((classNode.inputs as Record<string, unknown>).liquid_detection, {});
    assert.equal('aspirate_speed' in (classNode.inputs as Record<string, unknown>), false);

    const backManual = switchTransferMode(classNode, 'manual');
    assert.equal(transferMode(backManual), 'manual');
    assert.deepEqual(backManual.inputs, baseManual.inputs);

    const backClass = switchTransferMode(backManual, 'class');
    assert.deepEqual((backClass.inputs as Record<string, unknown>).liquid_detection, {});
});

test('switchTransferMode preserves explicit liquid_detection across manual/class round-trip', () => {
    const firstClass = switchTransferMode(baseManual, 'class');
    const customized = {
        ...firstClass,
        inputs: {
            ...(firstClass.inputs as Record<string, unknown>),
            liquid_detection: { when: 'every_draw', sensing: 'pressure' },
        },
    };
    const toManual = switchTransferMode(customized, 'manual');
    assert.equal('liquid_detection' in (toManual.inputs as Record<string, unknown>), false);
    const backClass = switchTransferMode(toManual, 'class');
    assert.deepEqual((backClass.inputs as Record<string, unknown>).liquid_detection, {
        when: 'every_draw',
        sensing: 'pressure',
    });
});

test('switchTransferMode does not inject liquid_detection onto legacy class transfers that omitted it', () => {
    const legacyClass = {
        ...baseManual,
        inputs: {
            source: baseManual.inputs.source,
            destination: baseManual.inputs.destination,
            channels: [0],
            volume_ul: '20',
            liquid: { liquid_class: 'ethanol-t200-200ul-single-p8', context: { mode: 'single-dispense' } },
            recipe: {},
        },
    };
    const toManual = switchTransferMode(legacyClass, 'manual');
    const restored = switchTransferMode(toManual, 'class');
    assert.deepEqual(restored.inputs, legacyClass.inputs);
});
