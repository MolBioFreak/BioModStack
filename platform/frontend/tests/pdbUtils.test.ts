import assert from 'node:assert/strict';
import test from 'node:test';

import {
    detectStructureFormat,
    findResidueByAuthorNumber,
    findResidueBySeqIndex,
    formatResidueDisplay,
    formatSelectedResidues,
    getModelByNumber,
    parseMmCIF,
    parsePDB,
    parsePDBFile,
    parseResidueString,
    parseStructureContent,
    parseStructureFile,
    residueKey,
    type Chain,
} from '../src/utils/pdbUtils';

const SAMPLE_PDB = [
    'HEADER    TEST PROTEIN                            30-NOV-26   1TST',
    'TITLE     SYNTHETIC ANTIBODY FRAGMENT',
    'TITLE    2 WITH INSERTION CODES',
    'MODEL        1',
    'ATOM      1  N   MET A  -1       1.000   2.000   3.000  1.00 20.00           N',
    'ATOM      2  CA  MET A  -1       2.000   2.000   3.000  1.00 20.00           C',
    'ATOM      3  CA  ALA A  10       3.000   2.000   3.000  1.00 20.00           C',
    'ATOM      4  CA BSER A 100       4.000   2.000   3.000  0.40 20.00           C',
    'ATOM      5  CA AGLY A 100       4.100   2.000   3.000  0.60 20.00           C',
    'ATOM      6  CA  TYR A 100A      5.000   2.000   3.000  1.00 20.00           C',
    'HETATM    7  CA  MSE A 101       6.000   2.000   3.000  1.00 20.00           C',
    'HETATM    8  O   HOH A 500       9.000   9.000   9.000  1.00 30.00           O',
    'ENDMDL',
    'MODEL        2',
    'ATOM      1  CA  VAL B   5       1.000   1.000   1.000  1.00 15.00           C',
    'ATOM      2  CA  LYS B   6       2.000   1.000   1.000  1.00 15.00           C',
    'ENDMDL',
    'END',
].join('\n');

const MULTI_CHAIN_MMCIF = [
    'data_8XYZ',
    '_struct.title',
    ';Cryo-EM complex with multi-character',
    'author chain identifiers',
    ';',
    '#',
    'loop_',
    '_atom_site.group_PDB',
    '_atom_site.id',
    '_atom_site.type_symbol',
    '_atom_site.label_atom_id',
    '_atom_site.label_alt_id',
    '_atom_site.label_comp_id',
    '_atom_site.label_asym_id',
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
    '_atom_site.pdbx_PDB_model_num',
    'ATOM 1 N N . MET A 1 ? 1.0 2.0 3.0 1.0 10.0 -2 MET AA 1',
    'ATOM 2 CA CA . MET A 1 ? 1.5 2.0 3.0 1.0 10.0 -2 MET AA 1',
    'ATOM 3 CA CA . GLY A 2 ? 2.0 2.0 3.0 1.0 10.0 100 GLY AA 1',
    'ATOM 4 CA CA . TYR A 3 A 3.0 2.0 3.0 1.0 10.0 100 TYR AA 1',
    'ATOM 5 CA CA . TRP A 4 B 4.0 2.0 3.0 1.0 10.0 100 TRP AA 1',
    'HETATM 6 CA CA . MSE A 5 ? 5.0 2.0 3.0 1.0 10.0 101 MSE AA 1',
    'ATOM 7 CA CA . ALA B 1 ? 1.0 5.0 3.0 1.0 12.0 10 ALA AB 1',
    'ATOM 8 CA CA . LYS B 2 ? 2.0 5.0 3.0 1.0 12.0 11 LYS AB 1',
    'ATOM 9 CA CA . ASP C 1 ? 1.0 8.0 3.0 1.0 14.0 1 ASP H1 1',
    'HETATM 10 O O . HOH D . ? 9.0 9.0 9.0 1.0 40.0 901 HOH AA 1',
    '#',
].join('\n');

