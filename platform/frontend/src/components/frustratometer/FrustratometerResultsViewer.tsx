import { lazy, Suspense, useEffect, useMemo, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { Job } from '../../lib/api';
import {
    cloneDefaultFrustratometerSettings,
    fetchFrustratometerCandidates,
    fetchFrustratometerContactMutations,
    fetchFrustratometerMutations,
    fetchFrustratometerResidues,
    fetchFrustratometerSummary,
    formatFrustrationStateLabel,
    formatResidueIdentityLabel,
    formatThresholdNote,
    frustratometerArtifactDownloadUrl,
    frustratometerStructureUrl,
    hydrateFrustratometerSettings,
    inferStructureFormat,
    reanalyzeFrustratometerJob,
    recomputeFrustratometerSummary,
    type FrustratometerContactMode,
    type FrustratometerContactMutationCell,
    type FrustratometerContactRow,
    type FrustratometerResidueRow,
    type FrustratometerSettings,
} from '../../lib/frustratometerApi';
import { StructureWorkbench } from '../../structureViewer/StructureWorkbench';
import { ExecutionTargetPicker } from '../ExecutionTargetPicker';
import { StatsPanelControls, type SummaryRecomputeOptions } from '../StatsPanelControls';
import FrustratometerSettingsPanel from './FrustratometerSettingsPanel';
import {
    FrustratometerContactHeatmap,
    FrustratometerLandscapeOverview,
} from './FrustratometerLandscapeOverview';
import FrustratometerContactTable from './FrustratometerContactTable';
import FrustratometerCandidateHandoffPanel from './FrustratometerCandidateHandoffPanel';
import {
    FRUSTRATOMETER_HEX,
    FRUSTRATOMETER_METRIC_ID,
    buildContactDistanceMeasurement,
    buildContactEndpointSelections,
    buildFrustratometerResidueMetricLayer,
    matchResidueFromViewerClick,
    residueRefForRepairedStructure,
    type ContactMeasurementAtomMode,
} from './frustratometerViewerModel';

const FrustratometerPlotlyAnalytics = lazy(() => import('./FrustratometerPlotlyAnalytics'));

export interface FrustratometerResultsViewerProps {
    job: Job;
    onBack?: () => void;
    backLabel?: string;
    onOpenJob?: (jobId: string) => void;
}

function formatBytes(bytes: number): string {
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KiB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MiB`;
}

function statePillClass(state: string | null | undefined): string {
    switch (state) {
        case 'highly': return 'border-rose-500/40 bg-rose-500/15 text-rose-200';
        case 'minimally': return 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200';
        case 'neutral': return 'border-amber-500/40 bg-amber-500/15 text-amber-200';
        default: return 'border-slate-700 bg-slate-800/80 text-slate-400';
    }
}

function PublicationViewer({
    candidateId,
    job,
    onBack,
    backLabel = 'Jobs',
    onOpenJob,
}: FrustratometerResultsViewerProps & { candidateId?: string }) {
    const address = candidateId ? { jobId: job.id, candidateId } : job.id;
    const [activeTab, setActiveTab] = useState<'residues' | 'contacts' | 'charts'>('residues');
    const tabsSectionRef = useRef<HTMLDivElement>(null);
    const handleOpenCharts = () => {
        setActiveTab('charts');
        tabsSectionRef.current?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
    };
    const [chainFilter, setChainFilter] = useState('');
    const [stateFilter, setStateFilter] = useState('');
    const [includeRebuilt, setIncludeRebuilt] = useState(true);
    const [selectedResidueKey, setSelectedResidueKey] = useState<string | null>(null);
    const [selectedMutantAa, setSelectedMutantAa] = useState<string | null>(null);
    const [selectedContact, setSelectedContact] = useState<FrustratometerContactRow | null>(null);
    const [selectedContactPair, setSelectedContactPair] = useState<{ aa1: string; aa2: string } | null>(null);
    const [contactAtomMode, setContactAtomMode] = useState<ContactMeasurementAtomMode>('cb_or_ca');
    const [reanalyzeSettings, setReanalyzeSettings] = useState<FrustratometerSettings>(() =>
        hydrateFrustratometerSettings(job.params ?? cloneDefaultFrustratometerSettings()),
    );
    const [reanalyzeName, setReanalyzeName] = useState('');
    const [reanalyzeOpen, setReanalyzeOpen] = useState(false);
    const [reanalyzeTarget, setReanalyzeTarget] = useState<string | null>(null);
    const queryClient = useQueryClient();
    const [summaryFilterOpts, setSummaryFilterOpts] = useState<SummaryRecomputeOptions | undefined>(undefined);
    useEffect(() => { setSummaryFilterOpts(undefined); }, [job.id, candidateId]);
    const isCompleted = Boolean(candidateId) || job.status === 'completed';
    const summaryQuery = useQuery({
        queryKey: summaryFilterOpts ? ['frustratometer-summary', address, summaryFilterOpts] : ['frustratometer-summary', address],
        queryFn: ({ signal }) => fetchFrustratometerSummary(address, 20, signal, summaryFilterOpts),
        enabled: isCompleted,
        refetchInterval: (query) => {
            const st = query.state.data?.stats_status;
            return st === 'queued' || st === 'running' ? 1500 : false;
        },
    });
    const recomputeSummaryMutation = useMutation({
        mutationFn: (opts: SummaryRecomputeOptions) => recomputeFrustratometerSummary(address, opts),
        onSuccess: (_d, opts) => {
            setSummaryFilterOpts(opts);
            void queryClient.invalidateQueries({ queryKey: ['frustratometer-summary', address] });
        },
    });

    const residuesQuery = useQuery({
        queryKey: ['frustratometer-residues', address],
        queryFn: ({ signal }) => fetchFrustratometerResidues(address, { include_rebuilt: true }, signal),
        enabled: isCompleted,
    });

    const summary = summaryQuery.data;
    const allResidues = residuesQuery.data?.residues ?? [];

    useEffect(() => {
        if (summary?.settings) {
            setReanalyzeSettings(hydrateFrustratometerSettings(summary.settings));
        }
    }, [summary?.settings]);

    const mutationsQuery = useQuery({
        queryKey: ['frustratometer-mutations', address],
        queryFn: ({ signal }) => fetchFrustratometerMutations(address, {}, signal),
        enabled: isCompleted && Boolean(summary?.available_scans?.singleresidue_mutations),
    });

    const contactMutationsQuery = useQuery({
        queryKey: [
            'frustratometer-contact-mutations',
            address,
            selectedContact?.chain1 ?? '',
            selectedContact?.res1 ?? 0,
            selectedContact?.chain2 ?? '',
            selectedContact?.res2 ?? 0,
        ],
        queryFn: ({ signal }) => fetchFrustratometerContactMutations(
            address,
            {
                chain1: selectedContact!.chain1,
                res1: selectedContact!.res1,
                chain2: selectedContact!.chain2,
                res2: selectedContact!.res2,
            },
            signal,
        ),
        enabled: Boolean(
            isCompleted
            && selectedContact
            && selectedContact.mode === 'mutational'
            && summary?.available_scans?.mutational_contact_mutations,
        ),
    });

    const reanalyzeMutation = useMutation({
        mutationFn: () => reanalyzeFrustratometerJob(address, {
            settings: reanalyzeSettings,
            job_name: reanalyzeName.trim() || null,
            execution_target_id: reanalyzeTarget,
        }),
    });

    const availableContactModes = useMemo<FrustratometerContactMode[]>(() => (
        (summary?.available_modes ?? []).filter((m): m is FrustratometerContactMode =>
            m === 'mutational' || m === 'configurational' || m === 'smooth',
        )
    ), [summary?.available_modes]);

    const filteredResidues = useMemo(() => {
        return allResidues.filter((row) => {
            if (!includeRebuilt && !row.is_observed) return false;
            if (chainFilter && row.auth_chain !== chainFilter && row.chain !== chainFilter) return false;
            if (stateFilter && row.frst_state !== stateFilter) return false;
            return true;
        });
    }, [allResidues, chainFilter, includeRebuilt, stateFilter]);

    const selectedResidue: FrustratometerResidueRow | null = useMemo(() => {
        if (!selectedResidueKey) return allResidues[0] ?? null;
        return allResidues.find((r) => `${r.chain}:${r.res_idx}` === selectedResidueKey) ?? allResidues[0] ?? null;
    }, [allResidues, selectedResidueKey]);

    const effectiveResidueKey = selectedResidue ? `${selectedResidue.chain}:${selectedResidue.res_idx}` : null;

    const residueMetricLayer = useMemo(() => (
        buildFrustratometerResidueMetricLayer(allResidues, {
            jobId: job.id,
            packageVersion: summary?.package_version,
        })
    ), [allResidues, job.id, summary?.package_version]);

    const residueSelections = useMemo(() => {
        if (selectedContact) {
            return buildContactEndpointSelections(selectedContact);
        }
        if (selectedResidue) {
            return [residueRefForRepairedStructure(selectedResidue)];
        }
        return [];
    }, [selectedContact, selectedResidue]);

    const measurements = useMemo(() => {
        const m = buildContactDistanceMeasurement(selectedContact, {
            atomMode: contactAtomMode,
            jobId: job.id,
        });
        return m ? [m] : [];
    }, [contactAtomMode, job.id, selectedContact]);

    const selectedSubstitution = useMemo(() => {
        if (!effectiveResidueKey || !selectedMutantAa || !mutationsQuery.data) return null;
        return mutationsQuery.data.mutations.find(
            (m) => `${m.chain}:${m.res_idx}` === effectiveResidueKey && m.aa_mutant === selectedMutantAa,
        ) ?? null;
    }, [effectiveResidueKey, mutationsQuery.data, selectedMutantAa]);

    const handleSelectResidue = (row: FrustratometerResidueRow) => {
        const key = `${row.chain}:${row.res_idx}`;
        setSelectedResidueKey(key);
        setSelectedContact(null);
        setSelectedContactPair(null);
    };

    const handleSelectContact = (contact: FrustratometerContactRow) => {
        setSelectedContact(contact);
        setSelectedContactPair(null);
    };

    const structureFormat = inferStructureFormat(summary?.prefix);

    if (!isCompleted) {
        return (
            <div className="mx-auto max-w-5xl p-6 space-y-4" data-frustratometer-results-viewer>
                <div className="flex items-center justify-between">
                    <div>
                        <h1 className="text-lg font-semibold text-slate-100">{job.name}</h1>
                        <p className="text-xs text-slate-400">PyTorch Frustratometer · Status: {job.status}</p>
                    </div>
                    {onBack && (
                        <button
                            type="button"
                            onClick={onBack}
                            className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:border-cyan-500/60"
                        >
                            ← {backLabel}
                        </button>
                    )}
                </div>
                <div role="status" className="rounded-xl border border-slate-800 bg-slate-900/60 p-6 text-sm text-slate-300">
                    {job.status === 'failed'
                        ? `Frustration analysis failed${job.error_message ? `: ${job.error_message}` : '.'}`
                        : job.status === 'cancelled'
                            ? 'Frustration analysis was cancelled.'
                            : 'Frustration analysis is still running. Results will appear once native outputs are published.'}
                </div>
            </div>
        );
    }

    if (summaryQuery.isLoading || residuesQuery.isLoading) {
        return (
            <div className="mx-auto max-w-7xl p-6 text-sm text-slate-400" data-frustratometer-results-viewer>
                Loading PyTorch Frustratometer outputs…
            </div>
        );
    }

    if (summaryQuery.isError || !summary) {
        return (
            <div className="mx-auto max-w-5xl p-6 space-y-4" data-frustratometer-results-viewer>
                <div role="alert" className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-4 text-sm text-rose-200">
                    Unable to load PyTorch Frustratometer summary: {summaryQuery.error instanceof Error ? summaryQuery.error.message : 'Outputs unavailable.'}
                </div>
            </div>
        );
    }

    const srSummary = summary.mode_summaries.singleresidue;
    const repairGapCount = (summary.repair?.gap_inserted ?? 0) + (summary.repair?.excluded ?? 0);

    return (
        <div className="mx-auto max-w-[1800px] px-6 py-4 space-y-4 text-slate-200" data-frustratometer-results-viewer>
            {/* Compact header */}
            <header className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-800 bg-slate-900/70 px-4 py-3">
                <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-2">
                        {onBack && (
                            <button
                                type="button"
                                onClick={onBack}
                                className="rounded-md border border-slate-700 px-2.5 py-1 text-xs text-slate-300 hover:border-cyan-500/60 hover:text-cyan-200"
                            >
                                ← {backLabel}
                            </button>
                        )}
                        <h1 className="truncate text-base font-semibold text-slate-100">{summary.job_name || job.name}</h1>
                        <span className="rounded-full border border-cyan-500/40 bg-cyan-500/10 px-2 py-0.5 text-[11px] font-medium text-cyan-200">
                            PyTorch Frustratometer {summary.package_version ?? '0.1.0'}
                        </span>
                    </div>
                    <p className="mt-1 text-xs text-slate-400">
                        Modes: {summary.available_modes.join(', ')} · Chains: {summary.chains.join(', ') || 'All'}
                        {summary.settings?.electrostatics === false
                            ? ' · Electrostatics: off'
                            : ` · Electrostatics k=${Array.isArray(summary.settings?.electrostatics) ? summary.settings?.electrostatics.join(',') : (summary.settings?.electrostatics ?? 4.15)}`}
                        {` · min_seq_sep=${summary.settings?.min_seq_sep ?? 3} · cutoff=${summary.settings?.cutoff ?? 9.5}Å`}
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-xs">
                    <button
                        type="button"
                        data-frustratometer-open-charts="true"
                        onClick={handleOpenCharts}
                        className="rounded-lg border border-cyan-500/50 bg-cyan-500/15 px-3 py-1.5 font-semibold text-cyan-100 hover:bg-cyan-500/25"
                    >
                        Open charts
                    </button>
                    {srSummary && (
                        <div className="flex items-center gap-3 rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-1.5 font-mono">
                            <span className="text-rose-300">H: {srSummary.highly_count}</span>
                            <span className="text-amber-300">N: {srSummary.neutral_count}</span>
                            <span className="text-cyan-300">M: {srSummary.minimally_count}</span>
                            {srSummary.unavailable > 0 && (
                                <span className="text-slate-400">Unavail: {srSummary.unavailable}</span>
                            )}
                        </div>
                    )}
                </div>
            </header>

            {repairGapCount > 0 && (
                <div role="status" className="rounded-lg border border-amber-500/35 bg-amber-950/25 px-3 py-2 text-xs text-amber-200">
                    Structure repair notice: {summary.repair.gap_inserted ?? 0} gap-inserted and {summary.repair.excluded ?? 0} excluded residues are marked rebuilt/unavailable and never coerced to 0.
                </div>
            )}

            {/* Above-the-fold 3D workbench + live synced inspector */}
            <section className="grid grid-cols-1 gap-4 lg:grid-cols-12" aria-label="3D frustration structure workbench">
                <div className="lg:col-span-8 overflow-hidden rounded-xl border border-slate-800 bg-slate-900/60">
                    <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 px-3 py-2 text-xs">
                        <div className="space-y-1">
                            <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5">
                                <span className="font-semibold text-slate-100">3D Frustration Map</span>
                                <span className="rounded border border-slate-700 bg-slate-950/70 px-1.5 py-0.5 text-[11px] text-slate-200">
                                    Single-residue frustration index
                                </span>
                                <span className="text-slate-400">{formatThresholdNote('singleresidue')}</span>
                            </div>
                            <div
                                className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-slate-300"
                                data-frustratometer-3d-legend="true"
                                aria-label="3D frustration color legend"
                            >
                                <span className="inline-flex items-center gap-1.5">
                                    <span
                                        className="inline-block h-2.5 w-2.5 rounded-sm"
                                        style={{ backgroundColor: FRUSTRATOMETER_HEX.highly }}
                                        aria-hidden="true"
                                    />
                                    Highly frustrated (&lt;= -1.0)
                                </span>
                                <span className="inline-flex items-center gap-1.5">
                                    <span
                                        className="inline-block h-2.5 w-2.5 rounded-sm"
                                        style={{ backgroundColor: FRUSTRATOMETER_HEX.neutral }}
                                        aria-hidden="true"
                                    />
                                    Neutral (-1.0 to 0.55)
                                </span>
                                <span className="inline-flex items-center gap-1.5">
                                    <span
                                        className="inline-block h-2.5 w-2.5 rounded-sm"
                                        style={{ backgroundColor: FRUSTRATOMETER_HEX.minimally }}
                                        aria-hidden="true"
                                    />
                                    Minimally frustrated (&gt; 0.55)
                                </span>
                                <span className="inline-flex items-center gap-1.5">
                                    <span
                                        className="inline-block h-2.5 w-2.5 rounded-sm"
                                        style={{ backgroundColor: FRUSTRATOMETER_HEX.unavailable }}
                                        aria-hidden="true"
                                    />
                                    Unavailable / rebuilt
                                </span>
                            </div>
                        </div>
                        {selectedContact && (
                            <div className="flex items-center gap-1.5">
                                <span className="text-slate-400">Contact distance atoms:</span>
                                {(['cb_or_ca', 'ca'] as const).map((atomMode) => (
                                    <button
                                        key={atomMode}
                                        type="button"
                                        aria-pressed={contactAtomMode === atomMode}
                                        onClick={() => setContactAtomMode(atomMode)}
                                        className={`rounded border px-2 py-0.5 text-[11px] ${
                                            contactAtomMode === atomMode
                                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                                : 'border-slate-700 text-slate-400 hover:text-slate-200'
                                        }`}
                                    >
                                        {atomMode === 'cb_or_ca' ? 'CB (CA for GLY)' : 'CA–CA'}
                                    </button>
                                ))}
                            </div>
                        )}
                    </div>
                    <StructureWorkbench
                        structureUrl={frustratometerStructureUrl(address)}
                        format={structureFormat}
                        height={440}
                        label={summary.prefix}
                        jobId={job.id}
                        metricLayers={[residueMetricLayer]}
                        activeMetricId={FRUSTRATOMETER_METRIC_ID}
                        showMetricWorkbench={false}
                        showSequenceTrack={false}
                        showComplexWorkbench={false}
                        showM6Workbench={false}
                        showMeasurements={Boolean(selectedContact)}
                        measurements={measurements}
                        residueSelections={residueSelections}
                        onResidueClick={(click) => {
                            const matched = matchResidueFromViewerClick(allResidues, click);
                            if (matched) handleSelectResidue(matched);
                        }}
                    />
                </div>

                {/* Synced selection inspector + compact mode summary */}
                <aside className="lg:col-span-4 space-y-3">
                    <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-4 space-y-3" data-frustratometer-inspector>
                        <div className="flex items-center justify-between">
                            <h2 className="text-sm font-semibold text-slate-100">
                                {selectedContact ? 'Selected contact' : 'Selected residue'}
                            </h2>
                            {selectedContact && (
                                <button
                                    type="button"
                                    onClick={() => {
                                        setSelectedContact(null);
                                        setSelectedContactPair(null);
                                    }}
                                    className="text-xs text-cyan-300 hover:text-cyan-200"
                                >
                                    Clear contact
                                </button>
                            )}
                        </div>

                        {selectedContact ? (
                            <div className="space-y-2 text-xs">
                                <div className="font-mono text-sm font-semibold text-cyan-200">
                                    {formatResidueIdentityLabel(selectedContact.residue1)} {selectedContact.aa1} ↔ {formatResidueIdentityLabel(selectedContact.residue2)} {selectedContact.aa2}
                                </div>
                                <div className="flex flex-wrap items-center gap-2">
                                    <span className={`rounded border px-2 py-0.5 ${statePillClass(selectedContact.frst_state)}`}>
                                        {formatFrustrationStateLabel(selectedContact.frst_state)}
                                    </span>
                                    <span className="rounded border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-slate-300">
                                        {selectedContact.mode} · {selectedContact.welltype}
                                    </span>
                                </div>
                                <dl className="grid grid-cols-2 gap-2 rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                                    <div>
                                        <dt className="text-[11px] text-slate-400">Contact frustration index</dt>
                                        <dd className="font-mono text-sm font-semibold text-white">
                                            {selectedContact.frst_index != null ? selectedContact.frst_index.toFixed(3) : 'Unavailable'}
                                        </dd>
                                    </div>
                                    <div>
                                        <dt className="text-[11px] text-slate-400">Native energy</dt>
                                        <dd className="font-mono text-slate-200">
                                            {selectedContact.native_energy != null ? selectedContact.native_energy.toFixed(3) : '—'}
                                        </dd>
                                    </div>
                                    <div>
                                        <dt className="text-[11px] text-slate-400">Decoy energy</dt>
                                        <dd className="font-mono text-slate-200">
                                            {selectedContact.decoy_energy != null ? selectedContact.decoy_energy.toFixed(3) : '—'}
                                        </dd>
                                    </div>
                                    <div>
                                        <dt className="text-[11px] text-slate-400">SD energy</dt>
                                        <dd className="font-mono text-slate-200">
                                            {selectedContact.sd_energy != null ? selectedContact.sd_energy.toFixed(3) : '—'}
                                        </dd>
                                    </div>
                                </dl>
                                {measurements[0] && (
                                    <p className="text-[11px] text-slate-400">
                                        3D distance measurement active: <span className="font-mono text-slate-200">{measurements[0].label}</span>
                                    </p>
                                )}
                            </div>
                        ) : selectedResidue ? (
                            <div className="space-y-2 text-xs">
                                <div className="flex items-center justify-between">
                                    <span className="font-mono text-sm font-semibold text-cyan-200">
                                        {formatResidueIdentityLabel(selectedResidue)} {selectedResidue.aa ?? ''}
                                    </span>
                                    <span className={`rounded border px-2 py-0.5 ${statePillClass(selectedResidue.frst_state)}`}>
                                        {formatFrustrationStateLabel(selectedResidue.frst_state)}
                                    </span>
                                </div>
                                {!selectedResidue.is_observed && (
                                    <div className="rounded border border-amber-500/40 bg-amber-950/30 px-2 py-1 text-amber-200">
                                        Status: {selectedResidue.status} (rebuilt / unavailable)
                                    </div>
                                )}
                                <dl className="grid grid-cols-2 gap-2 rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                                    <div>
                                        <dt className="text-[11px] text-slate-400">Single-residue frustration index</dt>
                                        <dd className="font-mono text-sm font-semibold text-white">
                                            {selectedResidue.frst_index != null ? selectedResidue.frst_index.toFixed(3) : 'Unavailable'}
                                        </dd>
                                    </div>
                                    <div>
                                        <dt className="text-[11px] text-slate-400">Native energy</dt>
                                        <dd className="font-mono text-slate-200">
                                            {selectedResidue.native_energy != null ? selectedResidue.native_energy.toFixed(3) : '—'}
                                        </dd>
                                    </div>
                                    <div>
                                        <dt className="text-[11px] text-slate-400">Decoy energy</dt>
                                        <dd className="font-mono text-slate-200">
                                            {selectedResidue.decoy_energy != null ? selectedResidue.decoy_energy.toFixed(3) : '—'}
                                        </dd>
                                    </div>
                                    <div>
                                        <dt className="text-[11px] text-slate-400">SD energy</dt>
                                        <dd className="font-mono text-slate-200">
                                            {selectedResidue.sd_energy != null ? selectedResidue.sd_energy.toFixed(3) : '—'}
                                        </dd>
                                    </div>
                                </dl>
                                {selectedResidue.mutational_5adens && (
                                    <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2">
                                        <div className="text-[11px] text-slate-400">Mutational 5Å contact density</div>
                                        <div className="mt-1 flex gap-3 font-mono">
                                            <span className="text-rose-300">H: {selectedResidue.mutational_5adens.n_highly}</span>
                                            <span className="text-amber-300">N: {selectedResidue.mutational_5adens.n_neutral}</span>
                                            <span className="text-cyan-300">M: {selectedResidue.mutational_5adens.n_minimally}</span>
                                            <span className="text-slate-400">Total: {selectedResidue.mutational_5adens.total}</span>
                                        </div>
                                    </div>
                                )}
                                {selectedResidue.configurational_5adens && (
                                    <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2">
                                        <div className="text-[11px] text-slate-400">Configurational 5Å contact density</div>
                                        <div className="mt-1 flex gap-3 font-mono">
                                            <span className="text-rose-300">H: {selectedResidue.configurational_5adens.n_highly}</span>
                                            <span className="text-amber-300">N: {selectedResidue.configurational_5adens.n_neutral}</span>
                                            <span className="text-cyan-300">M: {selectedResidue.configurational_5adens.n_minimally}</span>
                                            <span className="text-slate-400">Total: {selectedResidue.configurational_5adens.total}</span>
                                        </div>
                                    </div>
                                )}
                                {selectedSubstitution && (
                                    <div className="rounded-lg border border-cyan-500/40 bg-cyan-950/30 p-2">
                                        <div className="font-mono font-semibold text-cyan-200">
                                            Selected substitution: {selectedSubstitution.aa_native}→{selectedSubstitution.aa_mutant}
                                        </div>
                                        <div className="mt-1 font-mono text-slate-200">
                                            Single-residue frustration index: {selectedSubstitution.frst_index != null ? selectedSubstitution.frst_index.toFixed(3) : 'Unavailable'} ({formatFrustrationStateLabel(selectedSubstitution.frst_state)})
                                        </div>
                                        <div className="font-mono text-[11px] text-slate-400">
                                            Native energy: {selectedSubstitution.native_energy != null ? selectedSubstitution.native_energy.toFixed(3) : '—'} · Mutant energy: {selectedSubstitution.mutant_energy != null ? selectedSubstitution.mutant_energy.toFixed(3) : '—'}
                                        </div>
                                    </div>
                                )}
                            </div>
                        ) : (
                            <p className="text-xs text-slate-400">Select a residue or contact to inspect.</p>
                        )}
                    </div>

                    {/* Mode summary cards (Stats Toolkit descriptive.summary) */}
                    <div className="rounded-xl border border-slate-800 bg-slate-900/70 p-3 space-y-2">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                                <h3 className="text-xs font-semibold uppercase tracking-wide text-slate-400">Mode summaries</h3>
                                <button
                                    type="button"
                                    onClick={handleOpenCharts}
                                    className="rounded border border-cyan-500/40 bg-cyan-500/10 px-2 py-0.5 text-[11px] font-medium text-cyan-200 hover:bg-cyan-500/20"
                                >
                                    View charts
                                </button>
                            </div>
                            <StatsPanelControls
                                kind="summary"
                                statsRunId={summary.stats_run?.run_id}
                                stale={summary.stale}
                                status={summary.stats_status}
                                reason={summary.stats_unavailable_reason}
                                histogramBins={summary.histogram_bins}
                                sharedBins={summary.shared_bins}
                                isRecomputing={recomputeSummaryMutation.isPending || summary.stats_status === 'queued' || summary.stats_status === 'running'}
                                onRecompute={(opts) => recomputeSummaryMutation.mutate(opts)}
                            />
                        </div>
                        <div className="space-y-1.5 text-xs">
                            {summary.available_modes.map((mode) => {
                                const ms = summary.mode_summaries[mode];
                                if (!ms) return null;
                                return (
                                    <div key={mode} className="rounded-lg border border-slate-800 bg-slate-950/50 px-2.5 py-2">
                                        <div className="flex items-center justify-between">
                                            <span className="font-semibold capitalize text-slate-200">{mode}</span>
                                            <span className="font-mono text-[11px] text-slate-400">
                                                median {ms.median_frst_index != null ? ms.median_frst_index.toFixed(3) : '—'}
                                            </span>
                                        </div>
                                        <div className="mt-1 flex flex-wrap gap-2 font-mono text-[11px]">
                                            <span className="text-rose-300">H:{ms.highly_count}</span>
                                            <span className="text-amber-300">N:{ms.neutral_count}</span>
                                            <span className="text-cyan-300">M:{ms.minimally_count}</span>
                                            <span className="text-slate-400">({ms.scored}/{ms.total})</span>
                                        </div>
                                    </div>
                                );
                            })}
                        </div>
                    </div>
                </aside>
            </section>

            {/* Navigation tabs for detailed exploration */}
            <div ref={tabsSectionRef} className="flex flex-wrap items-center gap-2 border-b border-slate-800 pb-2" role="tablist">
                <button
                    type="button"
                    role="tab"
                    aria-selected={activeTab === 'residues'}
                    onClick={() => setActiveTab('residues')}
                    className={`rounded-lg border px-3 py-1.5 text-xs font-semibold ${
                        activeTab === 'residues'
                            ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                            : 'border-slate-800 bg-slate-900/60 text-slate-400 hover:text-slate-200'
                    }`}
                >
                    Residues & 20-AA Scan ({allResidues.length})
                </button>
                {availableContactModes.length > 0 && (
                    <button
                        type="button"
                        role="tab"
                        aria-selected={activeTab === 'contacts'}
                        onClick={() => setActiveTab('contacts')}
                        className={`rounded-lg border px-3 py-1.5 text-xs font-semibold ${
                            activeTab === 'contacts'
                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                : 'border-slate-800 bg-slate-900/60 text-slate-400 hover:text-slate-200'
                        }`}
                    >
                        Contacts ({availableContactModes.join(', ')})
                    </button>
                )}
                <button
                    type="button"
                    role="tab"
                    aria-selected={activeTab === 'charts'}
                    onClick={() => setActiveTab('charts')}
                    className={`rounded-lg border px-3 py-1.5 text-xs font-semibold ${
                        activeTab === 'charts'
                            ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                            : 'border-slate-800 bg-slate-900/60 text-slate-400 hover:text-slate-200'
                    }`}
                >
                    Charts
                </button>
            </div>

            {activeTab === 'residues' && (
                <div className="space-y-4">
                    <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-3" data-frustratometer-residue-table>
                        <div className="flex flex-wrap items-end justify-between gap-2 text-xs">
                            <div>
                                <h2 className="text-sm font-semibold text-slate-100">Residue explorer</h2>
                                <p className="text-slate-400">
                                    Click any residue row to synchronize the 3D map, substitution landscape, and charts.
                                </p>
                            </div>
                            <div className="flex flex-wrap items-end gap-2">
                                {summary.chains.length > 1 && (
                                    <label className="text-slate-400">
                                        Chain
                                        <select
                                            aria-label="Filter residues by chain"
                                            value={chainFilter}
                                            onChange={(e) => setChainFilter(e.target.value)}
                                            className="mt-1 block rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200"
                                        >
                                            <option value="">All chains</option>
                                            {summary.chains.map((ch) => (
                                                <option key={ch} value={ch}>Chain {ch}</option>
                                            ))}
                                        </select>
                                    </label>
                                )}
                                <label className="text-slate-400">
                                    Class
                                    <select
                                        aria-label="Filter residues by class"
                                        value={stateFilter}
                                        onChange={(e) => setStateFilter(e.target.value)}
                                        className="mt-1 block rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200"
                                    >
                                        <option value="">All classes</option>
                                        <option value="highly">Highly frustrated</option>
                                        <option value="neutral">Neutral</option>
                                        <option value="minimally">Minimally frustrated</option>
                                        <option value="unavailable">Unavailable / rebuilt</option>
                                    </select>
                                </label>
                                <label className="flex items-center gap-1.5 rounded border border-slate-700 bg-slate-950/60 px-2 py-1.5 text-slate-300">
                                    <input
                                        type="checkbox"
                                        checked={includeRebuilt}
                                        onChange={(e) => setIncludeRebuilt(e.target.checked)}
                                        className="accent-cyan-400"
                                    />
                                    Include rebuilt/excluded
                                </label>
                            </div>
                        </div>

                        <div className="max-h-80 overflow-auto">
                            <table className="w-full border-collapse text-left text-xs" aria-label="Residue frustration table">
                                <thead className="sticky top-0 bg-slate-950">
                                    <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                                        <th className="px-2 py-1.5">Residue</th>
                                        <th className="px-2 py-1.5">AA</th>
                                        <th className="px-2 py-1.5 text-right">Single-residue frustration index</th>
                                        <th className="px-2 py-1.5">Class</th>
                                        <th className="px-2 py-1.5 text-right">Native energy</th>
                                        <th className="px-2 py-1.5 text-right">Decoy energy</th>
                                        <th className="px-2 py-1.5">5Å Mut (H/N/M)</th>
                                        <th className="px-2 py-1.5">Status</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {filteredResidues.map((row) => {
                                        const key = `${row.chain}:${row.res_idx}`;
                                        const isSelected = key === effectiveResidueKey && !selectedContact;
                                        return (
                                            <tr
                                                key={key}
                                                onClick={() => handleSelectResidue(row)}
                                                className={`cursor-pointer border-b border-slate-800/70 ${
                                                    isSelected
                                                        ? 'bg-cyan-950/50 text-cyan-100'
                                                        : 'hover:bg-slate-800/40 text-slate-200'
                                                }`}
                                            >
                                                <td className="px-2 py-1.5 font-mono">{formatResidueIdentityLabel(row)}</td>
                                                <td className="px-2 py-1.5 font-mono">{row.aa ?? '—'}</td>
                                                <td className="px-2 py-1.5 text-right font-mono font-semibold">
                                                    {row.frst_index != null ? row.frst_index.toFixed(3) : 'Unavailable'}
                                                </td>
                                                <td className="px-2 py-1.5">
                                                    <span className={`inline-block rounded border px-1.5 py-0.5 text-[11px] ${statePillClass(row.frst_state)}`}>
                                                        {formatFrustrationStateLabel(row.frst_state)}
                                                    </span>
                                                </td>
                                                <td className="px-2 py-1.5 text-right font-mono text-slate-400">
                                                    {row.native_energy != null ? row.native_energy.toFixed(3) : '—'}
                                                </td>
                                                <td className="px-2 py-1.5 text-right font-mono text-slate-400">
                                                    {row.decoy_energy != null ? row.decoy_energy.toFixed(3) : '—'}
                                                </td>
                                                <td className="px-2 py-1.5 font-mono text-slate-300">
                                                    {row.mutational_5adens
                                                        ? `${row.mutational_5adens.n_highly}/${row.mutational_5adens.n_neutral}/${row.mutational_5adens.n_minimally}`
                                                        : '—'}
                                                </td>
                                                <td className="px-2 py-1.5 font-mono text-[11px] text-slate-400">
                                                    {row.is_observed ? 'observed' : `${row.status} (unavailable)`}
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    </section>

                    {summary.available_scans.singleresidue_mutations && mutationsQuery.data && (
                        <FrustratometerLandscapeOverview
                            residues={filteredResidues}
                            mutations={mutationsQuery.data.mutations}
                            aminoAcids={mutationsQuery.data.amino_acids}
                            selectedResidueKey={effectiveResidueKey}
                            selectedMutantAa={selectedMutantAa}
                            onSelectCell={(rKey, aa) => {
                                setSelectedResidueKey(rKey);
                                setSelectedMutantAa(aa);
                                setSelectedContact(null);
                            }}
                        />
                    )}
                </div>
            )}

            {activeTab === 'contacts' && (
                <div className="space-y-4">
                    <FrustratometerContactTable
                        jobId={address}
                        availableContactModes={availableContactModes}
                        chains={summary.chains}
                        activeResidue={selectedResidue}
                        selectedContact={selectedContact}
                        onSelectContact={handleSelectContact}
                    />

                    {selectedContact && selectedContact.mode === 'mutational' && summary.available_scans.mutational_contact_mutations && (
                        <div>
                            {contactMutationsQuery.isLoading && (
                                <div className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 text-xs text-slate-400">
                                    Loading 20x20 per-contact mutational matrix…
                                </div>
                            )}
                            {contactMutationsQuery.isError && (
                                <div role="alert" className="rounded-xl border border-rose-500/40 bg-rose-950/30 p-4 text-xs text-rose-200">
                                    Failed to load contact mutations: {contactMutationsQuery.error instanceof Error ? contactMutationsQuery.error.message : 'Unknown error'}
                                </div>
                            )}
                            {contactMutationsQuery.data && (
                                <FrustratometerContactHeatmap
                                    data={contactMutationsQuery.data}
                                    selectedPair={selectedContactPair}
                                    onSelectPair={(cell: FrustratometerContactMutationCell) =>
                                        setSelectedContactPair({ aa1: cell.aa1_mutant, aa2: cell.aa2_mutant })
                                    }
                                />
                            )}
                        </div>
                    )}
                </div>
            )}

            {activeTab === 'charts' && (
                <Suspense fallback={<div className="p-6 text-xs text-slate-400">Loading charts…</div>}>
                    <FrustratometerPlotlyAnalytics
                        summary={summary}
                        residues={filteredResidues}
                        mutations={mutationsQuery.data?.mutations}
                        isLoadingMutations={mutationsQuery.isLoading}
                        selectedResidueKey={effectiveResidueKey}
                        isRecomputingSummary={recomputeSummaryMutation.isPending || summary.stats_status === 'queued' || summary.stats_status === 'running'}
                        onRecomputeSummary={(opts) => recomputeSummaryMutation.mutate(opts)}
                        onSelectResidue={(rKey) => {
                            setSelectedResidueKey(rKey);
                            setSelectedContact(null);
                        }}
                        onSelectMutation={(rKey, aa) => {
                            setSelectedResidueKey(rKey);
                            setSelectedMutantAa(aa);
                            setSelectedContact(null);
                        }}
                    />
                </Suspense>
            )}

            {/* Collapsed secondary panels (downloads, provenance, reanalysis, candidate handoff) */}
            <div className="space-y-2">
                <details className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-xs">
                    <summary className="cursor-pointer font-semibold text-slate-200">
                        Native file downloads ({summary.artifacts.length} files — streaming)
                    </summary>
                    <div className="mt-3 grid grid-cols-1 gap-1.5 sm:grid-cols-2 lg:grid-cols-3">
                        {summary.artifacts.map((art) => (
                            <a
                                key={art.relative_path}
                                href={frustratometerArtifactDownloadUrl(address, art.relative_path)}
                                download={art.name}
                                className="flex items-center justify-between rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 font-mono text-[11px] text-cyan-200 hover:border-cyan-500/50"
                            >
                                <span className="truncate" title={art.relative_path}>{art.relative_path}</span>
                                <span className="ml-2 shrink-0 text-slate-400">{formatBytes(art.size_bytes)}</span>
                            </a>
                        ))}
                    </div>
                </details>

                <details open={reanalyzeOpen} onToggle={(e) => setReanalyzeOpen(e.currentTarget.open)} className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-xs">
                    <summary className="cursor-pointer font-semibold text-slate-200">
                        Reanalyze this structure with updated settings
                    </summary>
                    <div className="mt-3 space-y-3">
                        <label className="block max-w-md text-xs text-slate-300">
                            New job name (optional)
                            <input
                                type="text"
                                value={reanalyzeName}
                                onChange={(e) => setReanalyzeName(e.target.value)}
                                placeholder={candidateId ? `${summary.job_name || candidateId} (reanalysis)` : `${job.name} (reanalysis)`}
                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100"
                            />
                        </label>
                        <FrustratometerSettingsPanel
                            value={reanalyzeSettings}
                            onChange={setReanalyzeSettings}
                            availableChains={summary.chains}
                            title="Reanalysis settings"
                        />
                        {reanalyzeOpen && <ExecutionTargetPicker value={reanalyzeTarget} onChange={setReanalyzeTarget} />}
                        <div className="flex flex-wrap items-center gap-3">
                            <button
                                type="button"
                                disabled={reanalyzeMutation.isPending}
                                onClick={() => reanalyzeMutation.mutate()}
                                className="rounded-lg border border-cyan-500/60 bg-cyan-500/15 px-4 py-2 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/25 disabled:opacity-40"
                            >
                                {reanalyzeMutation.isPending ? 'Queueing reanalysis…' : 'Queue reanalysis'}
                            </button>
                            {reanalyzeMutation.isError && (
                                <span role="alert" className="text-rose-300">
                                    {reanalyzeMutation.error instanceof Error ? reanalyzeMutation.error.message : 'Reanalysis failed.'}
                                </span>
                            )}
                            {reanalyzeMutation.data && (
                                <span role="status" className="text-emerald-300">
                                    Queued job <span className="font-mono">{reanalyzeMutation.data.id}</span>
                                    {onOpenJob && (
                                        <button
                                            type="button"
                                            onClick={() => onOpenJob(reanalyzeMutation.data!.id)}
                                            className="ml-2 underline"
                                        >
                                            Open job
                                        </button>
                                    )}
                                </span>
                            )}
                        </div>
                    </div>
                </details>

                {!candidateId && <details className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-xs">
                    <summary className="cursor-pointer font-semibold text-slate-200">
                        Analyze an updated structure (candidate handoff)
                    </summary>
                    <div className="mt-3">
                        <FrustratometerCandidateHandoffPanel
                            sourceJobId={job.id}
                            initialSettings={reanalyzeSettings}
                            onOpenJob={onOpenJob}
                        />
                    </div>
                </details>}

                <details className="rounded-xl border border-slate-800 bg-slate-900/60 p-3 text-xs">
                    <summary className="cursor-pointer font-semibold text-slate-200">
                        Run provenance & native CLI commands ({summary.passes.length} pass{summary.passes.length === 1 ? '' : 'es'})
                    </summary>
                    <div className="mt-3 space-y-2">
                        {summary.image_digest && (
                            <div className="font-mono text-[11px] text-slate-400">
                                Image digest: {summary.image_digest}
                            </div>
                        )}
                        {summary.passes.map((pass, idx) => {
                            const cmd = pass.argv ?? pass.command ?? [];
                            return (
                                <div key={idx} className="rounded-lg border border-slate-800 bg-slate-950/70 p-2">
                                    <div className="text-[11px] font-semibold text-slate-300">
                                        Pass {pass.pass_index ?? idx + 1} · modes: {(pass.modes ?? []).join(', ')}
                                        {pass.dmfs ? ' · --DMFS' : ''}
                                    </div>
                                    <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-all font-mono text-[11px] text-cyan-200">
                                        {cmd.join(' ')}
                                    </pre>
                                </div>
                            );
                        })}
                    </div>
                </details>
            </div>
        </div>
    );
}

function ParentPublications(props: FrustratometerResultsViewerProps) {
    const { job } = props;
    const [search, setSearch] = useSearchParams();
    const query = useQuery({
        queryKey: ['frustratometer-candidates', job.id],
        queryFn: ({ signal }) => fetchFrustratometerCandidates(job.id, signal),
    });
    if (query.isPending) return <p>Loading published candidates…</p>;
    if (query.isError) return <p role="alert">No readable frustration results for this workflow.</p>;
    const rows = query.data.filter(row => row.status === 'completed');
    if (!rows.length) return <p>No completed frustration results.</p>;
    const selected = search.get('frustratometer_candidate') ?? rows[0].candidate_id;
    const available = rows.some(row => row.candidate_id === selected);
    return <>
        <label>Published candidate <select value={available ? selected : ''} onChange={e => {
            const next = new URLSearchParams(search);
            next.set('frustratometer_candidate', e.target.value);
            setSearch(next);
        }}>
            {!available && <option value="" disabled>Selected candidate is unavailable</option>}
            {rows.map(row => <option key={row.candidate_id} value={row.candidate_id}>
                {row.source_filename ? `${row.source_filename} · ` : ''}{row.candidate_id}
            </option>)}
        </select></label>
        {available && <PublicationViewer key={selected} {...props} candidateId={selected} />}
    </>;
}

export function FrustratometerResultsViewer(props: FrustratometerResultsViewerProps) {
    return props.job.model_id === 'pytorch_frustratometer'
        ? <PublicationViewer {...props} />
        : <ParentPublications {...props} />;
}

export default FrustratometerResultsViewer;
