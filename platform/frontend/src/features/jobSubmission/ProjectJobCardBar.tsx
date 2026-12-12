import { Link } from 'react-router-dom';
import type { ProjectJobCardEffectiveState, ProjectJobCardState } from '../../lib/api';
import type { ProjectHubExperimentSummary } from '../../lib/projectManager';

const ACTIVE_LOCKED_STATES = new Set<ProjectJobCardEffectiveState>([
    'queued',
    'preparing',
    'running',
    'awaiting_input',
]);

const STATE_BADGE_STYLES: Record<string, { label: string; className: string }> = {
    new: { label: 'New card', className: 'border-sky-500/40 bg-sky-500/15 text-sky-200' },
    draft: { label: 'Draft', className: 'border-slate-500/40 bg-slate-500/15 text-slate-200' },
    staged: { label: 'Staged', className: 'border-amber-500/40 bg-amber-500/15 text-amber-200' },
    template: { label: 'Template', className: 'border-purple-500/40 bg-purple-500/15 text-purple-200' },
    queued: { label: 'Queued', className: 'border-blue-500/40 bg-blue-500/15 text-blue-200' },
    preparing: { label: 'Preparing', className: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200' },
    running: { label: 'Running', className: 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200' },
    awaiting_input: { label: 'Awaiting Input', className: 'border-orange-500/40 bg-orange-500/15 text-orange-200' },
};

export interface ProjectJobCardBarProps {
    projectId: string;
    projectName: string;
    isCreateMode: boolean;
    effectiveState: ProjectJobCardEffectiveState | null;
    cardName: string;
    onCardNameChange: (name: string) => void;
    experimentId: string | null;
    experiments: ProjectHubExperimentSummary[];
    onExperimentChange: (experimentId: string | null) => void;
    canSave: boolean;
    saving: boolean;
    saveConfirmation: string | null;
    saveError: string | null;
    onSave: (cardState: ProjectJobCardState) => void | Promise<void>;
}

export function ProjectJobCardBar({
    projectId,
    projectName,
    isCreateMode,
    effectiveState,
    cardName,
    onCardNameChange,
    experimentId,
    experiments,
    onExperimentChange,
    canSave,
    saving,
    saveConfirmation,
    saveError,
    onSave,
}: ProjectJobCardBarProps) {
    const badgeKey = isCreateMode || !effectiveState ? 'new' : effectiveState;
    const badge = STATE_BADGE_STYLES[badgeKey] ?? STATE_BADGE_STYLES.draft;
    const isActiveLocked = Boolean(effectiveState && ACTIVE_LOCKED_STATES.has(effectiveState));
    const hasSelectedExperimentInList = !experimentId || experiments.some((exp) => exp.id === experimentId);

    return (
        <aside
            aria-label="Project job card bar" aria-busy={saving}
            className="mb-4 rounded-xl border border-blue-500/35 bg-[var(--bg-secondary)]/95 px-4 py-3 shadow-sm"
        >
            <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex min-w-0 flex-wrap items-center gap-2.5">
                    <span className="text-[11px] font-semibold uppercase tracking-[0.14em] text-blue-300">
                        Project
                    </span>
                    <span className="max-w-[16rem] truncate text-sm font-semibold text-[var(--text-primary)]" title={projectName}>
                        {projectName}
                    </span>
                    <span
                        data-card-state-badge={badgeKey}
                        className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${badge.className}`}
                    >
                        {badge.label}
                    </span>
                </div>

                <div className="flex flex-1 flex-wrap items-center gap-2.5 sm:min-w-[20rem]">
                    <label className="flex min-w-[12rem] flex-1 items-center gap-2 text-xs text-[var(--text-secondary)]">
                        <span className="whitespace-nowrap font-medium">Card name</span>
                        <input
                            type="text"
                            aria-label="Card name"
                            placeholder="Job card name"
                            value={cardName}
                            onChange={(event) => onCardNameChange(event.target.value)}
                            className="w-full min-w-[9rem] rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs text-[var(--text-primary)] focus:border-blue-400 focus:outline-none"
                        />
                    </label>
                    <label className="flex items-center gap-2 text-xs text-[var(--text-secondary)]">
                        <span className="whitespace-nowrap font-medium">Experiment</span>
                        <select
                            aria-label="Experiment"
                            value={experimentId ?? ''}
                            onChange={(event) => onExperimentChange(event.target.value || null)}
                            className="max-w-[14rem] rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs text-[var(--text-primary)] focus:border-blue-400 focus:outline-none"
                        >
                            <option value="">No experiment</option>
                            {!hasSelectedExperimentInList && experimentId && (
                                <option value={experimentId}>{experimentId}</option>
                            )}
                            {experiments.map((exp) => (
                                <option key={exp.id} value={exp.id}>
                                    {exp.name}
                                </option>
                            ))}
                        </select>
                    </label>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                    <button
                        type="button"
                        disabled={saving || !canSave}
                        onClick={() => void onSave('draft')}
                        className="rounded-lg border border-slate-500/60 bg-slate-800/80 px-3 py-1.5 text-xs font-semibold text-slate-100 transition-colors hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                        Save Draft
                    </button>
                    <button
                        type="button"
                        disabled={saving || !canSave}
                        onClick={() => void onSave('staged')}
                        className="rounded-lg bg-blue-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-blue-500 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                        Save &amp; Stage
                    </button>
                    <button
                        type="button"
                        disabled={saving || !canSave}
                        onClick={() => void onSave('template')}
                        className="rounded-lg border border-purple-400/50 bg-purple-500/15 px-3 py-1.5 text-xs font-semibold text-purple-200 transition-colors hover:bg-purple-500/25 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                        Save as Template
                    </button>
                    <Link
                        to={`/projects/${encodeURIComponent(projectId)}`}
                        className="rounded-lg border border-[var(--border-secondary)] bg-[var(--bg-primary)] px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)]"
                    >
                        Back to Project
                    </Link>
                </div>
            </div>

            {!canSave && (
                <p className="mt-2 text-xs text-[var(--text-secondary)]">
                    Select a workflow below to configure and save this job card.
                </p>
            )}
            {isActiveLocked && (
                <p className="mt-2 text-xs text-amber-200">
                    This card currently has an active job ({badge.label}). Unqueue it from the Project Hub before modifying settings, or click Save as Template to save a reusable copy.
                </p>
            )}
            {saveConfirmation && (
                <p role="status" className="mt-2 rounded-lg border border-emerald-500/40 bg-emerald-950/40 px-3 py-1.5 text-xs text-emerald-200">
                    {saveConfirmation}
                </p>
            )}
            {saveError && (
                <p role="alert" className="mt-2 rounded-lg border border-red-500/40 bg-red-950/40 px-3 py-1.5 text-xs text-red-200">
                    {saveError}
                </p>
            )}
        </aside>
    );
}
