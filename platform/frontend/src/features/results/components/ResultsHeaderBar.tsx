import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import type { Job } from '../../../lib/api';
import { predictionJobLabel } from '../../../lib/designFriendlyLabel';
import { resolveApiResourceUrl } from '../../../runtime/tailnetEnvironment';
import { JobCategoryFilter } from '../../../components/dashboard/JobCategoryFilter';
import { BMS_CONTROL, BMS_PANEL_SURFACE } from '../../../components/ui/bmsStyle';
import { themedInputStyle, themedInsetStyle, themedMutedInsetStyle, themedSelectedStyle } from '../../../components/ProteinDesignWorkflow';
import { formatLineagePathSummary, formatSourceSummary } from '../modelRecordHelpers';
import { useResultsView } from '../resultsViewContext';
import { DataViewerQueryError } from './ResultsPrimitives';

export interface ExecutionReadbackDeviation {
    stage_id: string;
    code: string;
    message: string;
    severity: 'info' | 'warning' | 'error';
}

export interface ExecutionReadbackStage {
    stage_id: string;
    label: string;
    model_key: string | null;
    state: string;
    observation_kind: 'preview_intent' | 'observed' | 'partial' | 'unknown';
    backend: string;
    planned_backend: string | null;
    effective_variant: string | null;
    model_version: string | null;
    implementation_revision: string | null;
    build_receipt_status: 'pending' | 'verified' | 'unverified' | 'unknown';
    build_provenance_sha256: string | null;
    eligibility_status: string | null;
    deviations: ExecutionReadbackDeviation[];
}

export interface ExecutionReadbackLink {
    rel: string;
    label: string;
    href: string;
}

export interface ExecutionReadbackSummary {
    schema: string;
    evidence_kind: 'preview_intent' | 'execution_observation' | 'partial_observation' | 'legacy_unknown';
    is_preview: boolean;
    label_basis: string;
    has_mixed_backends: boolean;
    backends: string[];
    effective_variant: string | null;
    effective_variants: string[];
    model_version: string | null;
    implementation_revision: string | null;
    build_receipt: {
        status: 'pending' | 'verified' | 'unverified' | 'unknown';
        label: string;
        sha256: string | null;
        upstream_commit: string | null;
        cpp_submodule_commit: string | null;
        patch_set_sha256: string | null;
        revisions: string[];
    };
    stages: ExecutionReadbackStage[];
    deviations: ExecutionReadbackDeviation[];
    available_evidence: {
        has_stage_decisions: boolean;
        has_build_receipt: boolean;
        has_publication_receipt: boolean;
        has_sample_accounting: boolean;
        sample_accounting_summary: {
            expected_sample_count: number | null;
            observed_sample_count: number | null;
            missing_count: number;
            incomplete_role_count: number;
            duplicate_count: number;
            extra_count: number;
            complete: boolean;
        } | null;
        links: ExecutionReadbackLink[];
    };
    live_install_consulted: boolean;
}

const asRecord = (value: unknown): Record<string, unknown> | null =>
    value != null && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : null;

const cleanText = (value: unknown): string | null =>
    typeof value === 'string' && value.trim() ? value.trim() : null;

const PREVIEW_STATUSES = new Set(['preview', 'draft', 'queued', 'pending', 'preparing', 'paused']);

