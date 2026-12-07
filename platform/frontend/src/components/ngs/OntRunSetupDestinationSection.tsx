import { useState } from 'react';
import type { NativeWorkspace } from '../../lib/nativeProjectWorkspace';
import type { OntProjectOption, OntSampleOption } from './ontRunSetupHelpers';

interface OntRunSetupDestinationSectionProps {
    projects: OntProjectOption[];
    selectedProject?: OntProjectOption;
    choices: NativeWorkspace[];
    destination?: NativeWorkspace;
    destinationsLoading: boolean;
    destinationsError: boolean;
    onRetryDestinations: () => void;
    onChooseDestination: (projectId: string | null, choice?: NativeWorkspace) => void;
    destinationNote?: string | null;
    initialLinkExpanded?: boolean;
    onCreateExperiment?: (name: string) => Promise<void>;
    creatingExperiment?: boolean;
    createExperimentError?: string | null;
    exactDomainExperimentId: string | null;
    samples: OntSampleOption[];
    samplesLoadedCount: number;
    samplesTotalCount: number | null;
    samplesLoading: boolean;
    samplesHasNextPage: boolean;
    samplesFetchingNextPage: boolean;
    samplesErrorMessage: string | null;
    onFetchMoreSamples: () => void;
    selectedSample: OntSampleOption | null;
    onSelectSample: (sampleId: string | null) => void;
    customSampleId: string;
    onChangeCustomSampleId: (value: string) => void;
    poolOutput: boolean;
    onChangePoolOutput: (value: boolean) => void;
}

