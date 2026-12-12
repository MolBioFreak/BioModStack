import React, { act as domAct, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { AxiosAdapter, InternalAxiosRequestConfig } from 'axios';
import { afterEach, describe, expect, it, vi } from 'vitest';

import { parsePDB as molstarParsePDB } from 'molstar/lib/mol-io/reader/pdb/parser';
import { trajectoryFromPDB } from 'molstar/lib/mol-model-formats/structure/pdb';
import { CIF } from 'molstar/lib/mol-io/reader/cif';
import { trajectoryFromMmCIF } from 'molstar/lib/mol-model-formats/structure/mmcif';
import { Structure, StructureElement } from 'molstar/lib/mol-model/structure';

import { EpitopeSelector } from '../../src/components/EpitopeSelector';
import { compatibilityKey, parseCompatibilityKey } from '../../src/components/EpitopeMolstarViewerImpl';
import { queryLoci } from '../../src/structureViewer/adapters/MolstarDirectAdapter';
import { TargetSourcesPanel } from '../../src/features/antibodyDenovo/TargetSourcesPanel';
import type { AntibodyDenovoController } from '../../src/features/antibodyDenovo/useAntibodyDenovoController';
import {
    OpenDDEStructureInspector,
    formatContigSpans,
    parseResidueKey,
} from '../../src/features/opendde/backboneDesign/OpenDDEStructureInspector';
import {
    buildOpenDDEBackboneDesignPayload,
    hydrateOpenDDEBackboneDesignDraft,
} from '../../src/features/opendde/backboneDesign/OpenDDEBackboneDesignModel';
import { OpenDDEBackboneDesignControls } from '../../src/components/OpenDDEBackboneDesignControls';
import {
    BinderOperationEditor,
    resolveSelectedOpenDDEEntityLayout,
} from '../../src/components/BinderSelectedControls';
import {
    OpenDDEBinderConstraintEditor,
    parseHotspotResiduesByChain,
    type OpenDDEBinderConstraintValue,
} from '../../src/features/opendde/chemistry/OpenDDEBinderConstraintEditor';
import { BinderRoundSettings } from '../../src/components/BinderRoundSettings';
import {
    BindCraft2WorkspacePanel,
    normalizeBc2HotspotTokens,
} from '../../src/features/antibodyDenovo/BindCraft2WorkspacePanel';
import { BinderInvocationPlan } from '../../src/components/BinderInvocationPlan';
import { newInvocation, type InitialInvocationDraft, type InvocationDraftStage } from '../../src/lib/binderInvocationPlan';
import type { Chain } from '../../src/utils/pdbUtils';
import { api } from '../../src/lib/api';

vi.mock('../../src/components/EpitopeMolstarViewer', () => ({
    default: ({
        documentId,
        selectedResidues,
        onResidueClick,
    }: {
        documentId?: string;
        selectedResidues?: ReadonlySet<string>;
        onResidueClick?: (key: string) => void;
    }) => (
        <div
            data-testid="mock-3d-viewer"
            data-document-id={documentId ?? ''}
            data-selected={[...(selectedResidues ?? [])].sort().join(',')}
        >
            <button type="button" onClick={() => onResidueClick?.('AA:18')}>3D click AA:18</button>
            <button type="button" onClick={() => onResidueClick?.('A:12')}>3D click A:12</button>
            <button type="button" onClick={() => onResidueClick?.('A1:2')}>3D click A1:2</button>
            <button type="button" onClick={() => onResidueClick?.('A:-5')}>3D click A:-5</button>
            <button type="button" onClick={() => onResidueClick?.('A:7A')}>3D click A:7A</button>
            <button type="button" onClick={() => onResidueClick?.('T2:201')}>3D click T2:201</button>
        </div>
    ),
}));

vi.mock('../../src/components/BindCraft2StructureInputs', () => ({
    BindCraft2StructureInputs: () => <div data-testid="mock-bc2-structure-inputs" />,
}));

vi.mock('../../src/components/ExecutionTargetPicker', () => ({
    ExecutionTargetPicker: () => <div data-testid="mock-execution-target-picker" />,
}));

vi.mock('../../src/components/TemplateManagerModal', () => ({
    TemplateManagerModal: () => null,
}));

const roots: Array<{ root: Root; container: HTMLDivElement }> = [];

function mountDom(element: React.ReactElement) {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);
    roots.push({ root, container });
    return {
        container,
        render: async (next: React.ReactElement = element) => {
            await domAct(async () => {
                root.render(next);
            });
        },
    };
}

async function flush(ticks = 6) {
    for (let i = 0; i < ticks; i += 1) {
        await domAct(async () => {
            await new Promise((resolve) => setTimeout(resolve, 0));
        });
    }
}

function makeQueryClient() {
    return new QueryClient({ defaultOptions: { queries: { retry: false } } });
}

function okAxios<T>(data: T, config: InternalAxiosRequestConfig) {
    return {
        data,
        status: 200,
        statusText: 'OK',
        headers: {},
        config,
    };
}

const OPENDDE_CATALOG = {
    id: 'opendde',
    name: 'OpenDDE v2',
    modes: [
        {
            id: 'complex',
            name: 'Complex Prediction',
            params: [
                'opendde_checkpoint',
                'opendde_n_sample',
                'opendde_use_template',
                'opendde_enable_tf32',
                'opendde_use_tfg_guidance',
                'opendde_tfg_rigid',
                'distance_constraint',
                'constraint',
            ],
            parameter_schema: {
                type: 'object',
                properties: {
                    distance_constraint: { type: 'object' },
                    constraint: { type: 'object' },
                },
            },
        },
    ],
    params: [
        { name: 'opendde_checkpoint', type: 'select', default: 'opendde_v2', options: ['opendde_v2'], group: 'core' },
        { name: 'opendde_n_sample', type: 'integer', default: 4, group: 'sampling' },
        { name: 'opendde_use_template', type: 'boolean', default: false, group: 'conditioning' },
        { name: 'opendde_enable_tf32', type: 'boolean', default: true, group: 'runtime' },
        { name: 'opendde_use_tfg_guidance', type: 'boolean', default: false, group: 'conditioning' },
        { name: 'opendde_tfg_rigid', type: 'array', default: [], group: 'conditioning' },
        { name: 'distance_constraint', type: 'object', group: 'conditioning' },
        { name: 'constraint', type: 'object', group: 'conditioning' },
    ],
};

const FAMPNN_CATALOG = {
    id: 'fampnn',
    name: 'FA-MPNN',
    modes: [{ id: 'binder_design', params: ['fixed_positions', 'seqs_per_design'] }],
    params: [
        { name: 'fixed_positions', type: 'string', default: '', label: 'Fixed positions' },
        { name: 'seqs_per_design', type: 'integer', default: 4, label: 'Sequences per design' },
    ],
};

