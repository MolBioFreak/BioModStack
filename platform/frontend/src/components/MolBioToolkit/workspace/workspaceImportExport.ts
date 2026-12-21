import {
    fetchMolecularRevision,
    fetchMolecularRevisionSummaries,
    fetchNucleotideSequence,
} from '../../../lib/api';
import { createHistoryState } from '../hooks/useSequenceHistory';
import type { NucleotideSequenceResponse, SequenceData } from '../types';
import {
    MOLECULAR_WORKSPACE_STORAGE_KEY,
    deserializeMolecularWorkspaceIdentity,
    loadMolecularWorkspaceCurrentSequence,
} from '../utils/molecularWorkspaceState';
import {
    inferNucleotideMoleculeMetadataFromParsedRecord,
    normalizeSequenceForType,
} from '../utils/nucleotides';
import {
    browserParsedFeature,
    normalizeFeatureList,
    normalizePrimerRecord,
    sequenceDataFromApiRecord,
} from '../utils/sequenceRecord';
import { applyImportedTopology, type ImportTopology } from '../utils/topology';
import {
    assertExactMolecularRevisionIdentity,
    sequenceDataFromMolecularRevision,
    type MolecularWorkspaceRestorePayload,
    type WorkspaceTab,
} from './workspaceHelpers';

export async function parseBrowserSequenceFile(
    file: File,
    topology: ImportTopology,
): Promise<{ status: 'ok'; data: SequenceData } | { status: 'error'; message: string }> {
    const { anyToJson } = await import('@teselagen/bio-parsers');
    const result = await anyToJson(file, {
        fileName: file.name,
        inclusive1BasedStart: false,
        inclusive1BasedEnd: true,
        parseOptions: { inclusive1BasedStart: false, jsonType: 'json' },
    });
    const results = Array.isArray(result) ? result : [result];
    if (results.length === 0 || !results[0]?.parsedSequence) {
        return { status: 'error', message: 'Failed to parse file. Supported formats: GenBank, FASTA, SnapGene, etc.' };
    }
    const parsed = results[0].parsedSequence;
    const moleculeMetadata = inferNucleotideMoleculeMetadataFromParsedRecord(parsed);
    const inferredType = parsed.isProtein ? 'protein' : moleculeMetadata.sequenceType;
    if (inferredType === 'protein') {
        return { status: 'error', message: 'Protein records are not supported in the molecular toolkit yet. Import a DNA or RNA construct instead.' };
    }
    const normalizedSequence = normalizeSequenceForType(parsed.sequence || '', inferredType);
    const importedCircular = applyImportedTopology(Boolean(parsed.circular), topology);
    return {
        status: 'ok',
        data: {
            name: parsed.name || file.name.replace(/\.[^.]+$/, ''),
            description: parsed.description || undefined,
            sequence: normalizedSequence,
            circular: importedCircular,
            sequenceType: inferredType,
            moleculeStrandedness: moleculeMetadata.moleculeStrandedness,
            moleculeOrientation: moleculeMetadata.moleculeOrientation,
            moleculeLabel: moleculeMetadata.moleculeLabel,
            features: normalizeFeatureList((parsed.features || []).map((f: UntypedApiValue, i: number) => browserParsedFeature(f, `f_${i}`, normalizedSequence.length))),
            primers: (parsed.primers || []).map((p: UntypedApiValue, i: number) => normalizePrimerRecord(
                p,
                `p_${i}`,
                normalizedSequence.length,
                importedCircular,
            )),
            translations: [],
            analysisTracks: [],
            sourceFile: file.name,
        },
    };
}

export async function findCurrentRevisionSummary(
    sequenceId: string,
    maxOffset = 5000,
): Promise<{ revision_id: string; content_sha256: string } | null> {
    for (let offset = 0; offset < maxOffset; offset += 50) {
        const page = await fetchMolecularRevisionSummaries(sequenceId, 50, offset);
        const found = page.find((item) => item.is_current);
        if (found) return found;
        if (page.length < 50) break;
    }
    return null;
}

export async function loadPersistedMolecularWorkspaces(): Promise<MolecularWorkspaceRestorePayload> {
    const restored = deserializeMolecularWorkspaceIdentity(
        window.localStorage.getItem(MOLECULAR_WORKSPACE_STORAGE_KEY),
    );
    const loaded = await Promise.all(restored.tabs.map(async (persisted): Promise<WorkspaceTab | null> => {
        try {
            if (persisted.lens === 'historical' && persisted.exactRevisionId) {
                const revision = await fetchMolecularRevision(persisted.sequenceId, persisted.exactRevisionId);
                assertExactMolecularRevisionIdentity(revision, persisted.sequenceId, persisted.exactRevisionId);
                const data = sequenceDataFromMolecularRevision(revision);
                const historyState = createHistoryState(data, `Restore immutable revision ${revision.revision_number}`);
                return {
                    id: persisted.id,
                    title: `${data.name} · r${revision.revision_number} (read-only)`,
                    sequenceId: persisted.sequenceId,
                    dirty: false,
                    historyState,
                    sequenceType: data.sequenceType,
                    exactMolecularRevision: revision,
                    savedPresent: historyState.present,
                };
            }
            const current = await loadMolecularWorkspaceCurrentSequence(
                persisted.sequenceId,
                async (sequenceId) => {
                    const response = await fetchNucleotideSequence(sequenceId);
                    return response.data as NucleotideSequenceResponse;
                },
            );
            if (!current) return null;
            const data = sequenceDataFromApiRecord(current);
            const historyState = createHistoryState(data, `Restore latest ${data.name}`);
            return {
                id: persisted.id,
                title: data.name || 'Untitled',
                sequenceId: persisted.sequenceId,
                dirty: false,
                historyState,
                sequenceType: data.sequenceType,
                exactMolecularRevision: null,
                savedPresent: historyState.present,
            };
        } catch {
            return null;
        }
    }));
    return { restored, loaded };
}