test('parseMmCIF natively preserves multi-char auth_asym_id, insertion codes, negative auth_seq_id, label_seq_id, title, and 1-based seqIndex', () => {
    const parsed = parseMmCIF(MULTI_CHAIN_MMCIF);
    assert.equal(parsed.format, 'cif');
    assert.equal(parsed.title, 'Cryo-EM complex with multi-character author chain identifiers');
    assert.equal(parsed.models.length, 1);
    assert.deepEqual(parsed.chains.map((c) => c.id), ['AA', 'AB', 'H1']);

    const chainAA = parsed.chains[0];
    assert.equal(chainAA.sequence, 'MGYWM');
    assert.equal(chainAA.length, 5);
    assert.deepEqual(
        chainAA.residues.map((r) => ({ resNum: r.resNum, iCode: r.iCode, aa: r.aa, seqIndex: r.seqIndex, labelSeqId: r.labelSeqId, authAsymId: r.authAsymId, labelAsymId: r.labelAsymId })),
        [
            { resNum: -2, iCode: undefined, aa: 'M', seqIndex: 1, labelSeqId: 1, authAsymId: 'AA', labelAsymId: 'A' },
            { resNum: 100, iCode: undefined, aa: 'G', seqIndex: 2, labelSeqId: 2, authAsymId: 'AA', labelAsymId: 'A' },
            { resNum: 100, iCode: 'A', aa: 'Y', seqIndex: 3, labelSeqId: 3, authAsymId: 'AA', labelAsymId: 'A' },
            { resNum: 100, iCode: 'B', aa: 'W', seqIndex: 4, labelSeqId: 4, authAsymId: 'AA', labelAsymId: 'A' },
            { resNum: 101, iCode: undefined, aa: 'M', seqIndex: 5, labelSeqId: 5, authAsymId: 'AA', labelAsymId: 'A' },
        ],
    );

    const chainAB = parsed.chains[1];
    assert.equal(chainAB.sequence, 'AK');
    assert.deepEqual(chainAB.residues.map((r) => r.seqIndex), [1, 2]);
    // Water HOH is ignored from chains but retained in native mmCIF model content
    assert.match(parsed.models[0].content, /HETATM 10 O O \. HOH/);
});

test('parseMmCIF prioritizes label_alt_id preferring ., ?, A, then earliest remaining alt_id', () => {
    const cif = [
        'data_ALTLOC',
        '_struct.title "Altloc microheterogeneity test"',
        'loop_',
        '_atom_site.group_PDB',
        '_atom_site.label_alt_id',
        '_atom_site.auth_comp_id',
        '_atom_site.auth_asym_id',
        '_atom_site.auth_seq_id',
        '_atom_site.pdbx_PDB_ins_code',
        // Residue 1: B arrives before A -> A must win
        'ATOM B VAL H1 1 ?',
        'ATOM A ALA H1 1 ?',
        // Residue 2: B and A arrive before . -> . must win
        'ATOM B CYS H1 2 ?',
        'ATOM A ASP H1 2 ?',
        'ATOM . GLU H1 2 ?',
        // Residue 3: B arrives before ? -> ? must win
        'ATOM B PHE H1 3 ?',
        'ATOM ? GLY H1 3 ?',
        // Residue 4: only C and B exist -> B must win (never dropped)
        'ATOM C HIS H1 4 ?',
        'ATOM B ILE H1 4 ?',
    ].join('\n');

    const parsed = parseMmCIF(cif);
    assert.equal(parsed.title, 'Altloc microheterogeneity test');
    assert.equal(parsed.chains.length, 1);
    assert.equal(parsed.chains[0].id, 'H1');
    assert.equal(parsed.chains[0].sequence, 'AEGI');
    assert.deepEqual(parsed.chains[0].residues.map((r) => r.seqIndex), [1, 2, 3, 4]);
});

