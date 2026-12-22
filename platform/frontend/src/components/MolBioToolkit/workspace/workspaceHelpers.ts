import { retainedDigestFragment } from '../../../lib/retainedDigestFragment';
import type {
    MolecularRevision,
    NucleotideSequenceCreate,
    PrimerTmSettings,
    SequenceAnalysisTrack,
} from '../../../lib/api';
import { createHistoryState, type HistoryState } from '../hooks/useSequenceHistory';
import type { SelectionActionKind } from '../SelectionActionDialog';
import {
    EMPTY_SEQUENCE,
    type ActivePanel,
    type AnalysisTrack,
    type Feature,
    type Primer,
    type SequenceData,
} from '../types';
import {
    displayStrandForMoleculeOrientation,
    inferSequenceTypeFromSequence,
    moleculeLabelForNucleotide,
    type NucleotideDisplayStrand,
} from '../utils/nucleotides';
import type { SelectionSnapshot } from '../utils/selectionActions';
import { normalizeFeatureList, sequenceDataFromApiRecord } from '../utils/sequenceRecord';
import type { deserializeMolecularWorkspaceIdentity } from '../utils/molecularWorkspaceState';

export type ViewMode = 'linear' | 'circular' | 'both';
export type ResizeHandleSide = 'left' | 'right';

export interface QuickAddMenuState {
    x: number;
    y: number;
    snapshot: SelectionSnapshot | null;
}

export interface SelectionActionState {
    action: SelectionActionKind;
    snapshot: SelectionSnapshot;
}

export interface WorkspaceTab {
    id: string;
    title: string;
    sequenceId: string | null;
    dirty: boolean;
    historyState: HistoryState;
    sequenceType: SequenceData['sequenceType'];
    exactMolecularRevision: MolecularRevision | null;
    savedPresent?: SequenceData | null;
    baseVersion?: number | null;
    baseRevisionId?: string | null;
}

export interface PendingWorkspaceTransition {
    description: string;
    workspaceId: string;
    execute: () => void;
    discard?: () => void;
}

export interface MolecularWorkspaceRestorePayload {
    restored: ReturnType<typeof deserializeMolecularWorkspaceIdentity>;
    loaded: Array<WorkspaceTab | null>;
}

export const BASE_PANELS: { id: ActivePanel; label: string }[] = [
    { id: 'view', label: 'View' },
    { id: 'history', label: 'History' },
    { id: 'search', label: 'Find' },
    { id: 'align', label: 'Align' },
    { id: 'assembly', label: 'Assembly' },
    { id: 'edit', label: 'Edit' },
    { id: 'digest', label: 'Digest' },
    { id: 'pcr', label: 'PCR' },
    { id: 'primers', label: 'Primers' },
    { id: 'features', label: 'Features' },
    { id: 'settings', label: '⚙ Settings' },
];

export const DEFAULT_DNA_TM_SETTINGS: PrimerTmSettings = {
    algorithm: 'nn_santalucia_hicks_2004',
    salt_correction: 'owczarzy_2008',
    primer_concentration_nM: 250,
    template_concentration_nM: 0,
    na_mM: 50,
    k_mM: 0,
    tris_mM: 0,
    mg_mM: 1.5,
    dntps_mM: 0.6,
    dmso_percent: 0,
    formamide_percent: 0,
    self_complementary: false,
};

// Align, Digest, PCR and Assembly read the viewed revision as their source; none of them writes it.
export const EXACT_REVISION_ALLOWED_PANELS = new Set<ActivePanel>([
    'view', 'history', 'search', 'align', 'digest', 'pcr', 'assembly', 'settings',
]);

export function nextWorkspaceId(): string {
    return `workspace_${Math.random().toString(36).slice(2, 10)}`;
}

export function isEmptyWorkspace(tab: WorkspaceTab): boolean {
    return !tab.sequenceId && !tab.dirty && !tab.historyState.present.sequence;
}

export function createInitialWorkspaceTab(): WorkspaceTab {
    const historyState = createHistoryState(EMPTY_SEQUENCE, 'Initialize workspace');
    return {
        id: 'workspace_initial',
        title: EMPTY_SEQUENCE.name,
        sequenceId: null,
        dirty: false,
        historyState,
        sequenceType: EMPTY_SEQUENCE.sequenceType,
        exactMolecularRevision: null,
        savedPresent: historyState.present,
        baseVersion: null,
        baseRevisionId: null,
    };
}

export function sourceDisplayStrandForSequenceData(sequenceData: SequenceData): NucleotideDisplayStrand {
    if (sequenceData.sequenceType === 'protein') {
        return 'plus';
    }
    return displayStrandForMoleculeOrientation(sequenceData.moleculeOrientation);
}

export function assertExactMolecularRevisionIdentity(
    revision: MolecularRevision,
    sequenceId: string,
    revisionId: string,
): void {
    if (
        revision.sequence_id !== sequenceId
        || revision.document_id !== sequenceId
        || revision.revision_id !== revisionId
        || revision.reopen_destination.params.sequence_id !== sequenceId
        || revision.reopen_destination.params.revision_id !== revisionId
    ) {
        throw new Error('Molecular revision response identity does not match the exact requested sequence/revision pair.');
    }
}

