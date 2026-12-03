import { describe, expect, it } from 'vitest';
import { editVisualResidues, residueKey, visualResidues } from '../../src/lib/bindcraft2StructureInputs';
import { laMotifAtoms } from '../../src/lib/laProteinaAtomSelection';
import { materializeLaProteinaMotifSelection } from '../../src/lib/laProteinaMotifSelection';
import { buildBinderNativeRouteDestination } from '../../src/features/jobSubmission/jobSubmissionRouting';
import { buildUnambiguousCompactKeySet, isResidueSelected } from '../../src/components/EpitopeSelector';
import type { Chain } from '../../src/utils/pdbUtils';

describe('Cross-lane binder integration seams', () => {
    it('BindCraft2 visualResidues & editVisualResidues work with canonical EpitopeSelector keys and separate A:12 from A1:2', () => {
        const chains: Chain[] = [
            {
                id: 'A',
                sequence: 'AC',
                length: 2,
                residues: [
                    { chainId: 'A', resNum: 12, aa: 'A', resName: 'ALA' },
                    { chainId: 'A', resNum: 13, aa: 'C', resName: 'CYS' },
                ],
            },
            {
                id: 'B',
                sequence: 'D',
                length: 1,
                residues: [
                    { chainId: 'B', resNum: 5, aa: 'D', resName: 'ASP' },
                ],
            },
        ];
        expect(residueKey(chains[0].residues[0])).toBe('A:12');
        const before = visualResidues('A12', chains, 'A');
        expect(before.has('A:12')).toBe(true);
        const afterAdd = new Set([...before, 'B:5']);
        expect(editVisualResidues('A12', before, afterAdd, chains, 'A')).toBe('A12,B5');
        const afterRemove = new Set<string>();
        expect(editVisualResidues('A12', before, afterRemove, chains, 'A')).toBe('');
    });

    it('La-Proteina motif atom and residue extraction accept canonical chain:resNum keys from EpitopeSelector', () => {
        const pdb = [
            'ATOM      1  N   ALA A  25       1.000   2.000   3.000  1.00 20.00           N',
            'ATOM      2  CA  ALA A  25       2.000   2.000   3.000  1.00 20.00           C',
            'ATOM      3  N   GLY A  26       3.000   2.000   3.000  1.00 20.00           N',
            'ATOM      4  CA  GLY A  26       4.000   2.000   3.000  1.00 20.00           C',
            'END',
        ].join('\n');
        const canonicalSelected = new Set(['A:25', 'A:26']);
        const atoms = laMotifAtoms(pdb, canonicalSelected);
        expect(atoms.length).toBe(4);
        expect(atoms[0].residue).toBe('A25');
        const materialized = materializeLaProteinaMotifSelection(pdb, canonicalSelected, '10/A25-26/10');
        expect(materialized.contig).toBe('10/A25-26/10');
        expect(materialized.pdb).toContain('ALA A  25');
        expect(materialized.pdb).toContain('GLY A  26');
    });

    it('NativeBinderSource residue selector matching keeps A:12 and A1:2 disjoint', () => {
        const chains: Chain[] = [
            { id: 'A', sequence: 'A', length: 1, residues: [{ chainId: 'A', resNum: 12, aa: 'A', resName: 'ALA' }] },
            { id: 'A1', sequence: 'V', length: 1, residues: [{ chainId: 'A1', resNum: 2, aa: 'V', resName: 'VAL' }] },
        ];
        const unambiguous = buildUnambiguousCompactKeySet(chains);
        const keys = new Set(['A1:2']);
        expect(isResidueSelected(chains[0].residues[0], keys, unambiguous, 'A')).toBe(false);
        expect(isResidueSelected(chains[1].residues[0], keys, unambiguous, 'A1')).toBe(true);
    });

    it('Shell to OpenDDE CO handoff forwards target.modelNumber into opendde_target_model_number', () => {
        const dest = buildBinderNativeRouteDestination(
            {
                modelId: 'opendde',
                mode: 'design_backbone',
                sources: {
                    target: {
                        path: 'inputs/multi_model.cif',
                        name: 'multi_model.cif',
                        modelNumber: 2,
                        chain: 'B',
                    },
                },
            },
            undefined,
            {},
        );
        expect(dest.opendde_target_structure_path).toBe('inputs/multi_model.cif');
        expect(dest.opendde_target_model_number).toBe(2);
        expect(dest.opendde_target_chains).toBe('B');
    });
});
