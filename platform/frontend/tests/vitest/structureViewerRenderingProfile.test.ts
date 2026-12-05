import { beforeEach, describe, expect, it, vi } from 'vitest';
import { CIF } from 'molstar/lib/mol-io/reader/cif';
import { trajectoryFromMmCIF } from 'molstar/lib/mol-model-formats/structure/mmcif';
import { Queries, Structure, StructureElement, StructureSelection } from 'molstar/lib/mol-model/structure';
import { StructureQuery } from 'molstar/lib/mol-model/structure/query/query';
import { StateTransforms } from 'molstar/lib/mol-plugin-state/transforms';
import { Color } from 'molstar/lib/mol-util/color/color';

import {
    createStructureSceneState,
    createViewerSnapshot,
    resolveSceneRenderingProfile,
    restoreViewerSnapshot,
    type StructureRenderingProfile,
    type StructureSceneStateInput,
} from '../../src/structureViewer/contracts/sceneState';
import type { MDSceneState } from '../../src/structureViewer/contracts/mdTrajectory';

interface MockReprEntry {
    cell: {
        transform: { ref: string; params?: Record<string, unknown>; tags?: string[] };
        state: { isHidden: boolean };
        obj?: { data: { sourceData: Structure } };
    };
}

interface MockComponentEntry {
    key: string;
    cell: {
        transform: { ref: string; params?: Record<string, unknown> };
        state: { isHidden: boolean };
    };
    representations: MockReprEntry[];
}

interface MockStructureEntry {
    cell: { obj?: { data: Structure } };
    components: MockComponentEntry[];
}

interface RecordedOverpaint {
    targetRef: string;
    params: { layers: Array<{ bundle: StructureElement.Bundle; color: Color; clear: boolean }> };
}

const mockState = vi.hoisted(() => ({
    presets: [] as Array<{ preset: string; representationPreset?: string }>,
    structures: [] as MockStructureEntry[],
    nextStructuresOnPreset: [] as MockStructureEntry[],
    overpaints: [] as RecordedOverpaint[],
}));

vi.mock('../../src/structureViewer/runtime/createDirectMolstarEngineOwner', () => ({
    createDirectMolstarEngineOwner: () => ({
        initialize: async () => ({
            status: 'ok' as const,
            generation: 1,
            plugin: {
                commands: { dispatch: async () => undefined },
                canvas3d: {
                    props: { camera: { mode: 'perspective' } },
                    setProps: () => undefined,
                    camera: {
                        state: { target: [0, 0, 0], position: [0, 0, 10], up: [0, 1, 0], radius: 5 },
                        setState: () => undefined,
                    },
                    requestCameraReset: () => undefined,
                },
                behaviors: {
                    interaction: {
                        click: { subscribe: () => ({ unsubscribe: () => undefined }) },
                    },
                },
                managers: {
                    interactivity: { setProps: () => undefined },
                    lociLabels: { addProvider: () => undefined, removeProvider: () => undefined },
                    camera: { focusLoci: () => undefined },
                    structure: {
                        hierarchy: {
                            current: {
                                get structures() {
                                    return mockState.structures;
                                },
                            },
                        },
                        selection: {
                            getLoci: (root: Structure) => StructureElement.Loci.none(root),
                            fromLoci: () => undefined,
                        },
                        measurement: { state: { distances: [], angles: [], dihedrals: [] } },
                    },
                },
                state: {
                    data: {
                        select: () => [],
                        build: () => {
                            const pending: RecordedOverpaint[] = [];
                            return {
                                to: (ref: string) => ({
                                    apply: (transformer: unknown, params: unknown) => {
                                        if (transformer === StateTransforms.Representation.OverpaintStructureRepresentation3DFromBundle) {
                                            pending.push({
                                                targetRef: ref,
                                                params: params as RecordedOverpaint['params'],
                                            });
                                        }
                                    },
                                    update: () => undefined,
                                }),
                                delete: () => undefined,
                                commit: async () => {
                                    mockState.overpaints.push(...pending);
                                },
                            };
                        },
                    },
                },
                builders: {
                    data: {
                        download: async () => ({}),
                        rawData: async () => ({}),
                    },
                    structure: {
                        parseTrajectory: async () => ({}),
                        hierarchy: {
                            applyPreset: async (_trajectory: unknown, preset: string, params: { representationPreset?: string }) => {
                                mockState.presets.push({ preset, representationPreset: params.representationPreset });
                                if (mockState.nextStructuresOnPreset.length > 0) {
                                    mockState.structures.push(...mockState.nextStructuresOnPreset);
                                    mockState.nextStructuresOnPreset = [];
                                }
                            },
                        },
                    },
                },
                clear: async () => {
                    mockState.structures.length = 0;
                },
            },
        }),
        dispose: () => undefined,
    }),
}));