export default function OntRunSetupDestinationSection({
    projects,
    selectedProject,
    choices,
    destination,
    destinationsLoading,
    destinationsError,
    onRetryDestinations,
    onChooseDestination,
    destinationNote,
    initialLinkExpanded = false,
    onCreateExperiment,
    creatingExperiment = false,
    createExperimentError = null,
    exactDomainExperimentId,
    samples,
    samplesLoadedCount,
    samplesTotalCount,
    samplesLoading,
    samplesHasNextPage,
    samplesFetchingNextPage,
    samplesErrorMessage,
    onFetchMoreSamples,
    selectedSample,
    onSelectSample,
    customSampleId,
    onChangeCustomSampleId,
    poolOutput,
    onChangePoolOutput,
}: OntRunSetupDestinationSectionProps) {
    const [linkOpen, setLinkOpen] = useState(initialLinkExpanded);
    const [showCreateForm, setShowCreateForm] = useState(false);
    const [newExperimentName, setNewExperimentName] = useState('');

    const handleCreateExperiment = async () => {
        const trimmed = newExperimentName.trim();
        if (!trimmed || !onCreateExperiment) return;
        try {
            await onCreateExperiment(trimmed);
            setNewExperimentName('');
            setShowCreateForm(false);
        } catch {
            // Error is surfaced via createExperimentError from the parent mutation.
        }
    };

    return (
        <>
            <label className="block text-xs font-semibold text-[var(--text-secondary)]">
                Sample / Run Name
                <input
                    aria-label="Sample / Run Name"
                    type="text"
                    placeholder={selectedSample ? `Using linked sample: ${selectedSample.id}` : 'Optional run or sample name (e.g. plasmid_prep_01)'}
                    value={customSampleId}
                    onChange={(event) => onChangeCustomSampleId(event.target.value)}
                    disabled={Boolean(selectedSample)}
                    maxLength={255}
                    className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-primary)] disabled:opacity-50"
                />
            </label>

            <label className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
                <input type="checkbox" checked={poolOutput} onChange={(e) => onChangePoolOutput(e.target.checked)} />
                <span>Pool output (combine output across samples)</span>
            </label>

            <details
                open={linkOpen}
                onToggle={(event) => setLinkOpen(event.currentTarget.open)}
                className="space-y-3 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3"
            >
                <summary className="flex cursor-pointer items-center justify-between gap-2 text-xs font-semibold text-[var(--text-primary)]">
                    <span>Project, Experiment &amp; Sample Link (optional)</span>
                    <span className="font-normal text-[var(--text-secondary)]">
                        {selectedProject ? selectedProject.name : 'Standalone'}
                    </span>
                </summary>

                <div className="mt-3 space-y-3">
                    <label className="block text-xs font-semibold text-[var(--text-secondary)]">Project
                        <select
                            aria-label="Project"
                            value={selectedProject?.id ?? ''}
                            onChange={(event) => {
                                setShowCreateForm(false);
                                onChooseDestination(event.target.value || null);
                            }}
                            className="mt-1 block w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-2 text-sm text-[var(--text-primary)]"
                        >
                            <option value="">None (standalone run)</option>
                            {projects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                        </select>
                    </label>

                    <div className="space-y-2">
                        <div className="flex items-center justify-between gap-2">
                            <label htmlFor="ont-experiment-select" className="text-xs font-semibold text-[var(--text-secondary)]">
                                Experiment
                            </label>
                            {selectedProject && onCreateExperiment ? (
                                <button
                                    type="button"
                                    onClick={() => setShowCreateForm((open) => !open)}
                                    className="text-xs font-medium text-[var(--text-action)] hover:underline"
                                >
                                    {showCreateForm ? 'Cancel' : '+ Create new experiment'}
                                </button>
                            ) : null}
                        </div>
                        <select
                            id="ont-experiment-select"
                            aria-label="Experiment"
                            value={destination?.domainExperimentId ?? ''}
                            disabled={!selectedProject || !choices.length || destinationsError || destinationsLoading}
                            onChange={(event) => onChooseDestination(
                                selectedProject?.id ?? null,
                                choices.find((item) => item.domainExperimentId === event.target.value),
                            )}
                            className="block w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-2 text-sm text-[var(--text-primary)] disabled:opacity-50"
                        >
                            <option value="">None (standalone)</option>
                            {choices.map((item) => <option key={item.domainExperimentId} value={item.domainExperimentId}>{item.label || item.domainExperimentId}</option>)}
                        </select>

                        {selectedProject && showCreateForm && onCreateExperiment ? (
                            <div className="flex flex-wrap items-center gap-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2">
                                <input
                                    aria-label="New experiment name"
                                    type="text"
                                    placeholder="New experiment name"
                                    value={newExperimentName}
                                    onChange={(event) => setNewExperimentName(event.target.value)}
                                    disabled={creatingExperiment}
                                    maxLength={120}
                                    className="min-w-0 flex-1 rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
                                />
                                <button
                                    type="button"
                                    disabled={creatingExperiment || !newExperimentName.trim()}
                                    onClick={() => void handleCreateExperiment()}
                                    className="rounded-md bg-[var(--accent-primary)] px-3 py-1.5 text-xs font-semibold text-[var(--text-on-accent)] disabled:cursor-not-allowed disabled:opacity-50"
                                >
                                    {creatingExperiment ? 'Creating…' : 'Create'}
                                </button>
                            </div>
                        ) : null}
                        {createExperimentError ? (
                            <p role="alert" className="text-xs text-[var(--warning)]">{createExperimentError}</p>
                        ) : null}
                    </div>

                    {destinationNote ? (
                        <p role="status" className="text-xs text-[var(--text-secondary)]">
                            {destinationNote}{' '}
                            {destinationsError ? (
                                <button type="button" onClick={onRetryDestinations} className="text-[var(--text-action)] hover:underline">
                                    Retry
                                </button>
                            ) : null}
                        </p>
                    ) : null}

                    <label className="block text-xs font-semibold text-[var(--text-secondary)]">MolBio Sample
                        <select
                            aria-label="Sample"
                            value={selectedSample?.id ?? ''}
                            onChange={(event) => onSelectSample(event.target.value || null)}
                            disabled={!exactDomainExperimentId || samplesLoading}
                            className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-2 text-sm text-[var(--text-primary)] disabled:opacity-50"
                        >
                            <option value="">No sample selected</option>
                            {samples.map((sample) => (
                                <option key={sample.id} value={sample.id}>
                                    {sample.id} · revision {sample.current_revision_id}
                                </option>
                            ))}
                        </select>
                    </label>

                    {samplesTotalCount !== null ? (
                        <p className="text-xs text-[var(--text-secondary)]">
                            Loaded {samplesLoadedCount} of {samplesTotalCount} samples (only revision-bearing samples are selectable).
                        </p>
                    ) : null}
                    {samplesHasNextPage ? (
                        <button type="button" disabled={samplesFetchingNextPage} onClick={onFetchMoreSamples} className="text-xs text-[var(--text-action)] hover:underline">
                            Load more samples
                        </button>
                    ) : null}
                    {samplesErrorMessage ? (
                        <p role="alert" className="text-xs text-[var(--warning)]">
                            Exact domain samples could not be loaded: {samplesErrorMessage}
                        </p>
                    ) : null}
                    {selectedSample ? (
                        <div className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2.5 text-xs text-[var(--text-secondary)]">
                            <div>Stable sample ID: <span className="break-all font-mono text-[var(--text-primary)]">{selectedSample.id}</span></div>
                            <div className="mt-1">Sample revision: <span className="break-all font-mono text-[var(--text-primary)]">{selectedSample.current_revision_id}</span></div>
                        </div>
                    ) : null}
                </div>
            </details>
        </>
    );
}