/** Read R1.13 execution readback strictly from persisted Job payload; never consults live installs. */
export function extractExecutionReadback(job: Job | null | undefined): ExecutionReadbackSummary | null {
    if (!job) return null;
    const provenance = asRecord(job.provenance);
    const raw = asRecord(provenance?.execution_readback);
    if (raw && raw.schema === 'bms.execution_readback.v1' && Array.isArray(raw.stages)) {
        const rawReceipt = asRecord(raw.build_receipt);
        const rawAvail = asRecord(raw.available_evidence);
        const stages: ExecutionReadbackStage[] = raw.stages
            .map((entry) => asRecord(entry))
            .filter((entry): entry is Record<string, unknown> => entry !== null)
            .map((entry) => ({
                stage_id: cleanText(entry.stage_id) ?? job.model_id,
                label: cleanText(entry.label) ?? cleanText(entry.stage_id) ?? job.model_id,
                model_key: cleanText(entry.model_key),
                state: cleanText(entry.state) ?? 'unknown',
                observation_kind: (
                    entry.observation_kind === 'preview_intent'
                    || entry.observation_kind === 'observed'
                    || entry.observation_kind === 'partial'
                    || entry.observation_kind === 'unknown'
                ) ? entry.observation_kind : 'unknown',
                backend: cleanText(entry.backend) ?? 'unknown',
                planned_backend: cleanText(entry.planned_backend),
                effective_variant: cleanText(entry.effective_variant),
                model_version: cleanText(entry.model_version),
                implementation_revision: entry.implementation_revision === null ? null : (cleanText(entry.implementation_revision) ?? 'unknown'),
                build_receipt_status: (
                    entry.build_receipt_status === 'pending'
                    || entry.build_receipt_status === 'verified'
                    || entry.build_receipt_status === 'unverified'
                    || entry.build_receipt_status === 'unknown'
                ) ? entry.build_receipt_status : 'unknown',
                build_provenance_sha256: cleanText(entry.build_provenance_sha256),
                eligibility_status: cleanText(entry.eligibility_status),
                deviations: Array.isArray(entry.deviations)
                    ? entry.deviations
                        .map((d) => asRecord(d))
                        .filter((d): d is Record<string, unknown> => d !== null)
                        .map((d) => ({
                            stage_id: cleanText(d.stage_id) ?? cleanText(entry.stage_id) ?? job.model_id,
                            code: cleanText(d.code) ?? 'deviation',
                            message: cleanText(d.message) ?? cleanText(d.code) ?? 'Runtime deviation',
                            severity: d.severity === 'error' || d.severity === 'warning' || d.severity === 'info' ? d.severity : 'warning',
                        }))
                    : [],
            }));
        const deviations: ExecutionReadbackDeviation[] = Array.isArray(raw.deviations)
            ? raw.deviations
                .map((d) => asRecord(d))
                .filter((d): d is Record<string, unknown> => d !== null)
                .map((d) => ({
                    stage_id: cleanText(d.stage_id) ?? job.model_id,
                    code: cleanText(d.code) ?? 'deviation',
                    message: cleanText(d.message) ?? cleanText(d.code) ?? 'Runtime deviation',
                    severity: d.severity === 'error' || d.severity === 'warning' || d.severity === 'info' ? d.severity : 'warning',
                }))
            : [];
        const evidenceKind = (
            raw.evidence_kind === 'preview_intent'
            || raw.evidence_kind === 'execution_observation'
            || raw.evidence_kind === 'partial_observation'
            || raw.evidence_kind === 'legacy_unknown'
        ) ? raw.evidence_kind : 'legacy_unknown';
        const isPreview = Boolean(raw.is_preview) || evidenceKind === 'preview_intent';
        const links: ExecutionReadbackLink[] = Array.isArray(rawAvail?.links)
            ? rawAvail.links
                .map((item) => asRecord(item))
                .filter((item): item is Record<string, unknown> => item !== null)
                .flatMap((item) => {
                    const rel = cleanText(item.rel);
                    const label = cleanText(item.label);
                    const href = cleanText(item.href);
                    // Never surface a log endpoint in execution readback.
                    if (!rel || !label || !href || rel.toLowerCase().includes('log') || href.toLowerCase().includes('/logs')) return [];
                    return [{ rel, label, href }];
                })
            : [];
        const rawAcc = asRecord(rawAvail?.sample_accounting_summary);
        return {
            schema: 'bms.execution_readback.v1',
            evidence_kind: evidenceKind,
            is_preview: isPreview,
            label_basis: cleanText(raw.label_basis) ?? (isPreview ? 'planned_intent' : 'legacy_unrecorded'),
            has_mixed_backends: Boolean(raw.has_mixed_backends),
            backends: Array.isArray(raw.backends) && raw.backends.length > 0
                ? raw.backends.map((b) => String(b))
                : ['unknown'],
            effective_variant: cleanText(raw.effective_variant),
            effective_variants: Array.isArray(raw.effective_variants)
                ? raw.effective_variants.map((v) => String(v)).filter(Boolean)
                : [],
            model_version: cleanText(raw.model_version),
            implementation_revision: raw.implementation_revision === null
                ? null
                : (cleanText(raw.implementation_revision) ?? 'unknown'),
            build_receipt: {
                status: (
                    rawReceipt?.status === 'pending'
                    || rawReceipt?.status === 'verified'
                    || rawReceipt?.status === 'unverified'
                    || rawReceipt?.status === 'unknown'
                ) ? rawReceipt.status : (isPreview ? 'pending' : 'unknown'),
                label: cleanText(rawReceipt?.label) ?? (isPreview ? 'Pending execution' : 'unknown'),
                sha256: cleanText(rawReceipt?.sha256),
                upstream_commit: cleanText(rawReceipt?.upstream_commit),
                cpp_submodule_commit: cleanText(rawReceipt?.cpp_submodule_commit),
                patch_set_sha256: cleanText(rawReceipt?.patch_set_sha256),
                revisions: Array.isArray(rawReceipt?.revisions) ? rawReceipt.revisions.map((r) => String(r)).filter(Boolean) : [],
            },
            stages,
            deviations,
            available_evidence: {
                has_stage_decisions: Boolean(rawAvail?.has_stage_decisions),
                has_build_receipt: Boolean(rawAvail?.has_build_receipt),
                has_publication_receipt: Boolean(rawAvail?.has_publication_receipt),
                has_sample_accounting: Boolean(rawAvail?.has_sample_accounting),
                sample_accounting_summary: rawAcc ? {
                    expected_sample_count: typeof rawAcc.expected_sample_count === 'number' ? rawAcc.expected_sample_count : null,
                    observed_sample_count: typeof rawAcc.observed_sample_count === 'number' ? rawAcc.observed_sample_count : null,
                    missing_count: typeof rawAcc.missing_count === 'number' ? rawAcc.missing_count : 0,
                    incomplete_role_count: typeof rawAcc.incomplete_role_count === 'number' ? rawAcc.incomplete_role_count : 0,
                    duplicate_count: typeof rawAcc.duplicate_count === 'number' ? rawAcc.duplicate_count : 0,
                    extra_count: typeof rawAcc.extra_count === 'number' ? rawAcc.extra_count : 0,
                    complete: Boolean(rawAcc.complete),
                } : null,
                links,
            },
            live_install_consulted: false,
        };
    }

    // Fallback for legacy/unprojected job payloads: strictly report unknown for terminal records, never guess live installs.
    const status = String(job.status ?? 'unknown').trim().toLowerCase();
    const isPreview = PREVIEW_STATUSES.has(status);
    return {
        schema: 'bms.execution_readback.v1',
        evidence_kind: isPreview ? 'preview_intent' : 'legacy_unknown',
        is_preview: isPreview,
        label_basis: isPreview ? 'planned_intent' : 'legacy_unrecorded',
        has_mixed_backends: false,
        backends: ['unknown'],
        effective_variant: null,
        effective_variants: [],
        model_version: null,
        implementation_revision: isPreview ? null : 'unknown',
        build_receipt: {
            status: isPreview ? 'pending' : 'unknown',
            label: isPreview ? 'Pending execution' : 'unknown',
            sha256: null,
            upstream_commit: null,
            cpp_submodule_commit: null,
            patch_set_sha256: null,
            revisions: [],
        },
        stages: [
            {
                stage_id: job.model_id || 'unknown',
                label: job.model_id || 'unknown',
                model_key: job.model_id || null,
                state: status || 'unknown',
                observation_kind: isPreview ? 'preview_intent' : 'unknown',
                backend: 'unknown',
                planned_backend: null,
                effective_variant: null,
                model_version: null,
                implementation_revision: isPreview ? null : 'unknown',
                build_receipt_status: isPreview ? 'pending' : 'unknown',
                build_provenance_sha256: null,
                eligibility_status: null,
                deviations: [],
            },
        ],
        deviations: [],
        available_evidence: {
            has_stage_decisions: false,
            has_build_receipt: false,
            has_publication_receipt: false,
            has_sample_accounting: false,
            sample_accounting_summary: null,
            links: [],
        },
        live_install_consulted: false,
    };
}