const MULTI_MODEL_NEGATIVE_ICODE_PDB = [
    'MODEL        1',
    'ATOM      1  CA  ALA A  10      10.000  10.000  10.000  1.00 20.00           C',
    'ATOM      2  CA  GLY A  11      13.800  10.000  10.000  1.00 20.00           C',
    'ENDMDL',
    'MODEL        2',
    'ATOM      3  CA  SER A  -5      20.000  10.000  10.000  1.00 20.00           C',
    'ATOM      4  CA  THR A  -4      23.800  10.000  10.000  1.00 20.00           C',
    'ATOM      5  CA  VAL A   7      27.600  10.000  10.000  1.00 20.00           C',
    'ATOM      6  CA  LEU A   7A     31.400  10.000  10.000  1.00 20.00           C',
    'ENDMDL',
    'END',
].join('\n');

const AA18_CIF = [
    'data_aa18',
    'loop_',
    '_atom_site.group_PDB',
    '_atom_site.id',
    '_atom_site.type_symbol',
    '_atom_site.label_atom_id',
    '_atom_site.label_alt_id',
    '_atom_site.label_comp_id',
    '_atom_site.label_asym_id',
    '_atom_site.label_entity_id',
    '_atom_site.label_seq_id',
    '_atom_site.pdbx_PDB_ins_code',
    '_atom_site.Cartn_x',
    '_atom_site.Cartn_y',
    '_atom_site.Cartn_z',
    '_atom_site.occupancy',
    '_atom_site.B_iso_or_equiv',
    '_atom_site.auth_seq_id',
    '_atom_site.auth_comp_id',
    '_atom_site.auth_asym_id',
    '_atom_site.auth_atom_id',
    '_atom_site.pdbx_PDB_model_num',
    'ATOM 1 C CA . ALA AA 1 1 ? 1.0 2.0 3.0 1.0 20.0 18 ALA AA CA 1',
    'ATOM 2 C CA . GLY A  2 1 ? 4.0 5.0 6.0 1.0 20.0 12 GLY A  CA 1',
].join('\n');

const TWO_BINDER_TWO_TARGET_CIF = [
    'data_complex',
    'loop_',
    '_atom_site.group_PDB',
    '_atom_site.id',
    '_atom_site.type_symbol',
    '_atom_site.label_atom_id',
    '_atom_site.label_alt_id',
    '_atom_site.label_comp_id',
    '_atom_site.label_asym_id',
    '_atom_site.label_entity_id',
    '_atom_site.label_seq_id',
    '_atom_site.pdbx_PDB_ins_code',
    '_atom_site.Cartn_x',
    '_atom_site.Cartn_y',
    '_atom_site.Cartn_z',
    '_atom_site.occupancy',
    '_atom_site.B_iso_or_equiv',
    '_atom_site.auth_seq_id',
    '_atom_site.auth_comp_id',
    '_atom_site.auth_asym_id',
    '_atom_site.auth_atom_id',
    '_atom_site.pdbx_PDB_model_num',
    'ATOM 1 C CA . ALA H  1 1 ? 0.0 0.0 0.0 1.0 20.0 1   ALA H  CA 1',
    'ATOM 2 C CA . GLY L  2 1 ? 2.0 0.0 0.0 1.0 20.0 1   GLY L  CA 1',
    'ATOM 3 C CA . SER T1 3 1 ? 4.0 0.0 0.0 1.0 20.0 100 SER T1 CA 1',
    'ATOM 4 C CA . VAL T1 3 2 ? 6.0 0.0 0.0 1.0 20.0 101 VAL T1 CA 1',
    'ATOM 5 C CA . THR T2 4 1 ? 8.0 0.0 0.0 1.0 20.0 200 THR T2 CA 1',
    'ATOM 6 C CA . ASP T2 4 2 ? 10.0 0.0 0.0 1.0 20.0 201 ASP T2 CA 1',
].join('\n');

afterEach(async () => {
    while (roots.length > 0) {
        const entry = roots.pop()!;
        await domAct(async () => {
            entry.root.unmount();
        });
        entry.container.remove();
    }
});

