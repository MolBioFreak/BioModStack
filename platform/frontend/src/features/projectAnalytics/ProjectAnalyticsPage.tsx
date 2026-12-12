import { useMemo, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, BookmarkCheck, ExternalLink, SlidersHorizontal, Sparkles } from 'lucide-react';
import { getProjectHub, projectManagerErrorMessage } from '../../lib/projectManager';
import { Button } from '../../components/ui/Button';
import { buildStatsToolkitRunUrl } from '../analytics/proteinAdvancedStatsApi';
import {
    PROJECT_ANALYTICS_CONFIG_SCHEMA,
    fetchProjectJobsByIds,
    getProjectAnalyticsConfig,
    registerProjectStatsHandoff,
    saveProjectAnalyticsConfig,
    suggestFactorTable,
    type MsaConservationProjection,
    type ProjectAnalyticsConfig,
    type SuggestFactorTableResponse,
} from './projectAnalyticsApi';
import { ProjectConfigDrawer } from './ProjectConfigDrawer';
import { FactorialMatrixPcaTab } from './FactorialMatrixPcaTab';
import { CalibrationPairedTab } from './CalibrationPairedTab';
import { StructuralSurfaceTab, type MolColorMode } from './StructuralSurfaceTab';
import { PoseContactsMsaTab } from './PoseContactsMsaTab';

type AnalyticsTabId = 'factorial' | 'calibration' | 'structural' | 'contacts';

export interface CalibratedThresholdSelection {
    metric: string;
    threshold: number;
    youdenJ: number | null;
}

const EMPTY_CONFIG: ProjectAnalyticsConfig = {
    schema: PROJECT_ANALYTICS_CONFIG_SCHEMA,
    title: 'Project Analytics Configuration',
    reference_label: null,
    reference_offset: 1,
    rigid_core_plddt_cutoff: 80,
    exclude_ranges: [],
    factor_rows: [],
    subdomains: [],
    pocket_pairs: [],
    residue_crosswalk: {},
    linked_msa_receipt_id: null,
};

