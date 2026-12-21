/**
 * Shared TypeScript types for MolBioToolkit
 */

import type { NucleotideMoleculeOrientation, NucleotideMoleculeStrandedness, SequenceAnalysisTrack } from '../../lib/api';

// Import types from SequenceViewer for re-export and use
import type {
    Feature,
    Primer,
    Translation,
    AnalysisTrack,
    SequenceData,
    VisibilityState,
    SelectionInfo
} from './SequenceViewer';

export {
    EMPTY_SEQUENCE,
    DEFAULT_VISIBILITY
} from './sequenceViewerConstants';

// Re-export types
export type {
    Feature,
    Primer,
    Translation,
    AnalysisTrack,
    SequenceData,
    VisibilityState,
    SelectionInfo
};

// ═══════════════════════════════════════════════════════════════════════════════
// API RESPONSE TYPES (matching nucleotide_sequences.py)
// ═══════════════════════════════════════════════════════════════════════════════

export interface NucleotideSequenceResponse {
    id: string;
    name: string;
    description: string | null;
    sequence: string;
    sequence_type: 'dna' | 'rna';
    molecule_strandedness: NucleotideMoleculeStrandedness;
    molecule_orientation: NucleotideMoleculeOrientation;
    molecule_label: string;
    is_circular: boolean;
    length: number;
    features: Feature[] | null;
    primers: Primer[] | null;
    analysis_tracks?: SequenceAnalysisTrack[] | null;
    organism: string | null;
    accession: string | null;
    source_file: string | null;
    gc_content: number | null;
    parent_id: string | null;
    operation: string | null;
    operation_params: Record<string, unknown> | null;
    version: number | null;
    current_revision_id?: string | null;
    entity_kind?: string;
    topology?: 'circular' | 'linear';
    created_at: string;
    updated_at: string | null;
}

export interface NucleotideSequenceListItem {
    id: string;
    revision_id?: string;
    reopen_href?: string;
    name: string;
    description: string | null;
    sequence_type: 'dna' | 'rna';
    molecule_strandedness: NucleotideMoleculeStrandedness;
    molecule_orientation: NucleotideMoleculeOrientation;
    molecule_label: string;
    is_circular: boolean;
    length: number;
    gc_content: number | null;
    feature_count: number;
    organism?: string | null;
    accession?: string | null;
    source_file?: string | null;
    entity_kind?: string;
    topology?: 'circular' | 'linear';
    created_at: string;
    updated_at?: string | null;
    domain_experiment_id?: string | null;
    state_revision_id?: string | null;
    is_head_editable?: boolean;
}

export interface PCRProduct {
    id: string;
    name: string;
    sequence: string;
    length: number;
    forwardPrimer: Primer;
    reversePrimer: Primer;
    start?: number;
    end?: number;
    wrapsOrigin?: boolean;
}

// ═══════════════════════════════════════════════════════════════════════════════
// UI STATE TYPES
// ═══════════════════════════════════════════════════════════════════════════════

export type ActivePanel =
    | 'view'
    | 'history'
    | 'assembly'
    | 'align'
    | 'digest'
    | 'pcr'
    | 'primers'
    | 'sdm'
    | 'rna'
    | 'features'
    | 'edit'
    | 'search'
    | 'settings'
    | null;

export interface StaleSequenceConflict {
    workspaceId: string;
    sequenceId: string;
    message: string;
    expectedVersion: number | null;
    expectedRevisionId: string | null;
    currentVersion: number;
    currentRevisionId: string | null;
    currentName: string | null;
    currentUpdatedAt: string | null;
}

export interface AlignmentComparisonTarget {
    id: string;
    label: string;
    sequence: string;
    circular: boolean;
    sequenceType: SequenceData['sequenceType'];
    sequenceId?: string | null;
    revisionId?: string | null;
    isDirty?: boolean;
}

export interface SavedAlignmentDetail {
    operation_id: string;
    operation_kind: string;
    title: string;
    created_at: string;
    reference_sequence_id: string;
    reference_revision_id: string;
    reference_name?: string | null;
    query_sequence_id: string;
    query_revision_id: string;
    query_name?: string | null;
    reference_start?: number | null;
    reference_end?: number | null;
    settings?: Record<string, unknown>;
    score: number;
    identity_pct: number;
    variant_count: number;
    has_full_result: boolean;
    result?: Record<string, unknown> | null;
    reopen_href: string;
}

export interface AlignmentStudioDraft {
    referenceScope: 'full' | 'selection';
    mode: 'placement' | 'local' | 'global';
    strand: 'auto' | 'forward' | 'reverse';
    circularReference: boolean;
    comparisonTargetId: string;
    queryName: string;
    queryRaw: string;
    selectedNgsJobId: string;
    ngsLoadNotice: string | null;
    result: unknown | null;
}

export interface HighlightedRegion {
    start: number;
    end: number;
    color: string;
    label?: string;
}