describe('Lane 5 (#5 & #11 UI / Mol*): canonical 2D/3D residue keys and insertion-code loci', () => {
    it('stops colliding A:12 and A1:2 in EpitopeSelector, emits canonical keys, and matches unambiguous legacy keys', async () => {
        const collidingChains: Chain[] = [
            {
                id: 'A',
                sequence: 'AG',
                length: 2,
                residues: [
                    { chainId: 'A', resNum: 12, resName: 'ALA', aa: 'A' },
                    { chainId: 'A', resNum: -5, resName: 'GLY', aa: 'G' },
                ],
            },
            {
                id: 'A1',
                sequence: 'S',
                length: 1,
                residues: [{ chainId: 'A1', resNum: 2, resName: 'SER', aa: 'S' }],
            },
            {
                id: 'AA',
                sequence: 'V',
                length: 1,
                residues: [{ chainId: 'AA', resNum: 18, resName: 'VAL', aa: 'V' }],
            },
            {
                id: 'H',
                sequence: 'DL',
                length: 2,
                residues: [
                    { chainId: 'H', resNum: 100, resName: 'ASP', aa: 'D' },
                    { chainId: 'H', resNum: 100, iCode: 'A', resName: 'LEU', aa: 'L' },
                ],
            },
            {
                id: '1',
                sequence: 'T',
                length: 1,
                residues: [{ chainId: '1', resNum: 45, resName: 'THR', aa: 'T' }],
            },
        ];

        let latest = new Set<string>(['AA18', 'A12']);
        function Harness() {
            const [sel, setSel] = useState<Set<string>>(() => new Set(['AA18', 'A12']));
            latest = sel;
            return <EpitopeSelector chains={collidingChains} selectedResidues={sel} onSelectionChange={setSel} />;
        }

        const { container, render } = mountDom(<Harness />);
        await render();

        const btnA12 = container.querySelector('button[data-residue-key="A:12"]') as HTMLButtonElement;
        const btnA1_2 = container.querySelector('button[data-residue-key="A1:2"]') as HTMLButtonElement;
        const btnAA18 = container.querySelector('button[data-residue-key="AA:18"]') as HTMLButtonElement;
        const btnNeg = container.querySelector('button[data-residue-key="A:-5"]') as HTMLButtonElement;
        const btnH100 = container.querySelector('button[data-residue-key="H:100"]') as HTMLButtonElement;
        const btnH100A = container.querySelector('button[data-residue-key="H:100A"]') as HTMLButtonElement;
        const btnNumChain = container.querySelector('button[data-residue-key="1:45"]') as HTMLButtonElement;

        // Ambiguous legacy 'A12' must NOT match either A:12 or A1:2; unambiguous 'AA18' DOES match AA:18
        expect(btnA12.getAttribute('aria-pressed')).toBe('false');
        expect(btnA1_2.getAttribute('aria-pressed')).toBe('false');
        expect(btnAA18.getAttribute('aria-pressed')).toBe('true');

        // Toggle AA:18 off removes legacy 'AA18' cleanly
        await domAct(async () => { btnAA18.click(); });
        expect(latest.has('AA18')).toBe(false);
        expect(latest.has('AA:18')).toBe(false);

        // Click A:12 -> ONLY A:12 is selected, A1:2 stays false
        await domAct(async () => { btnA12.click(); });
        expect(latest.has('A:12')).toBe(true);
        expect(btnA12.getAttribute('aria-pressed')).toBe('true');
        expect(btnA1_2.getAttribute('aria-pressed')).toBe('false');

        // Click A1:2, A:-5, H:100A, 1:45 -> all emit exact canonical keys without colliding with H:100
        await domAct(async () => {
            btnA1_2.click();
        });
        await domAct(async () => {
            btnNeg.click();
        });
        await domAct(async () => {
            btnH100A.click();
        });
        await domAct(async () => {
            btnNumChain.click();
        });
        expect(latest.has('A:12')).toBe(true);
        expect(latest.has('A1:2')).toBe(true);
        expect(latest.has('A:-5')).toBe(true);
        expect(latest.has('H:100A')).toBe(true);
        expect(latest.has('1:45')).toBe(true);
        expect(btnH100.getAttribute('aria-pressed')).toBe('false');
        expect(btnH100A.getAttribute('aria-pressed')).toBe('true');
    });

    it('always emits canonical chain:number[icode] in compatibilityKey and isolates uninserted H:100 in real Mol* 4.5.0 loci', async () => {
        expect(compatibilityKey({ documentId: 'd', authAsymId: '1', authSeqId: 45, insertionCode: '' })).toBe('1:45');
        expect(compatibilityKey({ documentId: 'd', authAsymId: 'A', authSeqId: 12, insertionCode: '' })).toBe('A:12');
        expect(compatibilityKey({ documentId: 'd', authAsymId: 'A1', authSeqId: 2, insertionCode: '' })).toBe('A1:2');
        expect(compatibilityKey({ documentId: 'd', authAsymId: 'AA', authSeqId: 18, insertionCode: '' })).toBe('AA:18');
        expect(compatibilityKey({ documentId: 'd', authAsymId: 'A', authSeqId: -5, insertionCode: '' })).toBe('A:-5');
        expect(compatibilityKey({ documentId: 'd', authAsymId: 'H', authSeqId: 100, insertionCode: 'A' })).toBe('H:100A');

        expect(parseCompatibilityKey('1:45')).toEqual({ documentId: 'primary', authAsymId: '1', authSeqId: 45, insertionCode: '' });
        expect(parseCompatibilityKey('A1:2')).toEqual({ documentId: 'primary', authAsymId: 'A1', authSeqId: 2, insertionCode: '' });
        expect(parseCompatibilityKey('AA:18')).toEqual({ documentId: 'primary', authAsymId: 'AA', authSeqId: 18, insertionCode: '' });
        expect(parseCompatibilityKey('A:-5')).toEqual({ documentId: 'primary', authAsymId: 'A', authSeqId: -5, insertionCode: '' });
        expect(parseCompatibilityKey('H:100')).toEqual({ documentId: 'primary', authAsymId: 'H', authSeqId: 100, insertionCode: '' });
        expect(parseCompatibilityKey('H:100A')).toEqual({ documentId: 'primary', authAsymId: 'H', authSeqId: 100, insertionCode: 'A' });
        expect(parseCompatibilityKey('145')).toBeNull();

        // Real Mol* 4.5.0 atom-loci verification on both PDB and mmCIF with H:100, H:100A, H:100B
        const pdbText = [
            'ATOM      1  N   ALA H 100       0.000   0.000   0.000  1.00 20.00           N',
            'ATOM      2  CA  ALA H 100       1.458   0.000   0.000  1.00 20.00           C',
            'ATOM      3  N   GLY H 100A      2.000   1.000   0.000  1.00 20.00           N',
            'ATOM      4  CA  GLY H 100A      3.458   1.000   0.000  1.00 20.00           C',
            'ATOM      5  N   SER H 100B      4.000   2.000   0.000  1.00 20.00           N',
            'ATOM      6  CA  SER H 100B      5.458   2.000   0.000  1.00 20.00           C',
            'END',
        ].join('\n');
        const cifText = [
            'data_ins',
            'loop_',
            '_atom_site.group_PDB',
            '_atom_site.id',
            '_atom_site.type_symbol',
            '_atom_site.label_atom_id',
            '_atom_site.label_alt_id',
            '_atom_site.label_comp_id',
            '_atom_site.label_asym_id',
            '_atom_site.label_entity_id',
            '_atom_site.label_seq_id',
            '_atom_site.pdbx_PDB_ins_code',
            '_atom_site.Cartn_x',
            '_atom_site.Cartn_y',
            '_atom_site.Cartn_z',
            '_atom_site.occupancy',
            '_atom_site.B_iso_or_equiv',
            '_atom_site.auth_seq_id',
            '_atom_site.auth_comp_id',
            '_atom_site.auth_asym_id',
            '_atom_site.auth_atom_id',
            '_atom_site.pdbx_PDB_model_num',
            'ATOM 1 N N . ALA H 1 1 ? 0.0 0.0 0.0 1.0 20.0 100 ALA H N 1',
            'ATOM 2 C CA . ALA H 1 1 ? 1.5 0.0 0.0 1.0 20.0 100 ALA H CA 1',
            'ATOM 3 N N . GLY H 1 2 A 2.0 1.0 0.0 1.0 20.0 100 GLY H N 1',
            'ATOM 4 C CA . GLY H 1 2 A 3.5 1.0 0.0 1.0 20.0 100 GLY H CA 1',
            'ATOM 5 N N . SER H 1 3 B 4.0 2.0 0.0 1.0 20.0 100 SER H N 1',
            'ATOM 6 C CA . SER H 1 3 B 5.5 2.0 0.0 1.0 20.0 100 SER H CA 1',
        ].join('\n');

        const pdbParsed = await molstarParsePDB(pdbText, 'ins.pdb').run();
        expect(pdbParsed.isError).toBe(false);
        const pdbTraj = await trajectoryFromPDB(pdbParsed.result).run();
        const pdbStruct = Structure.ofModel(pdbTraj.representative);

        const cifParsed = await CIF.parseText(cifText).run();
        expect(cifParsed.isError).toBe(false);
        const cifTraj = await trajectoryFromMmCIF(cifParsed.result.blocks[0]).run();
        const cifStruct = Structure.ofModel(cifTraj.representative);

        const refH100 = parseCompatibilityKey('H:100')!;
        const refH100A = parseCompatibilityKey('H:100A')!;
        for (const struct of [pdbStruct, cifStruct]) {
            const lociUninserted = queryLoci([{
                auth_asym_id: refH100.authAsymId,
                start_auth_residue_number: refH100.authSeqId,
                end_auth_residue_number: refH100.authSeqId,
                auth_ins_code_id: refH100.insertionCode,
            }], struct);
            const lociInsA = queryLoci([{
                auth_asym_id: refH100A.authAsymId,
                start_auth_residue_number: refH100A.authSeqId,
                end_auth_residue_number: refH100A.authSeqId,
                auth_ins_code_id: refH100A.insertionCode,
            }], struct);
            const lociWildcard = queryLoci([{
                auth_asym_id: 'H',
                start_auth_residue_number: 100,
                end_auth_residue_number: 100,
                auth_ins_code_id: undefined,
            }], struct);
            // Explicit '' matches ONLY the 2 atoms of H:100, NOT the 6 atoms across H:100 + H:100A + H:100B
            expect(StructureElement.Loci.size(lociUninserted)).toBe(2);
            expect(StructureElement.Loci.size(lociInsA)).toBe(2);
            expect(StructureElement.Loci.size(lociWildcard)).toBe(6);
        }
    });

    it('accepts 3D AA:18 clicks in TargetSourcesPanel and keeps colliding A:12 vs A1:2 distinct across 2D and 3D', async () => {
        const previousAdapter = api.defaults.adapter;
        api.defaults.adapter = (async (config) => okAxios([], config)) as AxiosAdapter;
        const chains: Chain[] = [
            { id: 'A', sequence: 'A', length: 1, residues: [{ chainId: 'A', resNum: 12, resName: 'ALA', aa: 'A' }] },
            { id: 'A1', sequence: 'S', length: 1, residues: [{ chainId: 'A1', resNum: 2, resName: 'SER', aa: 'S' }] },
            { id: 'AA', sequence: 'V', length: 1, residues: [{ chainId: 'AA', resNum: 18, resName: 'VAL', aa: 'V' }] },
        ];
        let latest = new Set<string>();

        function Harness() {
            const [selectedChain, setSelectedChain] = useState<string | null>('AA');
            const [selectedResidues, setSelectedResidues] = useState<Set<string>>(() => new Set());
            latest = selectedResidues;
            const controller = {
                gpuOptions: [],
                sectionHidden: () => false,
                jobName: 'aa18_test',
                setJobName: vi.fn(),
                pinnedGpus: [],
                setPinnedGpus: vi.fn(),
                lockGpus: false,
                setLockGpus: vi.fn(),
                refinement: { isRefinementMode: false },
                target: {
                    targetPdb: null,
                    targetSource: { type: 'upload', name: 'target.cif', path: 'inputs/target.cif' },
                    targetFormat: 'cif' as const,
                    parsedChains: chains,
                    selectedTargetModel: 1,
                    setSelectedTargetModel: vi.fn(),
                    selectedChain,
                    setSelectedChain,
                    selectedResidues,
                    setSelectedResidues,
                    isParsing: false,
                    pdbBlobUrl: 'blob:target',
                    handleSelectTarget: vi.fn(),
                    availableTargetModels: [],
                    activeTargetModel: null,
                    // Legacy compact set as built by useTargetStructure
                    activeTargetResidues: new Set(['A12', 'AA18']),
                },
                framework: {
                    sabdabFramework: null,
                    detectedCDRs: null,
                    parsedFrameworkChains: [],
                    show3DViewer: true,
                    setShow3DViewer: vi.fn(),
                    viewerMode: 'target' as const,
                    setViewerMode: vi.fn(),
                    frameworkPdbUrl: null,
                },
            } as unknown as AntibodyDenovoController;
            return <TargetSourcesPanel controller={controller} />;
        }

        try {
            const { container, render } = mountDom(<QueryClientProvider client={makeQueryClient()}><Harness /></QueryClientProvider>);
            await render();
            await flush();

            const click3dAA18 = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === '3D click AA:18')!;
            await domAct(async () => { click3dAA18.click(); });
            expect(latest.size).toBe(1);
            const btn2dAA18 = container.querySelector('button[data-residue-key="AA:18"]') as HTMLButtonElement;
            expect(btn2dAA18.getAttribute('aria-pressed')).toBe('true');

            // Switch to chain A and click 3D A:12 -> colliding compact 'A12' is never used, canonical 'A:12' is stored
            const chainABtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Chain A (1 aa)')!;
            await domAct(async () => { chainABtn.click(); });
            const click3dA12 = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === '3D click A:12')!;
            await domAct(async () => { click3dA12.click(); });
            expect(latest.has('A:12')).toBe(true);
            expect(latest.has('A1:2')).toBe(false);

            // Switch to chain A1 -> A1:2 is NOT falsely selected, and clicking 2D A1:2 adds canonical 'A1:2'
            const chainA1Btn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Chain A1 (1 aa)')!;
            await domAct(async () => { chainA1Btn.click(); });
            const btn2dA1_2 = container.querySelector('button[data-residue-key="A1:2"]') as HTMLButtonElement;
            expect(btn2dA1_2.getAttribute('aria-pressed')).toBe('false');
            await domAct(async () => { btn2dA1_2.click(); });
            expect(latest.has('A:12')).toBe(true);
            expect(latest.has('A1:2')).toBe(true);
        } finally {
            api.defaults.adapter = previousAdapter;
        }
    });

    it('emits AA:18 (not empty string) on BinderSelectedControls Apply after 3D click on chain AA', async () => {
        const previousAdapter = api.defaults.adapter;
        const previousFetch = globalThis.fetch;
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/models/fampnn') return okAxios(FAMPNN_CATALOG, config);
            if (url.includes('/api/designs/')) return okAxios({ id: 'design-aa', job_id: 'job-aa', pdb_path: 'outputs/aa18.cif' }, config);
            if (url.includes('/selection-context')) {
                return okAxios({
                    candidate_documents: {
                        'design-aa': [{
                            artifact_id: 'art-aa',
                            primary: true,
                            logical_path: 'outputs/aa18.cif',
                            download_url: '/api/artifacts/art-aa',
                        }],
                    },
                }, config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;
        globalThis.fetch = vi.fn(async () => new Response(AA18_CIF, { status: 200 })) as unknown as typeof fetch;

        let latestParams: Record<string, unknown> = {};
        function Harness() {
            const [params, setParams] = useState<Record<string, unknown>>({});
            latestParams = params;
            return (
                <QueryClientProvider client={makeQueryClient()}>
                    <BinderOperationEditor
                        sourceJobId="job-aa"
                        selectedDesignIds={['design-aa']}
                        inspectDesignId="design-aa"
                        onOpenJob={() => undefined}
                        editor={{
                            operation: 'fampnn',
                            mode: 'binder_design',
                            params,
                            onChange: setParams,
                        }}
                    />
                </QueryClientProvider>
            );
        }

        try {
            const { container, render } = mountDom(<Harness />);
            await render();
            await flush();

            const click3dAA18 = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === '3D click AA:18')!;
            expect(click3dAA18).toBeTruthy();
            await domAct(async () => { click3dAA18.click(); });

            const applyBtn = Array.from(container.querySelectorAll('button')).find((b) =>
                (b.textContent ?? '').includes('Use inspected author residues as'),
            )!;
            expect(applyBtn).toBeTruthy();
            await domAct(async () => { applyBtn.click(); });
            expect(latestParams.fixed_positions).toBe('AA:18');
        } finally {
            api.defaults.adapter = previousAdapter;
            globalThis.fetch = previousFetch;
        }
    });

    it('preserves insertion codes (A7A -> A:7A, never truncated to A7) and canonical chains in BindCraft2 hotspot normalization', () => {
        const chainResidues = [
            {
                id: 'A',
                residues: [{ resNum: 7 }, { resNum: 7, iCode: 'A' }, { resNum: 11 }],
            },
            {
                id: 'A1',
                residues: [{ resNum: 2 }],
            },
        ];
        expect(
            normalizeBc2HotspotTokens(
                [{ chains: 'A', hotspots: 'A7A, 11, A:-5, A1:2, 1:45' }],
                chainResidues,
            ),
        ).toEqual(['A:7A', 'A:11', 'A:-5', 'A1:2', '1:45']);
        expect(
            normalizeBc2HotspotTokens(
                [{ chains: 'A', hotspots: '7A' }],
                chainResidues,
            ),
        ).toEqual(['A:7A']);
    });
});

