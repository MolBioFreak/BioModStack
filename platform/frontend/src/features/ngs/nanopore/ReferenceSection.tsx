import { Link } from 'react-router-dom';

import {
    type MolBioSequenceRevision,
    type NucleotideSequenceListItem,
} from '../../../lib/api';
import { type WorkflowKey } from '../../../components/ngs/NanoporeWorkflowChooser';
import { ReferenceSequenceInputs } from '../../../components/ngs/ReferenceSequenceInputs';
import { revisionLabel } from './helpers';
import {
    TASK_FLOW_LABEL,
    TASK_FLOW_PANEL,
    type ApprovedComparisonPanel,
} from './types';

interface ReferenceSectionProps {
    selectedWorkflow: WorkflowKey;
    requiresReference: boolean;
    assembleOnly: boolean;
    showOptionalReference: boolean;
    onShowOptionalReferenceChange: (show: boolean) => void;
    onToggleAssembleOnly: () => void;
    onClearReferenceToBasecallingOnly: () => void;
    exactDomainExperimentId: string | null;
    molbioSequences: NucleotideSequenceListItem[];
    molbioSequencesLoading: boolean;
    molbioSequenceSearch: string;
    onMolbioSequenceSearchChange: (value: string) => void;
    molbioSequencesHasMore: boolean;
    molbioSequencesFetchingMore: boolean;
    onLoadMoreMolbioSequences: () => void;
    includeAllLibrarySequences: boolean;
    onIncludeAllLibrarySequencesChange: (include: boolean) => void;
    exactStateRevisionLoading: boolean;
    selectedMolbioSequenceId: string;
    onSelectMolbioSequenceId: (sequenceId: string) => void;
    molbioRevisions: MolBioSequenceRevision[];
    molbioRevisionsLoading: boolean;
    molbioRevisionsError: boolean;
    selectedMolbioRevisionId: string;
    onSelectMolbioRevisionId: (revisionId: string) => void;
    selectedManagedReferenceRevisionId: string;
    selectedMolbioSequence: NucleotideSequenceListItem | null;
    selectedMolbioRevision: MolBioSequenceRevision | null;
    projectSequenceSummariesError: boolean;
    onRetryProjectSequenceSummaries: () => void;
    comparisonPanelSelectable: boolean;
    approvedComparisonPanelId: string;
    onSelectApprovedComparisonPanelId: (panelId: string) => void;
    approvedComparisonPanels: ApprovedComparisonPanel[];
    approvedComparisonAbsenceLabel?: string | null;
    onReferencesAdded: (records: Array<{ sequence_id: string; revision_id?: string | null }>, nextStateId?: string | null) => void;
}

