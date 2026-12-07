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
    domainIntentBlocker: string | null;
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
    domainIntentBlocker,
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
    return (
        <>
            <label className="block text-xs font-semibold">Project
                <select
                    aria-label="Project"
                    value={selectedProject?.id ?? ''}
                    onChange={(event) => onChooseDestination(event.target.value || null)}
                    className="mt-1 block w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-primary)]"
                >
                    <option value="">Choose a Project…</option>
                    {projects.map((item) => <option key={item.id} value={item.id}>{item.name}</option>)}
                </select>
            </label>

            <label className="block text-xs font-semibold">Experiment
                <select
                    aria-label="Experiment"
                    value={destination?.domainExperimentId ?? ''}
                    disabled={!selectedProject || !choices.length || destinationsError || destinationsLoading}
                    onChange={(event) => onChooseDestination(
                        selectedProject?.id ?? null,
                        choices.find((item) => item.domainExperimentId === event.target.value),
                    )}
                    className="mt-1 block w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-primary)] disabled:opacity-50"
                >
                    <option value="" disabled>Choose an Experiment…</option>
                    {choices.map((item) => <option key={item.domainExperimentId} value={item.domainExperimentId}>{item.label || item.domainExperimentId}</option>)}
                </select>
            </label>

            {domainIntentBlocker ? (
                <p role="status" className="text-sm text-[var(--warning)]">
                    {domainIntentBlocker}{' '}
                    {destinationsError ? <button type="button" onClick={onRetryDestinations}>Retry</button> : null}
                </p>
            ) : null}

            <label className="block text-xs font-semibold text-[var(--text-secondary)]">Sample
                <select
                    aria-label="Sample"
                    value={selectedSample?.id ?? ''}
                    onChange={(event) => onSelectSample(event.target.value || null)}
                    disabled={!exactDomainExperimentId || samplesLoading}
                    className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-primary)] disabled:opacity-50"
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
                <p className="text-xs">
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
                <div className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]">
                    <div>Stable sample ID sent as existing <code>sample_id</code>: <span className="break-all font-mono text-[var(--text-primary)]">{selectedSample.id}</span></div>
                    <div className="mt-1">Sample revision (for reference): <span className="break-all font-mono text-[var(--text-primary)]">{selectedSample.current_revision_id}</span></div>
                </div>
            ) : (
                <div className="flex flex-wrap items-center gap-2">
                    <input
                        aria-label="Custom sample ID override"
                        type="text"
                        placeholder="Optional free-text Sample ID (if no MolBio sample picked)"
                        value={customSampleId}
                        onChange={(e) => onChangeCustomSampleId(e.target.value)}
                        maxLength={255}
                        className="w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-1.5 text-xs text-[var(--text-primary)]"
                    />
                </div>
            )}

            <label className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
                <input type="checkbox" checked={poolOutput} onChange={(e) => onChangePoolOutput(e.target.checked)} />
                <span>Pool output (combine output across samples)</span>
            </label>
        </>
    );
}