describe('Lane 5 (#4 UI & S1): OpenDDEStructureInspector stale-source guard, MODEL propagation, negative resnums, and insertion codes', () => {
    it('(S1) clears previous document and blocks Apply immediately while a replacement structure is loading', async () => {
        const oldPdb = 'ATOM      1  CA  ALA A  10      1.000   1.000   1.000  1.00 20.00           C\nEND\n';
        const newPdb = 'ATOM      1  CA  GLY B  20      2.000   2.000   2.000  1.00 20.00           C\nEND\n';
        let resolveNew!: (resp: Response) => void;
        const newPromise = new Promise<Response>((resolve) => { resolveNew = resolve; });

        const previousFetch = globalThis.fetch;
        globalThis.fetch = vi.fn(async (input: RequestInfo | URL) => {
            const url = String(input);
            if (url.includes('old.pdb')) return new Response(oldPdb, { status: 200 });
            if (url.includes('new.pdb')) return newPromise;
            return new Response('', { status: 404 });
        }) as unknown as typeof fetch;

        const onAddDistance = vi.fn();
        function Harness({ path }: { path: string }) {
            return (
                <OpenDDEStructureInspector
                    role="target"
                    path={path}
                    entityLegend={[{ entity: 1, id: 'E1', label: 'Target' }]}
                    onAddDistanceSiteConstraint={onAddDistance}
                />
            );
        }

        try {
            const { container, render } = mountDom(<Harness path="inputs/old.pdb" />);
            await render(<Harness path="inputs/old.pdb" />);
            await flush();

            const oldBtn = container.querySelector('button[data-residue-key="A:10"]') as HTMLButtonElement;
            expect(oldBtn).toBeTruthy();
            await domAct(async () => { oldBtn.click(); });
            expect(Array.from(container.querySelectorAll('button')).some((b) =>
                b.textContent === 'Add selected residues to distance constraint',
            )).toBe(true);

            // Switch to new.pdb while fetch is still pending
            await render(<Harness path="inputs/new.pdb" />);
            await flush(2);

            expect(container.textContent).toContain('Loading structure for Mol* inspection...');
            expect(container.querySelector('button[data-residue-key="A:10"]')).toBeNull();
            expect(Array.from(container.querySelectorAll('button')).some((b) =>
                b.textContent === 'Add selected residues to distance constraint',
            )).toBe(false);
            expect(onAddDistance).not.toHaveBeenCalled();

            // Resolve new.pdb -> only B:20 is rendered and applicable
            resolveNew(new Response(newPdb, { status: 200 }));
            await flush();

            expect(container.querySelector('button[data-residue-key="A:10"]')).toBeNull();
            const newBtn = container.querySelector('button[data-residue-key="B:20"]') as HTMLButtonElement;
            expect(newBtn).toBeTruthy();
            await domAct(async () => { newBtn.click(); });
            const applyBtn = Array.from(container.querySelectorAll('button')).find((b) =>
                b.textContent === 'Add selected residues to distance constraint',
            )!;
            await domAct(async () => { applyBtn.click(); });
            expect(onAddDistance).toHaveBeenCalledWith({ B: [1] }, ['B']);
        } finally {
            globalThis.fetch = previousFetch;
        }
    });

    it('(#4 UI) propagates opendde_target_model_number and opendde_motif_model_number and preserves negative resnums & insertion codes', async () => {
        expect(parseResidueKey('A:-5')).toEqual({ chain: 'A', resNum: -5, iCode: '' });
        expect(parseResidueKey('A:7A')).toEqual({ chain: 'A', resNum: 7, iCode: 'A' });
        expect(parseResidueKey('1:45')).toEqual({ chain: '1', resNum: 45, iCode: '' });
        expect(formatContigSpans(new Map([['A', [{ resNum: -5, iCode: '' }, { resNum: -4, iCode: '' }]]]))).toBe('10/A-5--4/10');
        expect(formatContigSpans(new Map([['A', [{ resNum: 7, iCode: '' }]]]))).toBe('10/A7/10');
        expect(formatContigSpans(new Map([['A', [{ resNum: 7, iCode: 'A' }]]]))).toBe('10/A7A/10');
        expect(
            formatContigSpans(
                new Map([['A', [{ resNum: 7, iCode: '' }, { resNum: 7, iCode: 'A' }]]]),
                new Map([['A', [{ resNum: 7, iCode: '' }, { resNum: 7, iCode: 'A' }, { resNum: 8, iCode: '' }]]]),
            ),
        ).toBe('10/A7/A7A/10');
        expect(
            formatContigSpans(
                new Map([['A', [{ resNum: 7, iCode: '' }, { resNum: 8, iCode: '' }]]]),
                new Map([['A', [{ resNum: 7, iCode: '' }, { resNum: 7, iCode: 'A' }, { resNum: 8, iCode: '' }]]]),
            ),
        ).toBe('10/A7/10/A8/10');

        const previousFetch = globalThis.fetch;
        globalThis.fetch = vi.fn(async () => new Response(MULTI_MODEL_NEGATIVE_ICODE_PDB, { status: 200 })) as unknown as typeof fetch;

        // 1. Target role: select Model 2 -> opendde_target_model_number: 2 + negative & insertion residues map to 1-based ordinals
        let latestTarget: Record<string, unknown> = {
            opendde_design_task: 'binder_design',
            opendde_target_structure_path: 'inputs/multi_target.pdb',
            opendde_target_lengths: '80',
        };
        function TargetHarness() {
            const [val, setVal] = useState<Record<string, unknown>>(latestTarget);
            latestTarget = val;
            return <OpenDDEBackboneDesignControls value={val} onChange={setVal} />;
        }

        // 2. Motif role: select Model 2 -> opendde_motif_model_number: 2 + motif contig keeps negative & insertion codes
        let latestMotif: Record<string, unknown> = {
            opendde_design_task: 'motif_scaffolding',
            opendde_motif_structure_path: 'inputs/multi_motif.pdb',
            opendde_target_lengths: '80',
        };
        function MotifHarness() {
            const [val, setVal] = useState<Record<string, unknown>>(latestMotif);
            latestMotif = val;
            return <OpenDDEBackboneDesignControls value={val} onChange={setVal} />;
        }

        try {
            const { container: targetContainer, render: renderTarget } = mountDom(
                <QueryClientProvider client={makeQueryClient()}><TargetHarness /></QueryClientProvider>,
            );
            await renderTarget();
            await flush();

            const targetModelSelect = targetContainer.querySelector('select[aria-label="OpenDDE inspected structure model"]') as HTMLSelectElement;
            expect(targetModelSelect).toBeTruthy();
            await domAct(async () => {
                targetModelSelect.value = '2';
                targetModelSelect.dispatchEvent(new Event('change', { bubbles: true }));
            });
            await flush();

            expect(latestTarget.opendde_target_model_number).toBe(2);
            const targetPayload = buildOpenDDEBackboneDesignPayload(hydrateOpenDDEBackboneDesignDraft(latestTarget));
            expect(targetPayload.opendde_target_model_number).toBe(2);

            const btnNeg5 = targetContainer.querySelector('button[data-residue-key="A:-5"]') as HTMLButtonElement;
            const btn7A = targetContainer.querySelector('button[data-residue-key="A:7A"]') as HTMLButtonElement;
            expect(btnNeg5).toBeTruthy();
            expect(btn7A).toBeTruthy();
            await domAct(async () => { btnNeg5.click(); });
            await domAct(async () => { btn7A.click(); });
            const addDistBtn = Array.from(targetContainer.querySelectorAll('button')).find((b) =>
                b.textContent === 'Add selected residues to distance constraint',
            )!;
            await domAct(async () => { addDistBtn.click(); });
            const dist = latestTarget.distance_constraint as { site?: Array<{ site?: Array<{ entity: number; positions: number[] }> }> };
            expect(dist.site?.[0]?.site).toEqual([{ entity: 1, positions: [1, 4] }]);
            expect(latestTarget.opendde_target_model_number).toBe(2);

            // Motif role
            const { container: motifContainer, render: renderMotif } = mountDom(
                <QueryClientProvider client={makeQueryClient()}><MotifHarness /></QueryClientProvider>,
            );
            await renderMotif();
            await flush();

            const motifModelSelect = motifContainer.querySelector('select[aria-label="OpenDDE inspected structure model"]') as HTMLSelectElement;
            expect(motifModelSelect).toBeTruthy();
            await domAct(async () => {
                motifModelSelect.value = '2';
                motifModelSelect.dispatchEvent(new Event('change', { bubbles: true }));
            });
            await flush();

            expect(latestMotif.opendde_motif_model_number).toBe(2);
            const motifPayload = buildOpenDDEBackboneDesignPayload(hydrateOpenDDEBackboneDesignDraft(latestMotif));
            expect(motifPayload.opendde_motif_model_number).toBe(2);

            for (const key of ['A:-5', 'A:-4', 'A:7', 'A:7A']) {
                const btn = motifContainer.querySelector(`button[data-residue-key="${key}"]`) as HTMLButtonElement;
                expect(btn).toBeTruthy();
                await domAct(async () => { btn.click(); });
            }
            const applyMotifBtn = Array.from(motifContainer.querySelectorAll('button')).find((b) =>
                b.textContent === 'Use selected residues in motif contig',
            )!;
            await domAct(async () => { applyMotifBtn.click(); });
            expect(latestMotif.opendde_motif_contig).toBe('10/A-5--4/10/A7/A7A/10');
            expect(buildOpenDDEBackboneDesignPayload(hydrateOpenDDEBackboneDesignDraft(latestMotif)).opendde_motif_model_number).toBe(2);

            // Changing target path resets stale opendde_target_model_number
            const targetPathInput = targetContainer.querySelector('input[aria-label="Target structure path"]') as HTMLInputElement;
            const nativeInputValueSetter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!;
            await domAct(async () => {
                nativeInputValueSetter.call(targetPathInput, 'inputs/other_target.pdb');
                targetPathInput.dispatchEvent(new Event('input', { bubbles: true }));
            });
            await flush();
            expect(latestTarget.opendde_target_model_number).toBeUndefined();
        } finally {
            globalThis.fetch = previousFetch;
        }
    });
});