export default function ProjectAnalyticsPage() {
    const { projectId = '' } = useParams<{ projectId: string }>();
    const [searchParams, setSearchParams] = useSearchParams();
    const queryClient = useQueryClient();

    const initialTab = (searchParams.get('tab') as AnalyticsTabId | null) ?? 'factorial';
    const [activeTab, setActiveTab] = useState<AnalyticsTabId>(
        ['factorial', 'calibration', 'structural', 'contacts'].includes(initialTab) ? initialTab : 'factorial',
    );
    const [configOpen, setConfigOpen] = useState(false);
    const [cohortRunId, setCohortRunId] = useState<string | null>(searchParams.get('analysis_run_id'));
    const [msaProjection, setMsaProjection] = useState<MsaConservationProjection | null>(null);
    const [focusedResidueRange, setFocusedResidueRange] = useState<[number, number] | null>(null);
    const [requestedMolColorMode, setRequestedMolColorMode] = useState<MolColorMode | null>(null);
    const [suggestedFactors, setSuggestedFactors] = useState<SuggestFactorTableResponse | null>(null);
    const [calibratedThreshold, setCalibratedThreshold] = useState<CalibratedThresholdSelection | null>(null);
    const [activeRunRef, setActiveRunRef] = useState<{
        runId: string;
        toolId: string;
        title: string;
        entityKind: 'stats_toolkit_run' | 'analysis_run';
    } | null>(null);
    const [handoffNotice, setHandoffNotice] = useState<string | null>(null);

    const hubQuery = useQuery({
        queryKey: ['project-hub-analytics-scope', projectId],
        enabled: Boolean(projectId),
        queryFn: ({ signal }) => getProjectHub(projectId, { limit: 500, signal }),
    });

    const selectedJobIds = useMemo(() => {
        const raw = searchParams.get('jobs');
        if (raw && raw.trim()) {
            return [...new Set(raw.split(',').map((s) => s.trim()).filter(Boolean))];
        }
        return (hubQuery.data?.sections.in_silico ?? []).map((item) => item.id);
    }, [hubQuery.data?.sections.in_silico, searchParams]);

    const jobsQuery = useQuery({
        queryKey: ['project-analytics-jobs', projectId, selectedJobIds],
        enabled: selectedJobIds.length > 0,
        queryFn: ({ signal }) => fetchProjectJobsByIds(selectedJobIds, signal),
    });

    const configQuery = useQuery({
        queryKey: ['project-analytics-config', projectId],
        enabled: Boolean(projectId),
        queryFn: ({ signal }) => getProjectAnalyticsConfig(projectId, signal),
    });

    const saveConfigMutation = useMutation({
        mutationFn: (next: ProjectAnalyticsConfig) => saveProjectAnalyticsConfig(projectId, next),
        onSuccess: async () => {
            await queryClient.invalidateQueries({ queryKey: ['project-analytics-config', projectId] });
            await queryClient.invalidateQueries({ queryKey: ['project-records', projectId] });
        },
    });

    const suggestFactorsMutation = useMutation({
        mutationFn: () => suggestFactorTable({
            project_id: projectId,
            job_ids: selectedJobIds.length > 0 ? selectedJobIds : undefined,
            include_completed_only: true,
        }),
        onSuccess: (data) => {
            setSuggestedFactors(data);
        },
    });

    const saveHandoffMutation = useMutation({
        mutationFn: async () => {
            if (!activeRunRef) throw new Error('Run an analysis first before saving a verified receipt.');
            return registerProjectStatsHandoff(projectId, {
                stats_run_id: activeRunRef.runId,
                entity_kind: activeRunRef.entityKind,
                tool_id: activeRunRef.toolId,
                title: activeRunRef.title,
                source_job_ids: selectedJobIds,
            });
        },
        onSuccess: async (receipt) => {
            setHandoffNotice(`Saved verified receipt (${receipt.receipt_id.slice(0, 12)}) to Project Hub.`);
            await queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] });
        },
    });

    const projectName = hubQuery.data?.project.name ?? projectId;
    const jobs = jobsQuery.data ?? [];
    const effectiveConfig = configQuery.data?.config ?? EMPTY_CONFIG;

    const handleTabSwitch = (nextTab: AnalyticsTabId) => {
        setActiveTab(nextTab);
        const nextParams = new URLSearchParams(searchParams);
        nextParams.set('tab', nextTab);
        setSearchParams(nextParams, { replace: true });
    };

    const handleApplySuggestedFactors = async () => {
        if (!suggestedFactors || suggestedFactors.suggested_rows.length === 0) return;
        const nextRows = suggestedFactors.suggested_rows.map((r) => ({
            job_id: r.job_id,
            row_factor: r.row_factor,
            col_factor: r.col_factor,
            label: r.label ?? null,
            expected_positive: r.expected_positive ?? null,
            subgroup: null,
        }));
        await saveConfigMutation.mutateAsync({
            ...effectiveConfig,
            factor_rows: nextRows,
        });
        setSuggestedFactors(null);
        setHandoffNotice(`Applied ${nextRows.length} suggested factor rows to Project Analytics Config.`);
    };

    if (hubQuery.isError) {
        return (
            <main className="mx-auto w-full max-w-6xl px-4 py-8">
                <div role="alert" className="rounded-xl border border-error/50 bg-error/10 p-4 text-sm text-error">
                    {projectManagerErrorMessage(hubQuery.error)}
                </div>
            </main>
        );
    }

    return (
        <main className="mx-auto w-full max-w-7xl space-y-4 px-4 py-5 sm:px-6">
            {/* Project Return Banner & Header */}
            <header className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border-primary bg-surface-secondary p-4">
                <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                        <Link
                            to={`/projects/${encodeURIComponent(projectId)}`}
                            className="inline-flex items-center gap-1 rounded-lg border border-border-primary bg-surface px-2.5 py-1 text-xs font-semibold text-accent hover:bg-surface-tertiary"
                        >
                            <ArrowLeft className="h-3.5 w-3.5" /> Return to Project
                        </Link>
                        <h1 className="truncate text-base font-bold text-content-primary">
                            {projectName} — Project Analytics
                        </h1>
                        <span className="rounded-full border border-accent/40 bg-accent/10 px-2.5 py-0.5 text-xs font-semibold text-accent">
                            {selectedJobIds.length} project runs scoped
                        </span>
                    </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <Button
                        variant="secondary"
                        size="sm"
                        disabled={suggestFactorsMutation.isPending || !projectId}
                        onClick={() => suggestFactorsMutation.mutate()}
                    >
                        <Sparkles className="h-3.5 w-3.5" />
                        {suggestFactorsMutation.isPending ? 'Suggesting…' : 'Auto-Suggest Factor Table'}
                    </Button>
                    <Button variant="secondary" size="sm" onClick={() => setConfigOpen(true)}>
                        <SlidersHorizontal className="h-3.5 w-3.5" /> Configure Factors &amp; Subdomains
                    </Button>
                    <a
                        href={(activeRunRef?.entityKind === 'stats_toolkit_run'
                            ? buildStatsToolkitRunUrl(activeRunRef.runId)
                            : null) ?? '/stats'}
                        className="inline-flex items-center gap-1 rounded-lg border border-border-primary bg-surface px-3 py-1.5 text-xs font-semibold text-content-primary hover:bg-surface-tertiary"
                    >
                        Open in Stats Toolkit <ExternalLink className="h-3.5 w-3.5" />
                    </a>
                    <Button
                        size="sm"
                        disabled={!activeRunRef || saveHandoffMutation.isPending}
                        onClick={() => saveHandoffMutation.mutate()}
                    >
                        <BookmarkCheck className="h-3.5 w-3.5" />
                        {saveHandoffMutation.isPending ? 'Verifying…' : 'Save Verified Receipt'}
                    </Button>
                </div>
            </header>

            {suggestedFactors && (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent/40 bg-accent/10 px-4 py-3 text-xs">
                    <div className="min-w-0 space-y-0.5">
                        <div className="font-bold text-content-primary">
                            Factor Table Preview: {suggestedFactors.suggested_rows.length} matched jobs
                            {' '}({suggestedFactors.row_factors.length} Row factor × {suggestedFactors.col_factors.length} Column factor)
                            {suggestedFactors.unmatched_job_ids.length > 0 && (
                                <span className="ml-1.5 font-normal text-content-muted">
                                    · {suggestedFactors.unmatched_job_ids.length} unmatched
                                </span>
                            )}
                        </div>
                        <p className="text-content-muted">
                            Strategy: <code className="font-mono">{suggestedFactors.strategy}</code> — {suggestedFactors.confidence_note}
                        </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                        <Button
                            size="sm"
                            disabled={saveConfigMutation.isPending || suggestedFactors.suggested_rows.length === 0}
                            onClick={() => void handleApplySuggestedFactors()}
                        >
                            {saveConfigMutation.isPending ? 'Applying…' : 'Apply Suggested Factor Table'}
                        </Button>
                        <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => setSuggestedFactors(null)}
                        >
                            Dismiss
                        </Button>
                    </div>
                </div>
            )}

            {suggestFactorsMutation.isError && (
                <div role="alert" className="rounded-lg border border-error/50 bg-error/10 px-4 py-2 text-xs text-error">
                    {suggestFactorsMutation.error instanceof Error ? suggestFactorsMutation.error.message : 'Unable to suggest factor table.'}
                </div>
            )}

            {handoffNotice && (
                <div className="rounded-lg border border-success/40 bg-success/10 px-4 py-2 text-xs font-medium text-success">
                    {handoffNotice}
                </div>
            )}
            {saveHandoffMutation.isError && (
                <div role="alert" className="rounded-lg border border-error/50 bg-error/10 px-4 py-2 text-xs text-error">
                    {saveHandoffMutation.error instanceof Error ? saveHandoffMutation.error.message : 'Unable to save verified receipt.'}
                </div>
            )}

            {/* Unified 4-Tab Bar */}
            <nav aria-label="Project analytics tabs" className="flex items-center gap-1.5 overflow-x-auto pb-1">
                {([
                    ['factorial', '1. Factorial Matrix & Clade PCA'],
                    ['calibration', '2. Calibration ROC & Paired Δ'],
                    ['structural', '3. 3D Cross-Analysis & Surface ESP'],
                    ['contacts', '4. Pose Geometry, Contacts & MSA'],
                ] as const).map(([tabId, label]) => (
                    <button
                        key={tabId}
                        type="button"
                        aria-selected={activeTab === tabId}
                        onClick={() => handleTabSwitch(tabId)}
                        className={`whitespace-nowrap rounded-lg border px-3.5 py-2 text-xs font-semibold transition ${
                            activeTab === tabId
                                ? 'border-accent bg-accent/15 text-accent'
                                : 'border-border-primary bg-surface-secondary text-content-muted hover:text-content-primary'
                        }`}
                    >
                        {label}
                    </button>
                ))}
            </nav>

            {activeTab === 'factorial' && (
                <FactorialMatrixPcaTab
                    projectId={projectId}
                    config={effectiveConfig}
                    calibratedThreshold={calibratedThreshold}
                    suggestingFactors={suggestFactorsMutation.isPending}
                    onSuggestFactors={() => suggestFactorsMutation.mutate()}
                    onOpenConfig={() => setConfigOpen(true)}
                    onActiveStatsRunChange={(ref) => setActiveRunRef(ref ? { ...ref, entityKind: 'stats_toolkit_run' } : null)}
                />
            )}

            {activeTab === 'calibration' && (
                <CalibrationPairedTab
                    config={effectiveConfig}
                    jobs={jobs}
                    onYoudenThresholdChange={setCalibratedThreshold}
                    onActiveStatsRunChange={(ref) => setActiveRunRef(ref ? { ...ref, entityKind: 'stats_toolkit_run' } : null)}
                />
            )}

            {activeTab === 'structural' && (
                <StructuralSurfaceTab
                    jobs={jobs}
                    config={effectiveConfig}
                    cohortRunId={cohortRunId}
                    msaProjection={msaProjection}
                    focusedResidueRange={focusedResidueRange}
                    onFocusResidueRange={setFocusedResidueRange}
                    requestedColorMode={requestedMolColorMode}
                    onRequestedColorModeApplied={() => setRequestedMolColorMode(null)}
                    onAnalysisRunReady={(ref) => setActiveRunRef({ ...ref, entityKind: 'analysis_run' })}
                />
            )}

            {activeTab === 'contacts' && (
                <PoseContactsMsaTab
                    projectId={projectId}
                    jobs={jobs}
                    config={effectiveConfig}
                    cohortRunId={cohortRunId}
                    onCohortRunIdChange={setCohortRunId}
                    msaProjection={msaProjection}
                    onMsaProjectionChange={setMsaProjection}
                    onFocusResidueInMolstar={(pos) => {
                        setFocusedResidueRange([pos, pos]);
                        handleTabSwitch('structural');
                    }}
                    onProjectJsdToMolstar={() => {
                        setRequestedMolColorMode('jsd');
                        handleTabSwitch('structural');
                    }}
                />
            )}

            <ProjectConfigDrawer
                open={configOpen}
                onClose={() => setConfigOpen(false)}
                config={effectiveConfig}
                recordId={configQuery.data?.record_id ?? null}
                jobs={jobs}
                saving={saveConfigMutation.isPending}
                suggestedFactors={suggestedFactors}
                suggestingFactors={suggestFactorsMutation.isPending}
                onSuggestFactors={() => suggestFactorsMutation.mutate()}
                onClearSuggestedFactors={() => setSuggestedFactors(null)}
                onSave={async (next) => {
                    await saveConfigMutation.mutateAsync(next);
                }}
            />
        </main>
    );
}
