import { describe, expect, it } from 'vitest';
import { sanitizeDesignForReview } from '../../src/features/results/reviewSortFilterHelpers';
import type { Design } from '../../src/lib/api/typesDesigns';

const baseDesign = (overrides: Partial<Design> = {}): Design => ({
    id: 'design-opendde-1',
    job_id: 'job-1',
    name: 'complex_offset_multichain_sample_0',
    pdb_path: '/tmp/complex.pdb',
    plddt_overall: 78.6,
    plddt_binder: 81.2,
    plddt_target: 80.7,
    pae_interaction: 12.1,
    pae_overall: 9.4,
    rmsd_overall: 12.63,
    rmsd_binder: 18.89,
    rmsd_target: 7.8,
    iptm: 0.5917,
    protein_iptm: 0.5917,
    ligand_iptm: null,
    pair_chains_iptm: [[0, 0.55], [0.55, 0]],
    ptm: 0.6781,
    ipsae: 0.088328,
    ipsae_binder_to_target: 0.088328,
    ipsae_target_to_binder: 0.070919,
    ipsae_d0chn: 0.151639,
    ipsae_d0dom: 0.151639,
    ipsae_chain_pair: 'H->B',
    detected_target_chain: 'B,A',
    target_contact_count: 18,
    affinity_score: 0.5,
    binder_probability: 0.4,
    review_profile_id: 'structure_prediction_v1',
    analysis_contract_id: 'structure_prediction_v1',
    viewer_capabilities: ['structure_viewer', 'structure_confidence_metrics'],
    ...overrides,
} as unknown as Design);

describe('sanitizeDesignForReview', () => {
    it('preserves native ipsae and iptm fields on structure_prediction_v1 while clearing role-gated fields', () => {
        const sanitized = sanitizeDesignForReview(baseDesign());
        expect(sanitized.ipsae).toBeCloseTo(0.088328, 6);
        expect(sanitized.ipsae_binder_to_target).toBeCloseTo(0.088328, 6);
        expect(sanitized.ipsae_target_to_binder).toBeCloseTo(0.070919, 6);
        expect(sanitized.ipsae_d0chn).toBeCloseTo(0.151639, 6);
        expect(sanitized.ipsae_d0dom).toBeCloseTo(0.151639, 6);
        expect(sanitized.ipsae_chain_pair).toBe('H->B');
        expect(sanitized.iptm).toBeCloseTo(0.5917, 4);
        expect(sanitized.protein_iptm).toBeCloseTo(0.5917, 4);
        expect(sanitized.pair_chains_iptm).toEqual([[0, 0.55], [0.55, 0]]);

        expect(sanitized.rmsd_binder).toBeNull();
        expect(sanitized.rmsd_target).toBeNull();
        expect(sanitized.plddt_binder).toBeNull();
        expect(sanitized.plddt_target).toBeNull();
        expect(sanitized.pae_interaction).toBeNull();
        expect(sanitized.detected_target_chain).toBeNull();
        expect((sanitized as unknown as Record<string, unknown>).target_contact_count).toBeNull();
        expect(sanitized.affinity_score).toBeNull();
        expect(sanitized.binder_probability).toBeNull();
    });

    it('preserves role-gated interface fields when complex_interface_metrics capability is granted', () => {
        const sanitized = sanitizeDesignForReview(baseDesign({
            review_profile_id: 'binder_design_v1',
            analysis_contract_id: 'binder_design_v1',
            viewer_capabilities: ['structure_viewer', 'structure_confidence_metrics', 'complex_interface_metrics'],
        }));
        expect(sanitized.ipsae).toBeCloseTo(0.088328, 6);
        expect(sanitized.rmsd_binder).toBeCloseTo(18.89, 2);
        expect(sanitized.rmsd_target).toBeCloseTo(7.8, 2);
        expect(sanitized.detected_target_chain).toBe('B,A');
    });
});