describe('Lane 5 (#3): Multi-binder/multi-target entity indexing and author->ordinal mapping across round editors', () => {
    it('parses canonical, negative, and insertion-coded hotspots and maps target 2 to entity 4 without collapsing onto target 1', async () => {
        const chainResidues = [
            { id: 'T1', residues: [{ resNum: -5 }, { resNum: -4 }, { resNum: 7 }, { resNum: 7, iCode: 'A' }] },
            { id: 'T2', residues: [{ resNum: 10 }, { resNum: 11 }, { resNum: 12 }] },
        ];
        expect(parseHotspotResiduesByChain(['T1:-5', 'T1:7A', 'T2:11'], chainResidues)).toEqual([
            { chain: 'T1', positions: [1, 4] },
            { chain: 'T2', positions: [2] },
        ]);
        expect(parseHotspotResiduesByChain(['T1:-5--4'], chainResidues)).toEqual([
            { chain: 'T1', positions: [1, 2] },
        ]);

        let latest: OpenDDEBinderConstraintValue = {};
        function Harness() {
            const [val, setVal] = useState<OpenDDEBinderConstraintValue>({});
            latest = val;
            return (
                <OpenDDEBinderConstraintEditor
                    value={val}
                    onChange={(patch) => setVal((prev) => ({ ...prev, ...patch }))}
                    selectedHotspots={['T2:11']}
                    binderEntityIndices={[1, 2]}
                    targetEntityIndex={3}
                    targetChains={['T1', 'T2']}
                    targetChainResidues={chainResidues}
                />
            );
        }

        const { container, render } = mountDom(<Harness />);
        await render();

        const siteBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Use hotspots for site constraint')!;
        const tfgBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Use hotspots for TFG epitope')!;
        await domAct(async () => { siteBtn.click(); });
        await domAct(async () => { tfgBtn.click(); });

        // 2 binders = entities [1, 2]; Target 1 = entity 3; Target 2 = entity 4 (author 11 -> ordinal 2)
        expect(latest.distance_constraint?.site?.[0]?.source).toEqual([{ entity: 1 }, { entity: 2 }]);
        expect(latest.distance_constraint?.site?.[0]?.site).toEqual([{ entity: 4, positions: [2] }]);
        expect(latest.constraint?.epitope?.residues).toEqual([{ entity: 4, copy: 1, position: 2 }]);
    });

    it('passes explicit binderEntityIndices, targetEntityIndex, targetChains, and targetChainResidues from BinderSelectedControls', async () => {
        const layout = resolveSelectedOpenDDEEntityLayout({
            params: {},
            roleDocuments: [{ binder_chains: ['H', 'L'], target_chains: ['T1', 'T2'] }],
            inspectedChains: [
                { id: 'H', sequence: 'A', length: 1, residues: [{ chainId: 'H', resNum: 1, resName: 'ALA', aa: 'A' }] },
                { id: 'L', sequence: 'G', length: 1, residues: [{ chainId: 'L', resNum: 1, resName: 'GLY', aa: 'G' }] },
                { id: 'T1', sequence: 'SV', length: 2, residues: [{ chainId: 'T1', resNum: 100, resName: 'SER', aa: 'S' }, { chainId: 'T1', resNum: 101, resName: 'VAL', aa: 'V' }] },
                { id: 'T2', sequence: 'TD', length: 2, residues: [{ chainId: 'T2', resNum: 200, resName: 'THR', aa: 'T' }, { chainId: 'T2', resNum: 201, resName: 'ASP', aa: 'D' }] },
            ],
        });
        expect(layout.binderEntityIndices).toEqual([1, 2]);
        expect(layout.targetEntityIndex).toBe(3);
        expect(layout.targetChains).toEqual(['T1', 'T2']);
        expect(layout.targetChainResidues?.map((c) => c.id)).toEqual(['T1', 'T2']);

        const previousAdapter = api.defaults.adapter;
        const previousFetch = globalThis.fetch;
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/models/opendde') return okAxios(OPENDDE_CATALOG, config);
            if (url.includes('/api/designs/')) return okAxios({ id: 'design-4ch', job_id: 'job-4ch', pdb_path: 'outputs/4ch.cif' }, config);
            if (url.includes('/selection-context')) {
                return okAxios({
                    candidate_documents: {
                        'design-4ch': [{
                            artifact_id: 'art-4ch',
                            primary: true,
                            logical_path: 'outputs/4ch.cif',
                            download_url: '/api/artifacts/art-4ch',
                            binder_chains: ['H', 'L'],
                            target_chains: ['T1', 'T2'],
                        }],
                    },
                }, config);
            }
            return okAxios({}, config);
        }) as AxiosAdapter;
        globalThis.fetch = vi.fn(async () => new Response(TWO_BINDER_TWO_TARGET_CIF, { status: 200 })) as unknown as typeof fetch;

        let latestParams: Record<string, unknown> = { opendde_checkpoint: 'opendde_v2', opendde_enable_tf32: true };
        function Harness() {
            const [params, setParams] = useState<Record<string, unknown>>(latestParams);
            latestParams = params;
            return (
                <QueryClientProvider client={makeQueryClient()}>
                    <BinderOperationEditor
                        sourceJobId="job-4ch"
                        selectedDesignIds={['design-4ch']}
                        inspectDesignId="design-4ch"
                        onOpenJob={() => undefined}
                        editor={{
                            operation: 'predict_opendde',
                            mode: 'complex',
                            params,
                            onChange: setParams,
                        }}
                    />
                </QueryClientProvider>
            );
        }

        try {
            const { container, render } = mountDom(<Harness />);
            await render();
            await flush();

            const clickT2_201 = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === '3D click T2:201')!;
            expect(clickT2_201).toBeTruthy();
            await domAct(async () => { clickT2_201.click(); });

            const settingsTab = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Settings')!;
            await domAct(async () => { settingsTab.click(); });

            const siteBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Use hotspots for site constraint')!;
            const tfgBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Use hotspots for TFG epitope')!;
            await domAct(async () => { siteBtn.click(); });
            await domAct(async () => { tfgBtn.click(); });

            const dist = latestParams.distance_constraint as { site?: Array<{ source?: Array<{ entity: number }>; site?: Array<{ entity: number; positions: number[] }> }> };
            const tfg = latestParams.constraint as { epitope?: { residues?: Array<{ entity: number; copy: number; position: number }> } };
            expect(dist.site?.[0]?.source).toEqual([{ entity: 1 }, { entity: 2 }]);
            expect(dist.site?.[0]?.site).toEqual([{ entity: 4, positions: [2] }]);
            expect(tfg.epitope?.residues).toEqual([{ entity: 4, copy: 1, position: 2 }]);
        } finally {
            api.defaults.adapter = previousAdapter;
            globalThis.fetch = previousFetch;
        }
    });

    it('passes targetChainResidues from BindCraft2WorkspacePanel into BinderRoundSettings so author residue 11 maps to ordinal 2', async () => {
        const previousAdapter = api.defaults.adapter;
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/models/opendde') return okAxios(OPENDDE_CATALOG, config);
            if (url === '/api/models/fampnn') return okAxios(FAMPNN_CATALOG, config);
            return okAxios({}, config);
        }) as AxiosAdapter;

        const activeChains: Chain[] = [
            {
                id: 'A',
                sequence: 'AGSV',
                length: 4,
                residues: [
                    { chainId: 'A', resNum: 10, resName: 'ALA', aa: 'A' },
                    { chainId: 'A', resNum: 11, resName: 'GLY', aa: 'G' },
                    { chainId: 'A', resNum: 12, resName: 'SER', aa: 'S' },
                    { chainId: 'A', resNum: 12, iCode: 'A', resName: 'VAL', aa: 'V' },
                ],
            },
        ];

        let latestRoundDraft: Record<string, unknown> = {
            binder_round: {
                schema_version: 1,
                enabled: true,
                binder_chains: [],
                target_chains: [],
                sequence_design: { model_id: 'fampnn', params: {} },
                prediction: { model_id: 'opendde', params: { opendde_checkpoint: 'opendde_v2', opendde_enable_tf32: true } },
            },
            binder_round_drafts: {},
        };

        function Harness() {
            const [roundDraft, setRoundDraft] = useState<Record<string, unknown>>(latestRoundDraft);
            const [initialInvocationDraft, setInitialInvocationDraft] = useState<InitialInvocationDraft>({
                enabled: true,
                stages: [],
            });
            latestRoundDraft = roundDraft;
            const controller = {
                onBack: vi.fn(),
                onOpenNativeRoute: vi.fn(),
                onLoadTemplate: undefined,
                retainedDraft: {},
                setRetainedDraft: vi.fn(),
                roundDraft,
                setRoundDraft,
                initialInvocationDraft,
                setInitialInvocationDraft,
                legacyBinderRoundMode: true,
                setLegacyBinderRoundMode: vi.fn(),
                deNovoGenerator: 'bindcraft2',
                selectDeNovoGenerator: vi.fn(),
                authoringDraft: {},
                openNativeRoute: vi.fn(),
                jobName: 'bc2_ordinal_test',
                setJobName: vi.fn(),
                showTemplateManager: false,
                setShowTemplateManager: vi.fn(),
                refinement: { isRefinementMode: false },
                target: {
                    parsedChains: activeChains,
                    activeTargetModel: { index: 0, modelNumber: 1, label: 'Model 1', chains: activeChains, content: '' },
                },
                bc2: {
                    bc2Settings: {
                        targets: [{ name: 'antigen', target_path: 'inputs/t.pdb', chains: 'A', hotspots: 'A:11,A12A' }],
                    },
                    setBc2Settings: vi.fn(),
                    bc2Inventory: null,
                    bc2Section: 'campaign',
                    setBc2Section: vi.fn(),
                    bc2LaunchAvailable: true,
                    bc2DiscoveryError: null,
                    bc2SubmitError: null,
                    setBc2SubmitError: vi.fn(),
                    bc2ErrorLocation: null,
                    setBc2ErrorLocation: vi.fn(),
                    setBc2Preview: vi.fn(),
                    bc2PreviewBusy: false,
                    setBc2PreviewBusy: vi.fn(),
                    previewAttempts: { current: { begin: () => 1, isCurrent: () => true } },
                    templateIntent: 'browse',
                    setTemplateIntent: vi.fn(),
                    incompatibleTemplate: null,
                    setIncompatibleTemplate: vi.fn(),
                    keepLibraryOpen: { current: false },
                    pendingNativeRoute: null,
                    setPendingNativeRoute: vi.fn(),
                    nativeScaffoldHandoff: false,
                    setNativeScaffoldHandoff: vi.fn(),
                    requestedBc2Settings: {},
                    currentBc2Request: { current: { identity: '', revision: 0 } },
                    activeBc2Preview: null,
                    bc2InitialSources: {},
                },
                submission: {
                    submitMutation: { isPending: false, mutateAsync: vi.fn() },
                    bc2CampaignRequest: { params: {} },
                },
            } as unknown as AntibodyDenovoController;
            return (
                <QueryClientProvider client={makeQueryClient()}>
                    <BindCraft2WorkspacePanel controller={controller} />
                </QueryClientProvider>
            );
        }

        try {
            const { container, render } = mountDom(<Harness />);
            await render();
            await flush();

            const siteBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Use hotspots for site constraint')!;
            expect(siteBtn).toBeTruthy();
            await domAct(async () => { siteBtn.click(); });

            const roundPred = (latestRoundDraft.binder_round as { prediction: { params: { distance_constraint?: { site?: Array<{ site?: Array<{ entity: number; positions: number[] }> }> } } } }).prediction.params;
            // Author residue 11 -> ordinal 2, insertion-coded A12A -> ordinal 4 (NOT raw 11 and NOT 12 -> ordinal 3)
            expect(roundPred.distance_constraint?.site?.[0]?.site).toEqual([{ entity: 2, positions: [2, 4] }]);
        } finally {
            api.defaults.adapter = previousAdapter;
        }
    });

    it('honors explicit binder_chains and target_chains overrides in BinderRoundSettings', async () => {
        const previousAdapter = api.defaults.adapter;
        api.defaults.adapter = (async (config) => {
            const url = String(config.url ?? '');
            if (url === '/api/models/opendde') return okAxios(OPENDDE_CATALOG, config);
            if (url === '/api/models/fampnn') return okAxios(FAMPNN_CATALOG, config);
            return okAxios({}, config);
        }) as AxiosAdapter;

        let latest: Record<string, unknown> = {
            selected_residues: ['T2:11'],
            binder_round: {
                schema_version: 1,
                enabled: true,
                binder_chains: ['H', 'L'],
                target_chains: ['T1', 'T2'],
                sequence_design: { model_id: 'fampnn', params: {} },
                prediction: { model_id: 'opendde', params: { opendde_checkpoint: 'opendde_v2' } },
            },
            binder_round_drafts: {},
        };
        function Harness() {
            const [vals, setVals] = useState<Record<string, unknown>>(latest);
            latest = vals;
            return (
                <QueryClientProvider client={makeQueryClient()}>
                    <BinderRoundSettings
                        values={vals}
                        onChange={(draft) => setVals((prev) => ({ ...prev, ...draft }))}
                        targetChainResidues={[
                            { id: 'T1', residues: [{ resNum: 10 }, { resNum: 11 }] },
                            { id: 'T2', residues: [{ resNum: 10 }, { resNum: 11 }] },
                        ]}
                    />
                </QueryClientProvider>
            );
        }

        try {
            const { container, render } = mountDom(<Harness />);
            await render();
            await flush();

            const siteBtn = Array.from(container.querySelectorAll('button')).find((b) => b.textContent === 'Use hotspots for site constraint')!;
            await domAct(async () => { siteBtn.click(); });
            const roundPred = (latest.binder_round as { prediction: { params: { distance_constraint?: { site?: Array<{ source?: Array<{ entity: number }>; site?: Array<{ entity: number; positions: number[] }> }> } } } }).prediction.params;
            expect(roundPred.distance_constraint?.site?.[0]?.source).toEqual([{ entity: 1 }, { entity: 2 }]);
            expect(roundPred.distance_constraint?.site?.[0]?.site).toEqual([{ entity: 4, positions: [2] }]);
        } finally {
            api.defaults.adapter = previousAdapter;
        }
    });
});

