import { JobLauncherRecentRunsStrip, JobLauncherSavedTemplatesRail } from '../../components/JobLauncherQuickStart';
import { getModelDocumentationLinks, getModelLicenseLinks } from '../../components/ModelDocumentationLinks';
import {
    getCompactStageTools,
    getCompactTemplateDescription,
    getTemplateDocumentationTopics,
    getTemplateIconLabel,
} from './jobSubmissionHelpers';
import type { JobSubmissionState } from './useJobSubmissionState';

interface WorkflowTemplateCardProps {
    template: UntypedApiValue;
    isSelected: boolean;
    onSelect: (templateId: string) => void;
}

function WorkflowTemplateCard({ template, isSelected, onSelect }: WorkflowTemplateCardProps) {
    const docTopics = getTemplateDocumentationTopics(template);
    const docLinks = getModelDocumentationLinks(docTopics);
    const licenseLinks = getModelLicenseLinks(docTopics);
    const accentColor = template.id === 'molecular_dynamics' ? '#38BDF8' : (template.color || '#83A7FF');

    return (
        <div
            onClick={() => onSelect(template.id)}
            className={`group relative z-0 flex min-h-[215px] min-w-0 cursor-pointer flex-col rounded-xl border border-t-2 p-4 transition-all hover:z-40 focus-within:z-40 ${
                template.experimental
                    ? isSelected
                        ? 'border-orange-400/60 bg-orange-500/10 shadow-xl'
                        : 'border-orange-500/25 bg-orange-500/5 hover:border-orange-400/50 hover:shadow-lg'
                    : isSelected
                        ? 'border-[var(--accent-primary)] shadow-xl'
                        : 'border-[var(--border-primary)] hover:-translate-y-0.5 hover:border-[var(--border-secondary)] hover:bg-[var(--card-hover)] hover:shadow-lg'
            } bg-[var(--card-bg)] text-[var(--text-primary)]`}
            style={{
                borderTopColor: accentColor,
                boxShadow: isSelected
                    ? template.experimental
                        ? '0 10px 34px rgba(251, 146, 60, 0.18)'
                        : '0 8px 30px color-mix(in srgb, var(--accent-primary) 35%, transparent)'
                    : 'var(--shadow-card)',
            }}
        >
            <div className="mb-2.5 flex items-start justify-between gap-2.5">
                <div className="flex min-w-0 items-center gap-2.5">
                    <div
                        className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border text-xs font-extrabold tracking-wide"
                        style={{ backgroundColor: `${accentColor}20`, color: accentColor, borderColor: `${accentColor}40` }}
                    >
                        {getTemplateIconLabel(template)}
                    </div>
                    <h3 className="text-[15.5px] font-bold leading-snug text-[var(--text-primary)]">
                        {template.name}
                    </h3>
                </div>
                <div className="flex shrink-0 items-center gap-1.5">
                    {template.experimental && (
                        <span className="whitespace-nowrap rounded-full border border-orange-400/25 bg-orange-500/10 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-orange-300">
                            Experimental Alpha
                        </span>
                    )}
                    {(docLinks.length > 0 || licenseLinks.length > 0) && (
                        <div className="group/docs relative inline-block" onClick={(event) => event.stopPropagation()}>
                            <span
                                className="inline-flex whitespace-nowrap rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)]/70 px-2 py-0.5 text-[10px] font-bold uppercase tracking-[0.06em] text-[var(--text-secondary)] transition-colors group-hover/docs:border-blue-400/60 group-hover/docs:text-blue-200 group-focus-within/docs:border-blue-400/60 group-focus-within/docs:text-blue-200"
                                tabIndex={0}
                                aria-haspopup="true"
                            >
                                Docs &amp; Licenses
                            </span>
                            <div
                                data-bms-workflow-doc-hover="true"
                                className="pointer-events-none absolute right-0 top-full z-40 hidden w-[min(20.5rem,85vw)] pt-1.5 group-hover/docs:block group-hover/docs:pointer-events-auto group-focus-within/docs:block group-focus-within/docs:pointer-events-auto"
                            >
                                <div className="flex max-h-[26rem] flex-col gap-2 overflow-y-auto rounded-lg border border-slate-700 bg-slate-950 p-2.5 shadow-2xl">
                                {docLinks.length > 0 && (
                                    <div>
                                        <div className="mb-1 text-[9px] font-semibold uppercase tracking-[0.14em] text-slate-400">Documentation</div>
                                        <div className="flex flex-wrap gap-1">
                                            {docLinks.map((link) => (
                                                <a
                                                    key={link.href}
                                                    href={link.href}
                                                    target="_blank"
                                                    rel="noreferrer"
                                                    onClick={(event) => event.stopPropagation()}
                                                    className="inline-flex rounded-md border border-slate-600 bg-slate-900 px-2 py-1 text-[10px] font-medium text-slate-200 transition-colors hover:border-blue-400/60 hover:text-blue-200"
                                                >
                                                    {link.label}
                                                </a>
                                            ))}
                                        </div>
                                    </div>
                                )}
                                {licenseLinks.length > 0 && (
                                    <div data-bms-workflow-license-hover="true" className="border-t border-slate-800 pt-2">
                                        <div className="mb-1 text-[9px] font-semibold uppercase tracking-[0.14em] text-slate-400">Licenses</div>
                                        <div className="flex flex-wrap gap-1">
                                            {licenseLinks.map((link) => (
                                                <a
                                                    key={link.href}
                                                    href={link.href}
                                                    target="_blank"
                                                    rel="noreferrer"
                                                    onClick={(event) => event.stopPropagation()}
                                                    className="inline-flex rounded-md border border-slate-700 bg-slate-900/70 px-2 py-1 text-[10px] font-medium text-slate-300 transition-colors hover:border-amber-400/60 hover:text-amber-200"
                                                >
                                                    {link.label}
                                                </a>
                                            ))}
                                        </div>
                                    </div>
                                )}
                                </div>
                            </div>
                        </div>
                    )}
                </div>
            </div>
            <p className="mb-3.5 text-xs leading-relaxed text-[var(--text-secondary)]">
                {getCompactTemplateDescription(template)}
            </p>
            <div className="mt-auto flex flex-col gap-2.5 border-t border-[var(--border-primary)]/60 pt-2.5">
                <div className="flex flex-wrap items-center gap-1 text-[11px]">
                    {getCompactStageTools(template).map((tool: string, idx: number, list: string[]) => (
                        <div key={idx} className="flex items-center gap-1">
                            <span
                                className="rounded border px-1.5 py-0.5 font-semibold leading-tight"
                                style={{ backgroundColor: `${accentColor}1a`, color: accentColor, borderColor: `${accentColor}33` }}
                            >
                                {tool}
                            </span>
                            {idx < list.length - 1 && (
                                <span className="text-[var(--text-muted)]">→</span>
                            )}
                        </div>
                    ))}
                </div>
                <div className="flex justify-end">
                    <span className="text-xs font-semibold text-[var(--accent-primary)] transition-colors group-hover:text-[var(--link-hover)]">
                        Configure workflow &rarr;
                    </span>
                </div>
            </div>
        </div>
    );
}