test('parseMmCIF produces standalone native mmCIF slices per model in multi-model files', () => {
    const multiModelCif = [
        'data_NMR_ENS',
        "_struct.title 'Two-state NMR ensemble'",
        'loop_',
        '_atom_site.group_PDB',
        '_atom_site.id',
        '_atom_site.label_atom_id',
        '_atom_site.label_alt_id',
        '_atom_site.auth_comp_id',
        '_atom_site.auth_asym_id',
        '_atom_site.auth_seq_id',
        '_atom_site.pdbx_PDB_ins_code',
        '_atom_site.pdbx_PDB_model_num',
        'ATOM 1 CA . ALA CH1 1 ? 1',
        'ATOM 2 CA . GLY CH1 2 ? 1',
        'HETATM 3 ZN . ZN CH1 200 ? 1',
        'ATOM 4 CA . SER CH2 10 ? 2',
        'ATOM 5 CA . THR CH2 11 ? 2',
        '#',
        '_audit_conform.dict_name mmcif_pdbx.dic',
    ].join('\n');

    const parsed = parseMmCIF(multiModelCif);
    assert.equal(parsed.format, 'cif');
    assert.equal(parsed.title, 'Two-state NMR ensemble');
    assert.equal(parsed.models.length, 2);
    assert.equal(parsed.chains[0].id, 'CH1');
    assert.equal(parsed.chains[0].sequence, 'AG');

    const model1 = getModelByNumber(parsed, 1);
    const model2 = getModelByNumber(parsed, 2);
    assert.ok(model1 && model2);
    assert.equal(model1.index, 1);
    assert.equal(model2.index, 2);
    assert.equal(model2.chains[0].id, 'CH2');
    assert.equal(model2.chains[0].sequence, 'ST');

    // Model 2 slice is native mmCIF (not converted to PDB), excludes model 1 rows, keeps metadata, and re-parses identically
    assert.match(model2.content, /^data_NMR_ENS/);
    assert.match(model2.content, /_atom_site\.auth_asym_id/);
    assert.match(model2.content, /_audit_conform\.dict_name/);
    assert.doesNotMatch(model2.content, /CH1/);
    assert.match(model1.content, /HETATM 3 ZN/);

    const reparsedModel2 = parseMmCIF(model2.content);
    assert.equal(reparsedModel2.models.length, 1);
    assert.equal(reparsedModel2.models[0].modelNumber, 2);
    assert.equal(reparsedModel2.chains[0].id, 'CH2');
    assert.equal(reparsedModel2.chains[0].sequence, 'ST');
    assert.equal(reparsedModel2.title, 'Two-state NMR ensemble');
});

test('parseMmCIF handles wrapped rows, quoted tokens, and loop_ inside semicolon strings', () => {
    const cif = [
        'data_WRAPPED',
        '_citation.title',
        ';A paper whose abstract mentions',
        'loop_',
        '_atom_site.fake',
        ';',
        'loop_',
        '_atom_site.group_PDB',
        '_atom_site.label_atom_id',
        '_atom_site.auth_comp_id',
        '_atom_site.auth_asym_id',
        '_atom_site.auth_seq_id',
        `ATOM "C5'"`,
        'PRO LongChain 5',
        'ATOM CA ARG LongChain 6',
    ].join('\n');

    const parsed = parseMmCIF(cif);
    assert.equal(parsed.chains.length, 1);
    assert.equal(parsed.chains[0].id, 'LongChain');
    assert.equal(parsed.chains[0].sequence, 'PR');
    assert.deepEqual(parsed.chains[0].residues.map((r) => r.resNum), [5, 6]);
});

test('parsePDB sets format, 1-based seqIndex, altLoc priority, insertion codes, MSE, and multi-model slices', () => {
    const parsed = parsePDB(SAMPLE_PDB);
    assert.equal(parsed.format, 'pdb');
    assert.equal(parsed.title, 'SYNTHETIC ANTIBODY FRAGMENT WITH INSERTION CODES');
    assert.equal(parsed.models.length, 2);

    const chainA = parsed.chains[0];
    assert.equal(chainA.id, 'A');
    assert.equal(chainA.sequence, 'MAGYM');
    assert.deepEqual(chainA.residues.map((r) => r.resNum), [-1, 10, 100, 100, 101]);
    assert.deepEqual(chainA.residues.map((r) => r.iCode), [undefined, undefined, undefined, 'A', undefined]);
    assert.deepEqual(chainA.residues.map((r) => r.seqIndex), [1, 2, 3, 4, 5]);
    // Residue 100 had B=SER before A=GLY -> A=GLY must win
    assert.equal(chainA.residues[2].aa, 'G');

    const model2 = getModelByNumber(parsed, 2);
    assert.ok(model2);
    assert.equal(model2.chains[0].id, 'B');
    assert.equal(model2.chains[0].sequence, 'VK');
    assert.deepEqual(model2.chains[0].residues.map((r) => r.seqIndex), [1, 2]);
});

