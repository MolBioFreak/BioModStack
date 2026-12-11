import { describe, expect, it } from 'vitest';
import {
    buildBatchChunkPlan,
    extractUniqueProteinSequences,
    formatBatchJobChunkPreview,
    formatEntriesAsFasta,
    getDefaultBatchChunkSize,
    parseBulkSequenceInput,
    parseDelimitedRow,
} from './bulkBatchParser';

describe('bulkBatchParser', () => {
    it('returns empty format for blank input', () => {
        const result = parseBulkSequenceInput('   \n\t  ');
        expect(result).toEqual({
            format: 'empty',
            entries: [],
            uniqueSequences: [],
            chainCount: 0,
            sharedPartnerChains: [],
        });
    });

    it('parses multi-FASTA with wrapped lines and CRLF', () => {
        const fasta = '>binder_01\r\nMKTIIALSY\r\nIFCLVFAD\r\n>binder_02\r\nacdefghik\r\n';
        const result = parseBulkSequenceInput(fasta);
        expect(result.error).toBeUndefined();
        expect(result.format).toBe('fasta');
        expect(result.entries).toEqual([
            { name: 'binder_01', sequence: 'MKTIIALSYIFCLVFAD' },
            { name: 'binder_02', sequence: 'ACDEFGHIK' },
        ]);
        expect(result.uniqueSequences).toEqual(['MKTIIALSYIFCLVFAD', 'ACDEFGHIK']);
        expect(result.chainCount).toBe(1);
    });

    it('rejects unnamed FASTA headers and non-letter residues', () => {
        expect(parseBulkSequenceInput('>\nMKTII').error).toContain('needs a name');
        expect(parseBulkSequenceInput('>bad\nMKT123').error).toContain('letters A–Z');
        expect(parseBulkSequenceInput('MKTII\n>late_header\nACDE').error).toContain('Sequence before FASTA header');
    });

    it('parses plain line-separated sequences with colon, whitespace, or bare format', () => {
        const raw = [
            'sample_a: mktiialsy',
            'sample_b ACDEFGHIK',
            'QVQLVESGG',
        ].join('\n');
        const result = parseBulkSequenceInput(raw, { prefix: 'hit' });
        expect(result.error).toBeUndefined();
        expect(result.format).toBe('lines');
        expect(result.entries).toEqual([
            { name: 'sample_a', sequence: 'MKTIIALSY' },
            { name: 'sample_b', sequence: 'ACDEFGHIK' },
            { name: 'hit_003', sequence: 'QVQLVESGG' },
        ]);
    });

    it('parses CSV with header, UTF-8 BOM, extra metadata columns, and quoted fields', () => {
        const csv = [
            '\uFEFFname,score,sequence,notes',
            '"binder, ""alpha""",0.91,MKTIIALSY,kept',
            'binder_beta,0.84,acdefghik,kept',
        ].join('\n');
        const result = parseBulkSequenceInput(csv, { filename: 'candidates.csv' });
        expect(result.error).toBeUndefined();
        expect(result.format).toBe('csv');
        expect(result.entries).toEqual([
            { name: 'binder, "alpha"', sequence: 'MKTIIALSY' },
            { name: 'binder_beta', sequence: 'ACDEFGHIK' },
        ]);
    });

    it('parses reversed-column CSV and headerless CSV/TSV', () => {
        const reversed = 'sequence,name\nMKTIIALSY,first\nACDEFGHIK,second';
        expect(parseBulkSequenceInput(reversed).entries).toEqual([
            { name: 'first', sequence: 'MKTIIALSY' },
            { name: 'second', sequence: 'ACDEFGHIK' },
        ]);

        const headerlessCsv = 'c1,MKTIIALSY\nc2,ACDEFGHIK';
        const csvRes = parseBulkSequenceInput(headerlessCsv);
        expect(csvRes.format).toBe('csv');
        expect(csvRes.entries).toEqual([
            { name: 'c1', sequence: 'MKTIIALSY' },
            { name: 'c2', sequence: 'ACDEFGHIK' },
        ]);

        const tsv = 'id\tseq\nclone_1\tMKTIIALSY\nclone_2\tQVQLVESGG';
        const tsvRes = parseBulkSequenceInput(tsv);
        expect(tsvRes.format).toBe('tsv');
        expect(tsvRes.entries).toEqual([
            { name: 'clone_1', sequence: 'MKTIIALSY' },
            { name: 'clone_2', sequence: 'QVQLVESGG' },
        ]);
    });

    it('parses multi-chain CSV/TSV and detects shared partner chains + unique monomers', () => {
        const multiCsv = [
            'name,chain_a,chain_b',
            'pair_1,MKTIIALSY,TARGETSEQAAA',
            'pair_2,QVQLVESGG,TARGETSEQAAA',
            'pair_3,MKTIIALSY,TARGETSEQAAA',
        ].join('\n');
        const result = parseBulkSequenceInput(multiCsv);
        expect(result.error).toBeUndefined();
        expect(result.format).toBe('csv');
        expect(result.chainCount).toBe(2);
        expect(result.entries).toEqual([
            { name: 'pair_1', sequence: 'MKTIIALSY', chains: ['MKTIIALSY', 'TARGETSEQAAA'] },
            { name: 'pair_2', sequence: 'QVQLVESGG', chains: ['QVQLVESGG', 'TARGETSEQAAA'] },
            { name: 'pair_3', sequence: 'MKTIIALSY', chains: ['MKTIIALSY', 'TARGETSEQAAA'] },
        ]);
        expect(result.uniqueSequences).toEqual(['MKTIIALSY', 'TARGETSEQAAA', 'QVQLVESGG']);
        expect(result.sharedPartnerChains).toEqual([
            { index: 1, label: 'chain_b', sequence: 'TARGETSEQAAA' },
        ]);
    });

    it('auto-names rows when multi-chain CSV has no name column', () => {
        const csv = 'chain_a,chain_b\nMKTII,ACDEF\nQVQLV,GHIKL';
        const result = parseBulkSequenceInput(csv, { prefix: 'dimer' });
        expect(result.error).toBeUndefined();
        expect(result.entries).toEqual([
            { name: 'dimer_001', sequence: 'MKTII', chains: ['MKTII', 'ACDEF'] },
            { name: 'dimer_002', sequence: 'QVQLV', chains: ['QVQLV', 'GHIKL'] },
        ]);
        expect(result.sharedPartnerChains).toEqual([]);
    });

    it('reports header-only CSV clearly', () => {
        const res = parseBulkSequenceInput('name,sequence\n');
        expect(res.error).toContain('No sequence rows found');
    });

    it('parses RFC 4180 delimited rows', () => {
        expect(parseDelimitedRow('"a,b","c""d",plain', ',')).toEqual(['a,b', 'c"d', 'plain']);
    });

    it('builds chunk plans and human-readable previews for apo and complex defaults', () => {
        expect(getDefaultBatchChunkSize(false)).toBe(10);
        expect(getDefaultBatchChunkSize(true)).toBe(5);

        const entries58 = Array.from({ length: 58 }, (_, i) => ({
            name: `var_${i + 1}`,
            sequence: 'MKTIIALSY',
        }));
        const plan = buildBatchChunkPlan(entries58, 5);
        expect(plan.chunkCount).toBe(12);
        expect(plan.summary).toBe('58 entries -> 12 chunks of up to 5');
        expect(plan.chunks[0].entries).toHaveLength(5);
        expect(plan.chunks[11].entries).toHaveLength(3);
        expect(plan.chunks[11].startIndex).toBe(55);
        expect(plan.chunks[11].endIndex).toBe(58);

        expect(formatBatchJobChunkPreview(128, 10, true)).toBe('128 sequences -> 13 jobs of up to 10');
        expect(formatBatchJobChunkPreview(128, 10, false)).toBe('128 sequences -> 1 job');
        expect(formatBatchJobChunkPreview(8, 10, true)).toBe('8 sequences -> 1 job');
    });

    it('extracts deduplicated unique protein monomers across batch and complex components', () => {
        // Apo single
        expect(extractUniqueProteinSequences({ primarySequence: 'mkti ialsy' })).toEqual(['MKTIIALSY']);

        // Complex batch replacing chain A: excludes base chain A and ligands, keeps partner chain B + all batch entries
        const unique = extractUniqueProteinSequences({
            primarySequence: 'OLDPRIMARY',
            complexMode: true,
            batchComponentId: 'A',
            batchEntries: [
                { sequence: 'BINDERA' },
                { sequence: 'BINDERB' },
                { sequence: 'BINDERA' },
            ],
            complexComponents: [
                { id: 'A', type: 'protein', sequence: 'OLDPRIMARY' },
                { id: 'B', type: 'protein', sequence: 'SHAREDTARGET' },
                { id: 'C', type: 'peptide', sequence: 'PEPTIDEHelper' },
                { id: 'L1', type: 'ligand', sequence: undefined },
                { id: 'D1', type: 'dna', sequence: 'ACGTACGT' },
            ],
        });
        expect(unique).toEqual(['BINDERA', 'BINDERB', 'SHAREDTARGET', 'PEPTIDEHELPER']);

        // Multi-chain batch entries include all unique chains
        const multiUnique = extractUniqueProteinSequences({
            batchEntries: [
                { sequence: 'CHA', chains: ['CHA', 'CHB'] },
                { sequence: 'CHC', chains: ['CHC', 'CHB'] },
            ],
        });
        expect(multiUnique).toEqual(['CHA', 'CHB', 'CHC']);
    });

    it('formats entries as canonical FASTA', () => {
        expect(formatEntriesAsFasta([
            { name: 'seq_1', sequence: 'mktii' },
            { name: 'seq_2', sequence: 'acdef' },
        ])).toBe('>seq_1\nMKTII\n>seq_2\nACDEF');
    });
});