function formatBackendLabel(backend: string): string {
    if (backend === 'colabfold_cuda') return 'colabfold_cuda';
    if (backend === 'pytorch') return 'PyTorch reference';
    if (backend === 'boltz_api') return 'Boltz API';
    if (backend === 'unknown') return 'unknown';
    return backend;
}

function evidenceKindPresentation(kind: ExecutionReadbackSummary['evidence_kind']) {
    if (kind === 'preview_intent') {
        return { label: 'Preview intent', accent: 'var(--accent-primary)' };
    }
    if (kind === 'execution_observation') {
        return { label: 'Observed execution', accent: 'var(--success)' };
    }
    if (kind === 'partial_observation') {
        return { label: 'Partial observation', accent: 'var(--warning)' };
    }
    return { label: 'Legacy · unrecorded', accent: 'var(--text-muted)' };
}

interface ResultsHeaderBarProps {
    resultModelSelector: ReactNode;
    mdHandoffAvailable: boolean;
    mdHandoffButton: (primary?: boolean) => ReactNode;
}

export function ResultsHeaderBar({ resultModelSelector, mdHandoffAvailable, mdHandoffButton }: ResultsHeaderBarProps) {
    const {
        selectedJobId,
        activeTab,
        returnParams,
        safeReturnTo,
        isPopulationsView,
        populationRunId,
        openPopulationsView,
        closePopulationsView,
        jobSelectorRef,
        categoryVisibility,
        setCategoryVisibility,
        showJobSelectorMenu,
        setShowJobSelectorMenu,
        jobSelectorSearch,
        setJobSelectorSearch,
        activeJob,
        selectedLineageGroupKey,
        groupedJobSelectorOptions,
        handleSelectJob,
        jobsError,
        jobsQueryError,
        refetchJobs,
        predictionDataTable,
        activeBadgeLabel,
    } = useResultsView();

    const readback = extractExecutionReadback(activeJob);
    const readbackBadge = readback ? evidenceKindPresentation(readback.evidence_kind) : null;
    const statusDotColor =
        activeJob?.status === 'completed' ? 'var(--success)' :
        activeJob?.status === 'running' ? 'var(--accent-primary)' :
        activeJob?.status === 'failed' ? 'var(--error)' : 'var(--text-muted)';

    return (
        <div className={`flex flex-col md:flex-row justify-between items-start md:items-center gap-4 ${predictionDataTable ? 'mb-2' : 'mb-6'}`}>
            <div className="min-w-0 max-w-full">
                <h1 className={`${predictionDataTable ? 'text-xl' : 'text-3xl'} font-bold text-[var(--text-primary)]`}>Results Viewer</h1>
                {safeReturnTo && (
                    <Link className="text-sm text-[var(--link)] hover:underline" to={safeReturnTo}>
                        ← {returnParams.get('return_label')?.slice(0, 100) || 'Source candidate'}
                    </Link>
                )}
                <p className={`text-[var(--text-secondary)] text-sm mt-1 [overflow-wrap:anywhere] ${predictionDataTable ? 'hidden' : ''}`}>
                    {activeJob ? <span title={activeJob.name}>{predictionDataTable ? predictionJobLabel(activeJob) : activeJob.name} • {activeJob.model_id}</span> : 'Import a dataset or open an existing workflow'}
                </p>
                <div className="mt-3">{resultModelSelector}</div>
                {activeJob && (
                    <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-[var(--text-secondary)]">
                        {mdHandoffAvailable && !(predictionDataTable && activeTab === 'overview') && mdHandoffButton()}
                        {formatLineagePathSummary(
                            activeJob.stage_family,
                            activeJob.stage_mode,
                            activeJob.source_stage_family,
                            activeJob.source_stage_mode,
                        ) && (
                            <span className="rounded-lg border px-2 py-1" style={themedInsetStyle}>
                                Path {formatLineagePathSummary(
                                    activeJob.stage_family,
                                    activeJob.stage_mode,
                                    activeJob.source_stage_family,
                                    activeJob.source_stage_mode,
                                )}
                            </span>
                        )}
                        {formatSourceSummary(activeJob) && (
                            <span className="rounded-lg border px-2 py-1" style={themedInsetStyle}>
                                Source {formatSourceSummary(activeJob)}
                            </span>
                        )}
                    </div>
                )}
                {activeJob && readback && readbackBadge && (
                    <section
                        aria-label="Execution runtime readback"
                        data-testid="execution-readback-summary"
                        data-evidence-kind={readback.evidence_kind}
                        className="mt-2 flex flex-col gap-1.5 text-[11px]"
                    >
                        <div className="flex flex-wrap items-center gap-1.5">
                            <span
                                className="rounded-full border px-2 py-0.5 font-semibold"
                                style={{
                                    borderColor: `color-mix(in srgb, ${readbackBadge.accent} 48%, var(--border-primary))`,
                                    backgroundColor: `color-mix(in srgb, ${readbackBadge.accent} 14%, transparent)`,
                                    color: readbackBadge.accent,
                                }}
                            >
                                {readbackBadge.label}
                            </span>
                            <span className="rounded-lg border px-2 py-0.5" style={themedInsetStyle}>
                                Backend: <strong>
                                    {readback.has_mixed_backends
                                        ? `Mixed (${readback.backends.map(formatBackendLabel).join(' + ')})`
                                        : readback.backends.map(formatBackendLabel).join(', ')}
                                </strong>
                            </span>
                            {readback.effective_variants.length > 0 && (
                                <span className="rounded-lg border px-2 py-0.5" style={themedInsetStyle}>
                                    Variant: <strong>{readback.effective_variants.join(', ')}</strong>
                                </span>
                            )}
                            {readback.model_version && (
                                <span className="rounded-lg border px-2 py-0.5" style={themedInsetStyle}>
                                    Model version: <strong>{readback.model_version}</strong>
                                </span>
                            )}
                            <span
                                className="rounded-lg border px-2 py-0.5"
                                style={themedInsetStyle}
                                title={readback.build_receipt.sha256 ? `Immutable build receipt SHA256: ${readback.build_receipt.sha256}` : 'Derived strictly from persisted execution receipt'}
                            >
                                Impl revision: <strong className="font-mono">
                                    {readback.is_preview ? 'Pending execution' : readback.build_receipt.label}
                                </strong>
                            </span>
                            {readback.deviations.length > 0 && (
                                <span
                                    className="rounded-full border px-2 py-0.5 font-semibold"
                                    style={{
                                        borderColor: 'color-mix(in srgb, var(--warning) 50%, var(--border-primary))',
                                        backgroundColor: 'color-mix(in srgb, var(--warning) 14%, transparent)',
                                        color: 'var(--warning)',
                                    }}
                                >
                                    {readback.deviations.length} runtime {readback.deviations.length === 1 ? 'deviation' : 'deviations'}
                                </span>
                            )}
                        </div>
                        <details
                            aria-label="Stage backend and build receipt details"
                            className="rounded-lg border px-2.5 py-1.5 text-[11px]"
                            style={themedMutedInsetStyle}
                        >
                            <summary className="cursor-pointer font-medium text-[var(--text-primary)]">
                                Execution evidence by stage ({readback.stages.length})
                            </summary>
                            <div className="mt-2 space-y-2">
                                <div className="overflow-x-auto">
                                    <table className="w-full border-collapse text-left text-[11px]">
                                        <thead>
                                            <tr className="border-b border-[var(--border-primary)] text-[var(--text-secondary)]">
                                                <th className="py-1 pr-3 font-semibold">Stage</th>
                                                <th className="py-1 pr-3 font-semibold">Basis</th>
                                                <th className="py-1 pr-3 font-semibold">State</th>
                                                <th className="py-1 pr-3 font-semibold">Backend</th>
                                                <th className="py-1 pr-3 font-semibold">Variant</th>
                                                <th className="py-1 pr-3 font-semibold">Model version</th>
                                                <th className="py-1 pr-3 font-semibold">Impl revision</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            {readback.stages.map((stage) => (
                                                <tr key={stage.stage_id} className="border-b border-[var(--border-primary)]/50 text-[var(--text-primary)]">
                                                    <td className="py-1 pr-3 font-medium">{stage.label}</td>
                                                    <td className="py-1 pr-3 text-[var(--text-secondary)]">
                                                        {stage.observation_kind === 'preview_intent'
                                                            ? 'Preview intent'
                                                            : stage.observation_kind === 'observed'
                                                                ? 'Observed'
                                                                : stage.observation_kind === 'partial'
                                                                    ? 'Partial'
                                                                    : 'Unknown'}
                                                    </td>
                                                    <td className="py-1 pr-3">{stage.state}</td>
                                                    <td className="py-1 pr-3 font-mono">{formatBackendLabel(stage.backend)}</td>
                                                    <td className="py-1 pr-3">{stage.effective_variant ?? '—'}</td>
                                                    <td className="py-1 pr-3">{stage.model_version ?? '—'}</td>
                                                    <td className="py-1 pr-3 font-mono">
                                                        {stage.observation_kind === 'preview_intent'
                                                            ? 'Pending execution'
                                                            : (stage.implementation_revision ?? 'unknown')}
                                                    </td>
                                                </tr>
                                            ))}
                                        </tbody>
                                    </table>
                                </div>
                                {readback.deviations.length > 0 && (
                                    <div aria-label="Runtime deviations" className="space-y-1">
                                        <div className="font-semibold text-[var(--text-primary)]">Runtime deviations</div>
                                        <ul className="list-disc pl-4 space-y-0.5 text-[var(--text-secondary)]">
                                            {readback.deviations.map((dev, idx) => (
                                                <li key={`${dev.stage_id}:${dev.code}:${idx}`}>
                                                    <span
                                                        style={{
                                                            color: dev.severity === 'error'
                                                                ? 'var(--error)'
                                                                : dev.severity === 'warning'
                                                                    ? 'var(--warning)'
                                                                    : 'var(--text-secondary)',
                                                        }}
                                                    >
                                                        {dev.message}
                                                    </span>
                                                </li>
                                            ))}
                                        </ul>
                                    </div>
                                )}
                                {readback.available_evidence.sample_accounting_summary && (
                                    <div className="text-[var(--text-secondary)]">
                                        Sample accounting: observed {readback.available_evidence.sample_accounting_summary.observed_sample_count ?? 'unknown'}
                                        {readback.available_evidence.sample_accounting_summary.expected_sample_count !== null
                                            ? ` of ${readback.available_evidence.sample_accounting_summary.expected_sample_count} expected`
                                            : ' (expected count unknown)'}
                                        {readback.available_evidence.sample_accounting_summary.missing_count > 0
                                            ? ` · ${readback.available_evidence.sample_accounting_summary.missing_count} missing`
                                            : ''}
                                        {readback.available_evidence.sample_accounting_summary.duplicate_count > 0
                                            ? ` · ${readback.available_evidence.sample_accounting_summary.duplicate_count} duplicate`
                                            : ''}
                                    </div>
                                )}
                                {readback.available_evidence.links.length > 0 && (
                                    <div className="flex flex-wrap items-center gap-2 text-[var(--text-secondary)]">
                                        <span>Evidence links:</span>
                                        {readback.available_evidence.links.map((link) => (
                                            <a
                                                key={link.rel}
                                                href={resolveApiResourceUrl(link.href)}
                                                target="_blank"
                                                rel="noreferrer"
                                                className="underline text-[var(--link)]"
                                            >
                                                {link.label}
                                            </a>
                                        ))}
                                    </div>
                                )}
                            </div>
                        </details>
                    </section>
                )}
            </div>

            {/* Smart Job Selector */}
            <div className="flex w-full flex-wrap items-center gap-3 md:w-auto md:flex-nowrap">
                <div className="relative min-w-0 w-full md:w-auto" ref={jobSelectorRef}>
                    <button
                        type="button"
                        onClick={() => setShowJobSelectorMenu((current) => !current)}
                        className={`flex w-full items-center justify-between gap-3 rounded-2xl border px-4 py-3 text-left transition-all hover:border-[var(--accent-primary)] md:w-[420px] md:min-w-[420px] ${BMS_PANEL_SURFACE}`}
                    >
                        <div className="min-w-0">
                            <div className="truncate text-sm font-medium text-[var(--text-primary)]">
                                {activeJob ? <span title={activeJob.name}>{predictionDataTable ? predictionJobLabel(activeJob) : activeJob.name}</span> : 'Select a job...'}
                            </div>
                            <div className="truncate text-[11px] text-[var(--text-secondary)]">
                                {activeJob
                                    ? `${activeJob.model_id || activeJob.mode} • ${activeBadgeLabel}`
                                    : 'Search workflows or downstream stage groups'}
                            </div>
                        </div>
                        <svg
                            className={`h-5 w-5 shrink-0 text-[var(--text-secondary)] transition-transform ${showJobSelectorMenu ? 'rotate-180' : ''}`}
                            fill="none"
                            stroke="currentColor"
                            viewBox="0 0 24 24"
                        >
                            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
                        </svg>
                    </button>

                    {showJobSelectorMenu && (
                        <div
                            className={`absolute right-0 z-50 mt-2 w-[min(520px,calc(100vw-2rem))] overflow-hidden rounded-2xl border shadow-2xl backdrop-blur ${BMS_PANEL_SURFACE}`}
                            style={{ backgroundColor: 'var(--bg-secondary)', borderColor: 'var(--border-primary)' }}
                        >
                            <div className="border-b border-[var(--border-primary)] p-3">
                                <JobCategoryFilter value={categoryVisibility} onChange={setCategoryVisibility} />
                                <input
                                    autoFocus
                                    type="text"
                                    value={jobSelectorSearch}
                                    onChange={(event) => setJobSelectorSearch(event.target.value)}
                                    placeholder="Search jobs, lineages, or stage families..."
                                    className="w-full rounded-lg border px-3 py-2 text-sm outline-none placeholder:text-[var(--text-muted)] focus:border-[var(--accent-primary)]"
                                    style={themedInputStyle}
                                />
                            </div>
                            <div className="max-h-[70vh] overflow-y-auto p-2">
                                {jobsError ? (
                                    <DataViewerQueryError
                                        title="Job search failed"
                                        error={jobsQueryError}
                                        onRetry={() => { void refetchJobs(); }}
                                    />
                                ) : groupedJobSelectorOptions.length === 0 ? (
                                    <div
                                        className="rounded-xl border px-3 py-6 text-center text-sm text-[var(--text-secondary)]"
                                        style={themedMutedInsetStyle}
                                    >
                                        No jobs match this search.
                                    </div>
                                ) : (
                                    <div className="space-y-3">
                                        {groupedJobSelectorOptions.map((group) => (
                                            <div key={group.key}>
                                                <div className="px-2 pb-1 text-[10px] font-semibold uppercase tracking-[0.18em] text-[var(--text-muted)]">
                                                    {group.label}
                                                </div>
                                                <div className="space-y-1">
                                                    {group.options.map((option) => {
                                                        const isSelected = option.value === selectedJobId || option.groupKey === selectedLineageGroupKey;
                                                        return (
                                                            <button
                                                                key={option.key}
                                                                type="button"
                                                                onClick={() => handleSelectJob(option.value)}
                                                                className="w-full rounded-xl border px-3 py-2 text-left transition-colors"
                                                                style={isSelected ? themedSelectedStyle('var(--accent-primary)') : themedInsetStyle}
                                                            >
                                                                <div className="truncate text-sm font-medium text-[var(--text-primary)]">
                                                                    {option.title}
                                                                </div>
                                                                <div className="truncate text-[11px] text-[var(--text-secondary)]">
                                                                    {option.detail}
                                                                </div>
                                                            </button>
                                                        );
                                                    })}
                                                </div>
                                            </div>
                                        ))}
                                    </div>
                                )}
                            </div>
                        </div>
                    )}
                </div>

                <button
                    type="button"
                    data-testid="results-populations-toggle"
                    aria-pressed={isPopulationsView}
                    onClick={() => (isPopulationsView ? closePopulationsView() : openPopulationsView(populationRunId || undefined))}
                    className="rounded-lg border px-3 py-2 text-xs font-semibold transition-colors"
                    style={isPopulationsView ? themedSelectedStyle('var(--accent-primary)') : themedInsetStyle}
                >
                    Populations
                </button>

                {/* Quick job info badge */}
                {activeJob && (
                    <div className={`flex items-center gap-2 px-3 py-2 text-xs ${BMS_CONTROL}`}>
                        <span
                            className={`w-2 h-2 rounded-full ${activeJob.status === 'running' ? 'animate-pulse' : ''}`}
                            style={{ backgroundColor: statusDotColor }}
                        />
                        <span className="text-[var(--text-primary)] font-medium">{activeBadgeLabel}</span>
                    </div>
                )}
            </div>
        </div>
    );
}
