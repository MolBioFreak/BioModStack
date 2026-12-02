/*
 * Real demo plasmids sourced from public Addgene browse sequence pages.
 * Stored as a compact static JSON asset so TypeScript/ESLint do not parse 19k lines of data
 * and Vite serves it as an on-demand hashed asset outside the JS app bundle.
 */

import demoPlasmidsUrl from '../../assets/molbio-demo-plasmids.json?url';
import type { SequenceData } from './types';

let cachedPromise: Promise<SequenceData[]> | null = null;

function hydratePlasmids(raw: SequenceData[]): SequenceData[] {
    return raw.map((plasmid) => ({
        ...plasmid,
        features: (plasmid.features ?? []).map((feature) => ({
            ...feature,
            notes: feature.notes ?? feature.qualifiers,
        })),
    }));
}

export function resetDemoPlasmidsCache(): void {
    cachedPromise = null;
}

export async function loadDemoPlasmids(): Promise<SequenceData[]> {
    if (!cachedPromise) {
        cachedPromise = (async () => {
            const response = await fetch(demoPlasmidsUrl);
            if (!response.ok) {
                throw new Error(`Failed to load demo plasmids (${response.status})`);
            }
            const payload = (await response.json()) as SequenceData[];
            return hydratePlasmids(payload);
        })().catch((err) => {
            cachedPromise = null;
            throw err;
        });
    }
    return cachedPromise;
}