import { MolstarDirectAdapter, queryLoci } from '../../src/structureViewer/adapters/MolstarDirectAdapter';

const SHA = 'a'.repeat(64);

const makeMdState = (): MDSceneState => ({
    activeReplica: 0,
    replicas: [{
        replica: 0,
        topologyArtifactId: 'topo-0',
        trajectoryArtifactId: 'traj-0',
        atomOrderIdentity: 'atom-order-v1',
        topologySha256: SHA,
        trajectorySha256: 'b'.repeat(64),
        trajectoryFormat: 'xtc',
        topologyFormat: 'mmcif',
    }],
    playbackCapability: { supported: true },
    playback: { state: 'paused', framesPerSecond: 15 },
});

const makeSceneInput = (overrides: Partial<StructureSceneStateInput> = {}): StructureSceneStateInput => ({
    ref: { viewerId: 'viewer-1', sceneId: 'scene-1', generation: 1 },
    documents: [{
        documentId: 'primary',
        sourceKind: 'mmcif',
        sourceUrl: 'https://example.invalid/complex.cif',
        contentSha256: SHA,
    }],
    activeDocumentId: 'primary',
    provenance: { createdBy: 'unit-test', createdAt: '2026-12-05T00:00:00Z' },
    ...overrides,
});

const PROTEIN_GTP_MG_CIF = [
    'data_complex',
    'loop_',
    '_entity.id',
    '_entity.type',
    '1 polymer',
    '2 non-polymer',
    '3 non-polymer',
    '4 water',
    'loop_',
    '_entity_poly.entity_id',
    '_entity_poly.type',
    '1 polypeptide(L)',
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
    'ATOM 1 N N . ALA A 1 1 ? 0.000 0.000 0.000 1.00 92.0 1 ALA A N 1',
    'ATOM 2 CA CA . ALA A 1 1 ? 1.500 0.000 0.000 1.00 94.0 1 ALA A CA 1',
    'ATOM 3 CA CA . GLY A 1 2 ? 25.000 0.000 0.000 1.00 88.0 2 GLY A CA 1',
    'HETATM 4 PG PG . GTP B 2 . ? 3.200 0.000 0.000 1.00 85.0 501 GTP B PG 1',
    'HETATM 5 O1G O1G . GTP B 2 . ? 4.400 0.000 0.000 1.00 84.0 501 GTP B O1G 1',
    'HETATM 6 MG MG . MG C 3 . ? 3.500 1.600 0.000 1.00 90.0 502 MG C MG 1',
    'HETATM 7 O O . HOH D 4 . ? 1.500 2.000 0.000 1.00 50.0 601 HOH D O 1',
].join('\n');

async function parseComplexStructure(): Promise<Structure> {
    const parsed = await CIF.parseText(PROTEIN_GTP_MG_CIF).run();
    expect(parsed.isError).toBe(false);
    if (parsed.isError) throw new Error(parsed.message);
    const trajectory = await trajectoryFromMmCIF(parsed.result.blocks[0]!).run();
    return Structure.ofModel(trajectory.representative);
}