export function ReferenceSection({
    selectedWorkflow,
    requiresReference,
    assembleOnly,
    showOptionalReference,
    onShowOptionalReferenceChange,
    onToggleAssembleOnly,
    onClearReferenceToBasecallingOnly,
    exactDomainExperimentId,
    molbioSequences,
    molbioSequencesLoading,
    molbioSequenceSearch,
    onMolbioSequenceSearchChange,
    molbioSequencesHasMore,
    molbioSequencesFetchingMore,
    onLoadMoreMolbioSequences,
    includeAllLibrarySequences,
    onIncludeAllLibrarySequencesChange,
    exactStateRevisionLoading,
    selectedMolbioSequenceId,
    onSelectMolbioSequenceId,
    molbioRevisions,
    molbioRevisionsLoading,
    molbioRevisionsError,
    selectedMolbioRevisionId,
    onSelectMolbioRevisionId,
    selectedManagedReferenceRevisionId,
    selectedMolbioSequence,
    selectedMolbioRevision,
    projectSequenceSummariesError,
    onRetryProjectSequenceSummaries,
    comparisonPanelSelectable,
    approvedComparisonPanelId,
    onSelectApprovedComparisonPanelId,
    approvedComparisonPanels,
    approvedComparisonAbsenceLabel,
    onReferencesAdded,
}: ReferenceSectionProps) {
    const showCollapsedOptional = !requiresReference
        && selectedWorkflow !== 'clone'
        && !showOptionalReference
        && !selectedMolbioSequenceId
        && !selectedMolbioRevisionId
        && !selectedManagedReferenceRevisionId;

    return (
        <section className={TASK_FLOW_PANEL} data-testid="immutable-molbio-reference-panel" data-ngs-section="reference" aria-labelledby="ngs-reference-heading">
            <h2 id="ngs-reference-heading" className={`${TASK_FLOW_LABEL} mb-3`}>Reference sequence</h2>
            {showCollapsedOptional ? (
                <div className="space-y-3 text-sm text-[var(--text-secondary)]">
                    <p>No reference needed for basecalling.</p>
                    <button type="button" onClick={() => onShowOptionalReferenceChange(true)} className="rounded border border-[var(--border-primary)] px-3 py-2 text-[var(--text-primary)]">Add optional reference</button>
                </div>
            ) : (
                <>
                    {selectedWorkflow === 'clone' && (
                        <button
                            type="button"
                            aria-pressed={assembleOnly}
                            data-testid="ngs-assemble-without-reference"
                            className={`mb-3 rounded border px-3 py-2 text-sm text-[var(--text-primary)] ${assembleOnly ? 'border-[var(--accent-primary)]' : 'border-[var(--border-primary)]'}`}
                            onClick={onToggleAssembleOnly}
                        >
                            No reference — assemble and annotate only
                        </button>
                    )}
                    {!requiresReference && selectedWorkflow !== 'clone' && (
                        <button type="button" onClick={onClearReferenceToBasecallingOnly}>No reference — basecalling only</button>
                    )}
                    <div className="mb-3">
                        <h3 className="text-sm font-semibold text-[var(--text-primary)]">{requiresReference ? 'This analysis needs a reference sequence' : 'Optional reference sequence'}</h3>
                        <p className="mt-1 text-xs text-[var(--text-secondary)]">
                            {requiresReference
                                ? 'Pick a sequence already in this Project, or add one below: paste it, upload FASTA/GenBank/CSV files, or choose saved sequences from Molecular Tools.'
                                : (assembleOnly
                                    ? 'The assembled consensus is annotated and reported. Expected-sequence checks are not run.'
                                    : 'Basecalling works without a reference. Add one if you also want reads aligned and checked against it.')}
                        </p>
                        {!exactDomainExperimentId && <p data-testid="ngs-no-project-note" className="mt-2 text-xs text-[var(--text-secondary)]">No Project is open, so this job runs on its own. <Link to="/projects" className="underline">Open a Project</Link> to keep the job and its sequences together (preferred).</p>}
                        {requiresReference && exactDomainExperimentId && molbioSequences.length === 0 && !molbioSequencesLoading && !exactStateRevisionLoading && (
                            <p role="alert" className="mt-2 rounded border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-2 text-xs text-[var(--warning)]">This Project has no reference sequences yet. Add one or several below.</p>
                        )}
                    </div>
                    <div className="mb-2 flex flex-wrap items-center gap-2">
                        <input
                            type="search"
                            aria-label="Search saved sequences"
                            placeholder="Search MolBio sequences by name…"
                            value={molbioSequenceSearch}
                            onChange={(event) => onMolbioSequenceSearchChange(event.target.value)}
                            className="min-w-[14rem] flex-1 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
                            data-testid="molbio-sequence-search"
                        />
                        {exactDomainExperimentId && (
                            <label className="inline-flex cursor-pointer items-center gap-1.5 text-xs text-[var(--text-secondary)]">
                                <input
                                    type="checkbox"
                                    checked={includeAllLibrarySequences}
                                    onChange={(event) => onIncludeAllLibrarySequencesChange(event.target.checked)}
                                    className="h-3.5 w-3.5 rounded border-[var(--border-primary)]"
                                />
                                Include full MolBio library
                            </label>
                        )}
                        {molbioSequencesHasMore && (
                            <button
                                type="button"
                                disabled={molbioSequencesFetchingMore}
                                onClick={onLoadMoreMolbioSequences}
                                className="rounded border border-[var(--border-primary)] px-2.5 py-1.5 text-xs text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                            >
                                {molbioSequencesFetchingMore ? 'Loading more…' : 'Load more sequences'}
                            </button>
                        )}
                    </div>
                    <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                        <label className="text-xs text-[var(--text-secondary)]">{exactDomainExperimentId && !includeAllLibrarySequences && !molbioSequenceSearch.trim() ? 'Project sequence' : 'Saved sequence'}
                            <select
                                value={selectedMolbioSequenceId}
                                onChange={(event) => onSelectMolbioSequenceId(event.target.value)}
                                className="mt-1 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-2 py-2 text-sm text-[var(--text-primary)]"
                                data-testid="molbio-sequence-selector"
                            >
                                <option value="">{exactDomainExperimentId && !includeAllLibrarySequences && !molbioSequenceSearch.trim() ? 'Select a Project sequence…' : 'Select a saved sequence…'}</option>
                                {molbioSequences.map((sequence) => <option key={sequence.id} value={sequence.id}>{sequence.name}</option>)}
                            </select>
                        </label>
                        <label className="text-xs text-[var(--text-secondary)]">Version
                            <select
                                value={selectedMolbioRevisionId}
                                onChange={(event) => onSelectMolbioRevisionId(event.target.value)}
                                disabled={!selectedMolbioSequenceId || molbioRevisionsLoading}
                                className="mt-1 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-2 py-2 text-sm text-[var(--text-primary)] disabled:cursor-not-allowed disabled:opacity-50"
                                data-testid="molbio-revision-selector"
                            >
                                <option value="">Select a version…</option>
                                {molbioRevisions.map((revision) => <option key={revision.id} value={revision.id}>{revisionLabel(revision)}</option>)}
                            </select>
                        </label>
                    </div>
                    {projectSequenceSummariesError && <p role="alert" className="mt-2 text-xs text-[var(--text-error)]">Some Project sequences could not be loaded. <button type="button" onClick={onRetryProjectSequenceSummaries}>Retry Project sequences</button></p>}
                    {molbioRevisionsError && <p className="mt-2 text-xs text-[var(--error)]">Unable to load revisions for this sequence.</p>}
                    {selectedMolbioSequence && selectedMolbioRevision && (
                        <div className="mt-3 grid grid-cols-2 gap-2 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)]/50 p-3 text-xs md:grid-cols-5" data-testid="molbio-revision-summary">
                            <div><div className="text-[var(--text-secondary)]">Sequence</div><div className="mt-1 text-[var(--text-primary)]">{selectedMolbioSequence.name}</div></div>
                            <div><div className="text-[var(--text-secondary)]">Revision</div><div className="mt-1 text-[var(--text-primary)]">{selectedMolbioRevision.revision_number}</div></div>
                            <div><div className="text-[var(--text-secondary)]">Revision ID</div><div className="mt-1 break-all font-mono text-[var(--text-primary)]">{selectedMolbioRevision.id}</div></div>
                            <div><div className="text-[var(--text-secondary)]">Digest</div><div className="mt-1 break-all font-mono text-[var(--text-primary)]">{selectedMolbioRevision.content_sha256}</div></div>
                            <div><div className="text-[var(--text-secondary)]">Topology / state</div><div className="mt-1 text-[var(--text-primary)]">{selectedMolbioRevision.topology} · {selectedMolbioRevision.is_current ? 'current' : 'historical'}</div></div>
                        </div>
                    )}
                    {comparisonPanelSelectable && (
                        <div className="mt-3 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)]/40 p-3">
                            <label className="block text-xs font-medium text-[var(--text-secondary)] mb-1">Approved comparison panel (optional)</label>
                            <select value={approvedComparisonPanelId} onChange={(event) => onSelectApprovedComparisonPanelId(event.target.value)} className="w-full rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-primary)]">
                                <option value="">No comparison panel</option>
                                {approvedComparisonPanels.map((panel) => <option key={panel.id} value={panel.id}>{panel.label}</option>)}
                            </select>
                            {approvedComparisonPanels.length === 0 && <p className="mt-1 text-xs text-[var(--text-secondary)]">{approvedComparisonAbsenceLabel || 'No approved comparison panels are available.'}</p>}
                            <p className="mt-1 text-xs text-[var(--text-secondary)]">Comparison panels do not replace the selected expected reference.</p>
                        </div>
                    )}
                    <div className="mt-3">
                        <ReferenceSequenceInputs key={exactDomainExperimentId} onAdded={onReferencesAdded} />
                    </div>
                </>
            )}
        </section>
    );
}
