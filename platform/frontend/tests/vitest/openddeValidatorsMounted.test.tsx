import React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { describe, expect, it } from 'vitest';
import {
    PROTEIN_LOCAL_VALIDATORS,
    normalizeProteinLocalValidators,
    toggleProteinLocalValidator,
} from '../../src/components/proteinLocalRedesignValidators';
import { binderRoundPredictors } from '../../src/lib/binderRound';
import { binderRoundModes, roundControlLabel, roundMsaDisplay } from '../../src/lib/binderRoundControls';
import { invocationModes, invocationNames } from '../../src/lib/binderInvocationPlan';
import { LOOP_SETTINGS } from '../../src/components/DesignerSettingsForm';
import resequenceValidatorNames from '../../src/lib/resequenceValidatorNames.json';
import { QualitySettingsPanel } from '../../src/components/QualitySettingsPanel';
import { PRESETS } from '../../src/components/qualitySettingsLogic';

describe('OpenDDE v2 validator frontend contracts (Slice 3)', () => {
    it('includes opendde_v2 in protein local redesign validators and supports up to 4 peer validators', () => {
        expect(PROTEIN_LOCAL_VALIDATORS).toContain('opendde_v2');
        expect(normalizeProteinLocalValidators({ structure_validators: ['protenix_v2', 'opendde_v2', 'boltz2', 'esmfold2'] })).toEqual([
            'boltz2', 'esmfold2', 'protenix_v2', 'opendde_v2',
        ]);
        expect(toggleProteinLocalValidator(['protenix_v2'], 'opendde_v2')).toEqual(['protenix_v2', 'opendde_v2']);
        expect(() => normalizeProteinLocalValidators({ structure_validators: ['opendde_v1'] })).toThrow(/unsupported/);
    });

    it('exposes opendde in binder round predictors, invocation plan, and MSA display without v1/local leakage', () => {
        expect(binderRoundPredictors).toContain('opendde');
        expect(binderRoundModes.opendde).toBe('complex');
        expect(invocationModes.opendde).toEqual(['complex', 'predict']);
        expect(invocationNames.opendde).toBe('OpenDDE v2');
        expect(roundControlLabel({ name: 'opendde_cp_size', type: 'integer' }).label).toBe('Cp size');
        const msa = roundMsaDisplay('opendde', { opendde_use_msa: true, opendde_msa_backend: 'neurosnap_api' });
        expect(msa.enabled).toBe(true);
        expect(msa.provider).toBe('neurosnap_api');
    });

    it('keeps DesignerSettingsForm LOOP_SETTINGS.opendde_v2 aligned with resequenceValidatorNames.json', () => {
        const exportedKeys = Object.keys((resequenceValidatorNames.names as Record<string, Record<string, string>>).opendde_v2 || {}).sort();
        expect([...LOOP_SETTINGS.opendde_v2].sort()).toEqual(exportedKeys);
        expect(exportedKeys).toContain('opendde_checkpoint');
        expect(exportedKeys).toContain('opendde_cp_size');
        expect(exportedKeys).not.toContain('opendde_msa_backend');
    });

    it('mounts QualitySettingsPanel for opendde with v2-only controls and collapsed advanced kernel panel', async () => {
        let settings = { ...PRESETS.balanced };
        let renderer: ReactTestRenderer | undefined;
        try {
            await act(async () => {
                renderer = create(
                    <QualitySettingsPanel
                        settings={settings}
                        onSettingsChange={(next) => { settings = next; }}
                        structureValidator="opendde"
                        showStructureValidationSettings={true}
                        showRfantibodySettings={false}
                        showFampnnSettings={false}
                        showCalibySettings={false}
                        showPreValidationFiltering={false}
                        showPostValidationFiltering={false}
                    />,
                );
            });
            // Expand Quality Settings accordion
            const toggleBtn = renderer!.root.findAllByType('button')[0];
            await act(async () => {
                toggleBtn.props.onClick();
            });
            const ckptSelect = renderer!.root.findByProps({ 'aria-label': 'OpenDDE v2 checkpoint' });
            const ckptValues = ckptSelect.findAllByType('option').map((o) => o.props.value);
            expect(ckptValues).toEqual(['opendde_v2', 'opendde_v2_co']);
            expect(ckptValues).not.toContain('opendde_v1');

            const msaSelect = renderer!.root.findByProps({ 'aria-label': 'OpenDDE v2 MSA provider' });
            const msaValues = msaSelect.findAllByType('option').map((o) => o.props.value);
            expect(msaValues).toContain('neurosnap_api');
            expect(msaValues).toContain('colabfold_api');
            expect(msaValues).not.toContain('local');

            const details = renderer!.root.findAllByType('details');
            expect(details.length).toBeGreaterThanOrEqual(1);
            expect(details.every((d) => !d.props.open)).toBe(true);

            const atomConfidenceInput = renderer!.root.findByProps({ 'aria-label': 'OpenDDE atom confidence' });
            expect(atomConfidenceInput.props.type).toBe('checkbox');
            expect(atomConfidenceInput.props.checked).toBe(true);
            expect(atomConfidenceInput.props.disabled).toBe(true);
            const atomConfidenceLabel = atomConfidenceInput.parent;
            expect(atomConfidenceLabel?.children.join('')).toContain('required for ipSAE');
        } finally {
            await act(async () => renderer?.unmount());
        }
    });

    it('locks OpenDDE atom confidence checked and disabled even if settings carry false', async () => {
        let settings = { ...PRESETS.balanced, opendde_need_atom_confidence: false };
        let renderer: ReactTestRenderer | undefined;
        try {
            await act(async () => {
                renderer = create(
                    <QualitySettingsPanel
                        settings={settings}
                        onSettingsChange={(next) => { settings = next; }}
                        structureValidator="opendde"
                        showStructureValidationSettings={true}
                        showRfantibodySettings={false}
                        showFampnnSettings={false}
                        showCalibySettings={false}
                        showPreValidationFiltering={false}
                        showPostValidationFiltering={false}
                    />,
                );
            });
            const toggleBtn = renderer!.root.findAllByType('button')[0];
            await act(async () => {
                toggleBtn.props.onClick();
            });
            const atomConfidenceInput = renderer!.root.findByProps({ 'aria-label': 'OpenDDE atom confidence' });
            expect(atomConfidenceInput.props.checked).toBe(true);
            expect(atomConfidenceInput.props.disabled).toBe(true);
        } finally {
            await act(async () => renderer?.unmount());
        }
    });
});
