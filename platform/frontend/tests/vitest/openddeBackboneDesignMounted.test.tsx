import React from 'react';
import { act, create, type ReactTestRenderer } from 'react-test-renderer';
import { describe, expect, it } from 'vitest';
import {
    OpenDDEBackboneDesignControls,
    buildOpenDDEBackboneDesignPayload,
    hydrateOpenDDEBackboneDesignDraft,
    validateOpenDDEBackboneDesignDraft,
} from '../../src/components/OpenDDEBackboneDesignControls';

describe('OpenDDEBackboneDesignControls (v2-CO)', () => {
    it('pins opendde_v2_co checkpoint and rejects v1 hydration', () => {
        const draft = hydrateOpenDDEBackboneDesignDraft({ opendde_checkpoint: 'opendde_v1', opendde_target_lengths: '80,120' });
        expect(draft.opendde_checkpoint).toBe('opendde_v2_co');
        expect(draft.opendde_preserve_original_unk_cif).toBe(true);
        const payload = buildOpenDDEBackboneDesignPayload(draft);
        expect(payload.pcad_backend).toBe('opendde_co');
        expect(payload.opendde_checkpoint).toBe('opendde_v2_co');
        expect(payload.opendde_target_lengths).toBe('80,120');
        expect(JSON.stringify(payload).toLowerCase()).not.toContain('opendde_v1');
    });

    it('validates task requirements and CP/kernel compatibility', () => {
        const badBinder = hydrateOpenDDEBackboneDesignDraft({ opendde_design_task: 'binder_design' });
        expect(validateOpenDDEBackboneDesignDraft(badBinder).length).toBeGreaterThan(0);
        const goodBinder = hydrateOpenDDEBackboneDesignDraft({
            opendde_design_task: 'binder_design',
            opendde_target_sequence: 'NLYIQWLKDGGPSSGRPPPS',
            opendde_target_lengths: '30',
        });
        expect(validateOpenDDEBackboneDesignDraft(goodBinder)).toEqual([]);
        const badCp = hydrateOpenDDEBackboneDesignDraft({ opendde_cp_size: 2, opendde_kernel_mode: '0' });
        expect(validateOpenDDEBackboneDesignDraft(badCp).length).toBeGreaterThan(0);
    });

    it('mounts controls, keeps advanced panels collapsed by default, and emits updated payload', async () => {
        let latest: Record<string, unknown> = {};
        let renderer: ReactTestRenderer | undefined;
        try {
            await act(async () => {
                renderer = create(<OpenDDEBackboneDesignControls value={latest} onChange={(next) => { latest = next; }} />);
            });
            const details = renderer!.root.findAllByType('details');
            expect(details.length).toBe(2);
            expect(details.every((node) => !node.props.open)).toBe(true);
            const taskSelect = renderer!.root.findByProps({ 'aria-label': 'OpenDDE design task' });
            await act(async () => {
                taskSelect.props.onChange({ target: { value: 'binder_design' } });
            });
            expect(latest.opendde_design_task).toBe('binder_design');
            expect(latest.opendde_checkpoint).toBe('opendde_v2_co');
        } finally {
            await act(async () => renderer?.unmount());
        }
    });
});
