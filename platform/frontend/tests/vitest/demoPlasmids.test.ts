import { afterEach, describe, expect, it, vi } from 'vitest';
import rawPlasmids from '../../src/assets/molbio-demo-plasmids.json';
import { loadDemoPlasmids, resetDemoPlasmidsCache } from '../../src/components/MolBioToolkit/demoConstructs';

afterEach(() => {
    resetDemoPlasmidsCache();
    vi.restoreAllMocks();
});

describe('MolBio demo plasmids JSON asset', () => {
    it('loads all 20 real Addgene plasmids on demand and hydrates feature notes', async () => {
        const fetchMock = vi.spyOn(globalThis, 'fetch').mockResolvedValue({
            ok: true,
            status: 200,
            json: async () => rawPlasmids,
        } as Response);

        const first = await loadDemoPlasmids();
        const second = await loadDemoPlasmids();

        expect(fetchMock).toHaveBeenCalledTimes(1);
        expect(second).toBe(first);
        expect(first.length).toBe(20);
        expect(first[0].name).toBe('lentiCRISPR v2');
        expect(first[0].sequence.length).toBeGreaterThan(5000);
        const withQualifiers = first[0].features.find((f) => f.qualifiers);
        expect(withQualifiers).toBeTruthy();
        expect(withQualifiers?.notes).toEqual(withQualifiers?.qualifiers);
    });
});