export function sequenceDataFromMolecularRevision(revision: MolecularRevision): SequenceData {
    const snapshot = revision.snapshot;
    const sequence = snapshot.sequence;
    const sequenceType = snapshot.sequence_type;
    const isCircular = snapshot.is_circular;
    if (typeof sequence !== 'string' || !sequence) {
        throw new Error('Immutable molecular revision snapshot has no nucleotide sequence.');
    }
    if (sequenceType !== 'dna' && sequenceType !== 'rna') {
        throw new Error(`Immutable molecular revision has unsupported sequence type: ${String(sequenceType)}.`);
    }
    if (typeof isCircular !== 'boolean') {
        throw new Error('Immutable molecular revision snapshot has no exact topology.');
    }

    const moleculeStrandedness = snapshot.molecule_strandedness;
    const moleculeOrientation = snapshot.molecule_orientation;
    const normalizedStrandedness = moleculeStrandedness === 'single'
        || moleculeStrandedness === 'double'
        || moleculeStrandedness === 'unknown'
        ? moleculeStrandedness
        : (sequenceType === 'rna' ? 'single' : 'double');
    const normalizedOrientation = moleculeOrientation === 'positive'
        || moleculeOrientation === 'negative'
        || moleculeOrientation === 'ambisense'
        || moleculeOrientation === 'not_applicable'
        || moleculeOrientation === 'unknown'
        ? moleculeOrientation
        : (sequenceType === 'rna' ? 'unknown' : 'not_applicable');

    const data = sequenceDataFromApiRecord({
        id: revision.sequence_id,
        name: typeof snapshot.name === 'string' ? snapshot.name : revision.document_name,
        description: typeof snapshot.description === 'string' ? snapshot.description : null,
        sequence,
        sequence_type: sequenceType,
        molecule_strandedness: normalizedStrandedness,
        molecule_orientation: normalizedOrientation,
        molecule_label: typeof snapshot.molecule_label === 'string'
            ? snapshot.molecule_label
            : moleculeLabelForNucleotide(sequenceType, normalizedStrandedness, normalizedOrientation),
        is_circular: isCircular,
        length: sequence.length,
        features: Array.isArray(snapshot.features) ? snapshot.features as Feature[] : [],
        primers: Array.isArray(snapshot.primers) ? snapshot.primers as Primer[] : [],
        analysis_tracks: Array.isArray(snapshot.analysis_tracks) ? snapshot.analysis_tracks as SequenceAnalysisTrack[] : [],
        organism: typeof snapshot.organism === 'string' ? snapshot.organism : null,
        accession: typeof snapshot.accession === 'string' ? snapshot.accession : null,
        source_file: typeof snapshot.source_file === 'string' ? snapshot.source_file : null,
        gc_content: typeof snapshot.gc_content === 'number' ? snapshot.gc_content : null,
        parent_id: typeof snapshot.parent_id === 'string' ? snapshot.parent_id : null,
        operation: typeof snapshot.operation === 'string' ? snapshot.operation : null,
        operation_params: snapshot.operation_params && typeof snapshot.operation_params === 'object' && !Array.isArray(snapshot.operation_params)
            ? snapshot.operation_params as Record<string, unknown>
            : null,
        version: typeof snapshot.version === 'number' ? snapshot.version : revision.revision_number,
        current_revision_id: revision.revision_id,
        created_at: typeof snapshot.created_at === 'string' ? snapshot.created_at : revision.created_at,
        updated_at: typeof snapshot.updated_at === 'string' ? snapshot.updated_at : null,
    });
    return { ...data, digestFragment: retainedDigestFragment(revision.provenance, sequence) };
}

export function trackToApi(track: AnalysisTrack): SequenceAnalysisTrack {
    return {
        id: track.id,
        name: track.name,
        kind: track.kind,
        description: track.description,
        color: track.color,
        source_format: track.sourceFormat,
        source_name: track.sourceName,
        source_url: track.sourceUrl,
        normalization: track.normalization,
        values: track.values,
        min_value: track.minValue,
        max_value: track.maxValue,
        created_at: track.createdAt,
    };
}

export function sequencePayloadFromData(sequenceData: SequenceData): NucleotideSequenceCreate {
    const normalizedType = sequenceData.sequenceType === 'protein' ? 'dna' : sequenceData.sequenceType;
    return {
        name: sequenceData.name.trim() || 'Untitled sequence',
        description: sequenceData.description?.trim() || undefined,
        sequence: sequenceData.sequence,
        is_circular: sequenceData.circular,
        sequence_type: normalizedType,
        molecule_strandedness: sequenceData.moleculeStrandedness,
        molecule_orientation: sequenceData.moleculeOrientation,
        features: normalizeFeatureList(sequenceData.features).map((feature) => ({
            ...feature,
            qualifiers: feature.qualifiers,
            provenance: feature.provenance,
            segments: feature.segments,
            notes: feature.notes || feature.qualifiers,
        })),
        primers: sequenceData.primers?.map((primer) => ({
            ...primer,
            sequence_type: primer.sequenceType || inferSequenceTypeFromSequence(primer.sequence),
            notes: primer.notes,
            provenance: primer.provenance,
            sites: primer.sites,
        })),
        analysis_tracks: (sequenceData.analysisTracks || []).map(trackToApi),
        organism: sequenceData.organism,
        accession: sequenceData.accession,
        source_file: sequenceData.sourceFile,
    };
}