describe('Lane 5 (R1): BinderInvocationPlan preserves chains independently of scope on Input source change', () => {
    it('preserves stage.input.chains when scope is absent and when scope is present', async () => {
        const previousAdapter = api.defaults.adapter;
        api.defaults.adapter = (async (config) => okAxios({ id: 'generic', params: [] }, config)) as AxiosAdapter;

        const initialStages: InvocationDraftStage[] = [
            {
                enabled: true,
                drafts: {},
                stage: {
                    id: 'stage-seq-1',
                    kind: 'sequence_design',
                    input: { selected: true },
                    models: [newInvocation('fampnn', {})],
                },
            },
            {
                enabled: true,
                drafts: {},
                stage: {
                    id: 'stage-pred-2',
                    kind: 'prediction',
                    // Intentionally NO scope property on stage.input
                    input: { selected: true, chains: ['H', 'A'] },
                    models: [newInvocation('opendde', {})],
                },
            },
        ];
        let latestStages: InvocationDraftStage[] = initialStages;

        function Harness() {
            const [stages, setStages] = useState<InvocationDraftStage[]>(initialStages);
            latestStages = stages;
            return (
                <QueryClientProvider client={makeQueryClient()}>
                    <BinderInvocationPlan stages={stages} onChange={setStages} />
                </QueryClientProvider>
            );
        }

        try {
            const { container, render } = mountDom(<Harness />);
            await render();
            await flush();

            const stage2InputSelect = container.querySelector('select[aria-label="Stage 2 input"]') as HTMLSelectElement;
            expect(stage2InputSelect).toBeTruthy();

            // Switch Input source to Stage 1 all outputs while scope is absent
            await domAct(async () => {
                stage2InputSelect.value = 'stage-seq-1:';
                stage2InputSelect.dispatchEvent(new Event('change', { bubbles: true }));
            });
            expect(latestStages[1].stage.input).toEqual({
                stage_id: 'stage-seq-1',
                chains: ['H', 'A'],
            });
            expect('scope' in latestStages[1].stage.input).toBe(false);

            // Switch back to selected results -> chains still preserved without scope
            await domAct(async () => {
                stage2InputSelect.value = '';
                stage2InputSelect.dispatchEvent(new Event('change', { bubbles: true }));
            });
            expect(latestStages[1].stage.input).toEqual({
                selected: true,
                chains: ['H', 'A'],
            });

            // Now set scope explicitly and switch Input source again -> both scope and chains preserved
            const stage2ScopeSelect = container.querySelector('select[aria-label="Stage 2 scope"]') as HTMLSelectElement;
            await domAct(async () => {
                stage2ScopeSelect.value = 'whole_composition';
                stage2ScopeSelect.dispatchEvent(new Event('change', { bubbles: true }));
            });
            await domAct(async () => {
                stage2InputSelect.value = 'stage-seq-1:';
                stage2InputSelect.dispatchEvent(new Event('change', { bubbles: true }));
            });
            expect(latestStages[1].stage.input).toEqual({
                stage_id: 'stage-seq-1',
                scope: 'whole_composition',
                chains: ['H', 'A'],
            });
        } finally {
            api.defaults.adapter = previousAdapter;
        }
    });
});