test('detectStructureFormat, parseStructureContent, parseStructureFile, and parsePDBFile auto-detect accurately', async () => {
    // Content beats mislabeled filename
    assert.equal(detectStructureFormat(MULTI_CHAIN_MMCIF, 'mislabeled.pdb'), 'cif');
    assert.equal(detectStructureFormat(SAMPLE_PDB, 'mislabeled.cif'), 'pdb');
    // Hint fallback on empty/unknown content
    assert.equal(detectStructureFormat('', '1abc.cif'), 'cif');
    assert.equal(detectStructureFormat('', '1abc.mmcif'), 'cif');
    assert.equal(detectStructureFormat('', '/api/rcsb/1ABC/file?format=cif'), 'cif');
    assert.equal(detectStructureFormat('', 'chemical/x-mmcif'), 'cif');
    assert.equal(detectStructureFormat('', '1abc.pdb'), 'pdb');

    const cifParsed = parseStructureContent(MULTI_CHAIN_MMCIF, 'wrong.pdb');
    assert.equal(cifParsed.format, 'cif');
    assert.equal(cifParsed.chains[0].id, 'AA');

    const pdbParsed = parseStructureContent(SAMPLE_PDB, 'wrong.cif');
    assert.equal(pdbParsed.format, 'pdb');
    assert.equal(pdbParsed.chains[0].sequence, 'MAGYM');

    const cifFile = new File([MULTI_CHAIN_MMCIF], '8XYZ.pdb', { type: 'chemical/x-pdb' });
    const fromStructureFile = await parseStructureFile(cifFile);
    const fromLegacyPdbFile = await parsePDBFile(cifFile);
    assert.equal(fromStructureFile.format, 'cif');
    assert.equal(fromStructureFile.chains[0].id, 'AA');
    assert.equal(fromLegacyPdbFile.format, 'cif');
    assert.equal(fromLegacyPdbFile.chains[0].id, 'AA');
});

test('residue lookup, key, display, and string parsing helpers handle multi-char chains and author numbering', () => {
    const parsed = parseMmCIF(MULTI_CHAIN_MMCIF);
    const chainAA = parsed.chains[0];

    const resNeg = findResidueByAuthorNumber(chainAA, -2);
    const res100 = findResidueByAuthorNumber(chainAA, 100);
    const res100A = findResidueByAuthorNumber(chainAA, 100, 'A');
    assert.ok(resNeg && res100 && res100A);
    assert.equal(resNeg.seqIndex, 1);
    assert.equal(res100.aa, 'G');
    assert.equal(res100A.aa, 'Y');
    assert.equal(res100A.seqIndex, 3);
    assert.equal(findResidueByAuthorNumber(chainAA, 999), undefined);

    assert.equal(findResidueBySeqIndex(chainAA, 3), res100A);
    assert.equal(findResidueBySeqIndex(chainAA, 0), undefined);
    assert.equal(findResidueBySeqIndex(chainAA, 99), undefined);

    // Fallback when seqIndex is absent on externally constructed Chain
    const externalChain: Chain = {
        id: 'Z',
        sequence: 'AK',
        length: 2,
        residues: [
            { chainId: 'Z', resNum: 5, resName: 'ALA', aa: 'A' },
            { chainId: 'Z', resNum: 6, resName: 'LYS', aa: 'K' },
        ],
    };
    assert.equal(findResidueBySeqIndex(externalChain, 2)?.aa, 'K');

    assert.equal(residueKey(resNeg), 'AA-2');
    assert.equal(residueKey(res100A), 'AA100A');
    assert.equal(formatSelectedResidues([resNeg, res100A]), 'AA-2,AA100A');

    assert.equal(formatResidueDisplay(res100A), 'Y100A (seq 3)');
    assert.equal(formatResidueDisplay(res100A, { includeChain: true }), 'AA:Y100A (seq 3)');
    assert.equal(formatResidueDisplay(res100A, { includeSeqIndex: false }), 'Y100A');
    const chainH1Res = parsed.chains[2].residues[0]; // D1, seqIndex 1
    assert.equal(formatResidueDisplay(chainH1Res), 'D1');
    assert.equal(formatResidueDisplay(chainH1Res, { includeSeqIndex: true }), 'D1 (seq 1)');

    assert.deepEqual(parseResidueString('A42, AA100A, H1:-2, B:10B'), [
        { chain: 'A', resNum: 42, iCode: undefined },
        { chain: 'AA', resNum: 100, iCode: 'A' },
        { chain: 'H1', resNum: -2, iCode: undefined },
        { chain: 'B', resNum: 10, iCode: 'B' },
    ]);
});