function subStructureForChain(root: Structure, authAsymId: string): Structure {
    const q = Queries.generators.atoms({
        chainTest: (ctx) => ctx.element.unit.model.atomicHierarchy.chains.auth_asym_id.value(
            ctx.element.unit.model.atomicHierarchy.chainAtomSegments.index[ctx.element.element],
        ) === authAsymId,
    });
    return StructureSelection.unionStructure(StructureQuery.run(q, root));
}

beforeEach(() => {
    mockState.presets.length = 0;
    mockState.structures.length = 0;
    mockState.nextStructuresOnPreset.length = 0;
    mockState.overpaints.length = 0;
});

describe('resolveSceneRenderingProfile and sceneState validation', () => {
    it('defaults non-MD static scenes to polymer-and-ligand and MD scenes to auto', () => {
        expect(resolveSceneRenderingProfile({})).toBe('polymer-and-ligand');
        expect(resolveSceneRenderingProfile({ renderingProfile: undefined })).toBe('polymer-and-ligand');
        expect(resolveSceneRenderingProfile({ molecularDynamics: makeMdState() })).toBe('auto');
    });

    it('honors explicit renderingProfile overrides for both static and MD scenes', () => {
        const profiles: readonly StructureRenderingProfile[] = [
            'polymer-cartoon',
            'polymer-and-ligand',
            'atomic-detail',
            'auto',
        ];
        const md = makeMdState();
        for (const profile of profiles) {
            expect(resolveSceneRenderingProfile({ renderingProfile: profile })).toBe(profile);
            expect(resolveSceneRenderingProfile({ molecularDynamics: md, renderingProfile: profile })).toBe(profile);
        }
    });

    it('accepts all supported renderingProfile values in createStructureSceneState and rejects invalid values', () => {
        const validProfiles: ReadonlyArray<StructureRenderingProfile | undefined> = [
            undefined,
            'polymer-cartoon',
            'polymer-and-ligand',
            'atomic-detail',
            'auto',
        ];
        for (const renderingProfile of validProfiles) {
            const result = createStructureSceneState(makeSceneInput({ renderingProfile }));
            expect(result.status).toBe('ok');
            if (result.status === 'ok') {
                expect(result.value.renderingProfile).toBe(renderingProfile);
            }
        }

        const invalid = createStructureSceneState(
            makeSceneInput({ renderingProfile: 'coarse-surface' as unknown as StructureRenderingProfile }),
        );
        expect(invalid).toMatchObject({
            status: 'unsupported',
            capability: 'scene-rendering',
        });
    });

    it('preserves polymer-and-ligand across viewer snapshot creation and restoration', () => {
        const created = createStructureSceneState(makeSceneInput({ renderingProfile: 'polymer-and-ligand' }));
        expect(created.status).toBe('ok');
        if (created.status !== 'ok') return;

        const snapshot = createViewerSnapshot(created.value, {
            adapterVersion: '2',
            capturedAt: '2026-12-05T00:00:00Z',
        });
        const restored = restoreViewerSnapshot(snapshot, [{ documentId: 'primary', contentSha256: SHA }]);
        expect(restored.status).toBe('ok');
        if (restored.status === 'ok') {
            expect(restored.value.renderingProfile).toBe('polymer-and-ligand');
        }
    });
});