interface TemplateChooserLandingProps {
    state: JobSubmissionState;
    browserDefaultPolicy: string;
    savedTemplates: UntypedApiValue[];
}

export function TemplateChooserLanding({
    state,
    browserDefaultPolicy,
    savedTemplates,
}: TemplateChooserLandingProps) {
    const {
        wizardMode,
        selectedTemplateId,
        experimentalTemplateCards,
        workflowTemplateCards,
        handleTemplateCardSelect,
        projectSetup,
        savedTemplatesQuery,
        routeUserTemplate,
        openTemplateManager,
        isChooserLanding,
        cloningJobId,
        handleCloneRecentJob,
    } = state;

    if (wizardMode === 'experimental') {
        return (
            <>
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-xs font-bold uppercase tracking-[0.06em] text-[var(--text-secondary)]">
                        Choose active alpha:
                    </p>
                    <span className="text-xs text-[var(--text-muted)]">
                        Alpha: launch controls here; method docs linked.
                    </span>
                </div>
                <div data-bms-workflow-cards-grid="true" className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
                    {experimentalTemplateCards.map((template: UntypedApiValue) => (
                        <WorkflowTemplateCard
                            key={template.id}
                            template={template}
                            isSelected={selectedTemplateId === template.id}
                            onSelect={handleTemplateCardSelect}
                        />
                    ))}
                </div>
                {experimentalTemplateCards.length === 0 && (
                    <div className="rounded-xl border border-[var(--border-primary)] bg-[var(--card-bg)] px-4 py-6 text-sm text-[var(--text-secondary)]">
                        No experimental workflows are currently exposed in this branch.
                    </div>
                )}
            </>
        );
    }

    return (
        <>
            <div className={projectSetup.active
                ? 'grid grid-cols-1 gap-4'
                : 'grid grid-cols-1 items-stretch gap-4 xl:grid-cols-[minmax(0,1fr)_330px] 2xl:grid-cols-[minmax(0,1fr)_390px]'}
            >
                <div className="flex min-w-0 flex-col">
                    <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                        <span className="text-xs font-bold uppercase tracking-[0.06em] text-[var(--text-secondary)]">
                            Workflows ({workflowTemplateCards.length})
                        </span>
                        <span className="text-xs text-[var(--text-muted)]">
                            Select a workflow
                        </span>
                    </div>
                    <div data-bms-workflow-cards-grid="true" className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
                        {workflowTemplateCards.map((template: UntypedApiValue) => (
                            <WorkflowTemplateCard
                                key={template.id}
                                template={template}
                                isSelected={selectedTemplateId === template.id}
                                onSelect={handleTemplateCardSelect}
                            />
                        ))}
                    </div>
                    <div className="mt-3 rounded-lg border border-[var(--border-primary)]/80 bg-[var(--bg-primary)]/50 px-3 py-2 text-[11.5px] leading-relaxed text-[var(--text-muted)]">
                        Remote transfer default: <strong className="text-[var(--text-secondary)]">{browserDefaultPolicy}</strong> (saved per job; clones preserve policy).
                    </div>
                </div>
                {!projectSetup.active && (
                    <JobLauncherSavedTemplatesRail
                        templates={savedTemplates}
                        isLoading={savedTemplatesQuery.isLoading}
                        onSelectTemplate={routeUserTemplate}
                        onOpenTemplateManager={() => openTemplateManager({})}
                    />
                )}
            </div>
            {!projectSetup.active && (
                <JobLauncherRecentRunsStrip
                    enabled={isChooserLanding && wizardMode === 'templates'}
                    cloningJobId={cloningJobId}
                    onCloneJob={handleCloneRecentJob}
                />
            )}
        </>
    );
}