describe('MolstarDirectAdapter polymer-and-ligand preset, interface contacts, and multi-component overpaint', () => {
    it('passes polymer-and-ligand to applyPreset by default for static scenes and honors explicit overrides', async () => {
        const adapter = new MolstarDirectAdapter();
        const host = document.createElement('div');
        await adapter.mount(host);

        await adapter.loadScene([{
            id: 'primary',
            url: 'https://example.invalid/complex.cif',
            format: 'mmcif',
        }], {});
        await adapter.loadScene([{
            id: 'primary',
            url: 'https://example.invalid/complex.cif',
            format: 'mmcif',
        }], { renderingProfile: 'polymer-cartoon' });
        await adapter.loadScene([{
            id: 'primary',
            url: 'https://example.invalid/complex.cif',
            format: 'mmcif',
        }], { renderingProfile: 'atomic-detail' });

        expect(mockState.presets).toEqual([
            { preset: 'default', representationPreset: 'polymer-and-ligand' },
            { preset: 'default', representationPreset: 'polymer-cartoon' },
            { preset: 'default', representationPreset: 'atomic-detail' },
        ]);
        adapter.dispose();
    });

    it('keeps ligands (GTP) and ions (Mg2+) in getInterfaceResidues and overpaints polymer, ligand, and ion representations', async () => {
        const root = await parseComplexStructure();
        const polymerStruct = subStructureForChain(root, 'A');
        const ligandStruct = subStructureForChain(root, 'B');
        const ionStruct = subStructureForChain(root, 'C');

        mockState.nextStructuresOnPreset = [{
            cell: { obj: { data: root } },
            components: [
                {
                    key: 'structure-component-static-polymer',
                    cell: { transform: { ref: 'comp-polymer', params: { type: { name: 'static', params: 'polymer' } } }, state: { isHidden: false } },
                    representations: [{
                        cell: {
                            transform: { ref: 'repr-polymer', params: { type: { name: 'cartoon', params: { alpha: 1 } } }, tags: ['polymer'] },
                            state: { isHidden: false },
                            obj: { data: { sourceData: polymerStruct } },
                        },
                    }],
                },
                {
                    key: 'structure-component-static-ligand',
                    cell: { transform: { ref: 'comp-ligand', params: { type: { name: 'static', params: 'ligand' } } }, state: { isHidden: false } },
                    representations: [{
                        cell: {
                            transform: { ref: 'repr-ligand', params: { type: { name: 'ball-and-stick', params: { alpha: 1 } } }, tags: ['ligand'] },
                            state: { isHidden: false },
                            obj: { data: { sourceData: ligandStruct } },
                        },
                    }],
                },
                {
                    key: 'structure-component-static-ion',
                    cell: { transform: { ref: 'comp-ion', params: { type: { name: 'static', params: 'ion' } } }, state: { isHidden: false } },
                    representations: [{
                        cell: {
                            transform: { ref: 'repr-ion', params: { type: { name: 'ball-and-stick', params: { alpha: 1 } } }, tags: ['ion'] },
                            state: { isHidden: false },
                            obj: { data: { sourceData: ionStruct } },
                        },
                    }],
                },
            ],
        }];

        const adapter = new MolstarDirectAdapter();
        const host = document.createElement('div');
        await adapter.mount(host);
        await adapter.loadScene([{
            id: 'primary',
            url: 'https://example.invalid/complex.cif',
            format: 'mmcif',
        }], {});

        // Interface <4.5 A must include polymer A:1, ligand GTP B:501, and ion MG C:502 (and exclude far A:2 and water D:601)
        const contacts = adapter.getInterfaceResidues(4.5);
        expect(contacts.map((c) => `${c.authAsymId}:${c.authSeqId}`)).toEqual(['A:1', 'B:501', 'C:502']);
        expect(contacts.find((c) => c.authAsymId === 'A')?.partnerChains).toEqual(['B', 'C']);
        expect(contacts.find((c) => c.authAsymId === 'B')?.partnerChains).toEqual(['A', 'C']);
        expect(contacts.find((c) => c.authAsymId === 'C')?.partnerChains).toEqual(['A', 'B']);

        // queryLoci matches ligand/ion entries returned by getInterfaceResidues (including labelSeqId = 0 for mmCIF '.')
        for (const entry of contacts) {
            const loci = queryLoci([{
                struct_asym_id: entry.labelAsymId,
                auth_asym_id: entry.authAsymId,
                start_residue_number: entry.labelSeqId,
                end_residue_number: entry.labelSeqId,
                start_auth_residue_number: entry.authSeqId,
                end_auth_residue_number: entry.authSeqId,
            }], root);
            expect(StructureElement.Loci.size(loci)).toBeGreaterThan(0);
        }

        // Apply Interface <4.5 A coloring: rose (#f43f5e) on interface contacts, slate (#475569) on non-interface
        const rose = Color.fromHexStyle('#f43f5e');
        const slate = Color.fromHexStyle('#475569');
        await adapter.applyPresentation({
            nonSelectedColor: '#475569',
            colorSelections: contacts.map((entry) => ({
                document_id: entry.documentId,
                struct_asym_id: entry.labelAsymId,
                auth_asym_id: entry.authAsymId,
                start_residue_number: entry.labelSeqId,
                end_residue_number: entry.labelSeqId,
                start_auth_residue_number: entry.authSeqId,
                end_auth_residue_number: entry.authSeqId,
                color: '#f43f5e',
            })),
        });

        // All three component representations (polymer, ligand, ion) must receive filtered overpaint layers
        expect(mockState.overpaints.map((o) => o.targetRef)).toEqual(['repr-polymer', 'repr-ligand', 'repr-ion']);

        const polymerPaint = mockState.overpaints.find((o) => o.targetRef === 'repr-polymer')!;
        expect(polymerPaint.params.layers.map((l) => l.color).sort((a, b) => a - b)).toEqual([slate, rose].sort((a, b) => a - b));

        const ligandPaint = mockState.overpaints.find((o) => o.targetRef === 'repr-ligand')!;
        expect(ligandPaint.params.layers).toHaveLength(1);
        expect(ligandPaint.params.layers[0]!.color).toBe(rose);
        expect(StructureElement.Loci.size(StructureElement.Bundle.toLoci(ligandPaint.params.layers[0]!.bundle, root))).toBe(2);

        const ionPaint = mockState.overpaints.find((o) => o.targetRef === 'repr-ion')!;
        expect(ionPaint.params.layers).toHaveLength(1);
        expect(ionPaint.params.layers[0]!.color).toBe(rose);
        expect(StructureElement.Loci.size(StructureElement.Bundle.toLoci(ionPaint.params.layers[0]!.bundle, root))).toBe(1);

        // By Chain coloring overpaints polymer, ligand, and ion components with their respective chain colors
        mockState.overpaints.length = 0;
        const chainAColor = Color.fromHexStyle('#3b82f6');
        const chainBColor = Color.fromHexStyle('#10b981');
        const chainCColor = Color.fromHexStyle('#f59e0b');
        await adapter.applyPresentation({
            colorSelections: [
                { document_id: 'primary', auth_asym_id: 'A', color: '#3b82f6' },
                { document_id: 'primary', auth_asym_id: 'B', color: '#10b981' },
                { document_id: 'primary', auth_asym_id: 'C', color: '#f59e0b' },
            ],
        });
        expect(mockState.overpaints.map((o) => o.targetRef)).toEqual(['repr-polymer', 'repr-ligand', 'repr-ion']);
        expect(mockState.overpaints.find((o) => o.targetRef === 'repr-polymer')!.params.layers.map((l) => l.color)).toEqual([chainAColor]);
        expect(mockState.overpaints.find((o) => o.targetRef === 'repr-ligand')!.params.layers.map((l) => l.color)).toEqual([chainBColor]);
        expect(mockState.overpaints.find((o) => o.targetRef === 'repr-ion')!.params.layers.map((l) => l.color)).toEqual([chainCColor]);

        // capturePresentation also handles carbohydrate representations emitted by polymer-and-ligand
        mockState.structures[0]!.components.push({
            key: 'structure-component-static-branched',
            cell: { transform: { ref: 'comp-branched', params: { type: { name: 'static', params: 'branched' } } }, state: { isHidden: false } },
            representations: [{
                cell: {
                    transform: { ref: 'repr-carb', params: { type: { name: 'carbohydrate', params: { alpha: 1 } } }, tags: ['branched-snfg-3d'] },
                    state: { isHidden: false },
                    obj: { data: { sourceData: ligandStruct } },
                },
            }],
        });
        const captured = adapter.capturePresentation();
        expect(captured.status).toBe('ok');
        if (captured.status === 'ok') {
            expect(captured.value.representations?.map((r) => r.kind)).toEqual([
                'cartoon',
                'ball-and-stick',
                'ball-and-stick',
                'carbohydrate',
            ]);
        }

        adapter.dispose();
    });
});
