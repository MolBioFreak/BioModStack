/**
 * TargetAntigenSelector - Select a target structure for design or prediction
 *
 * Tabs: Upload | Your Runs | Project resources | Presets | RCSB
 * Allows selecting structures from uploads, prior runs, projects, presets, or RCSB
 */

import React, { useState, useEffect, useMemo, useRef } from 'react';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import {
    fetchInputPresets,
    fetchJobStructureSources,
    fetchJobStructureSourceItems,
    listCachedRcsbPdbs,
    type CachedRcsbEntry,
    type JobStructureSourceItem,
    type JobStructureSourceJob,
    type ProjectStructureQuery,
    type StructureMaterialization,
} from '../lib/api';
import { createBC2SourceSession, preparePdbStructureSource } from '../lib/bindcraft2StructureInputs';
import { getModelDisplayName, getModeDisplayName } from '../constants/displayNames';
import { StructuralSourceFiles, ProjectStructureSources } from './StructuralSourceFiles';
import { fetchDiagnosticSelectionContext } from '../lib/binderDiagnosticSelection';

/** Producer-bound metadata travels with bytes; never infer identity by basename. */
export interface SelectedSourceDocument {
    artifact_id?: string;
    target_state?: string;
    logical_path?: string;
    download_url?: string;
    sha256?: string;
    primary?: boolean;
    format?: string;
}

export interface SelectedTarget {
    type: 'upload' | 'run' | 'preset' | 'rcsb' | 'project';
    file?: File;
    url?: string;
    path?: string;
    name: string;
    designId?: string;
    pdbId?: string;
    jobId?: string;
    document?: SelectedSourceDocument;
    projectSource?: ProjectStructureQuery;
    materialization?: StructureMaterialization;
    modelNumber?: number;
}

interface TargetAntigenSelectorProps {
    onSelect: (target: SelectedTarget | null) => void;
    selectedTarget?: SelectedTarget | null;
    initialTab?: 'upload' | 'runs' | 'presets' | 'rcsb' | 'project';
    label?: string;
    requiredFormat?: 'native' | 'pdb';
    onInspect?: (source: SelectedTarget) => void;
}

interface PdbPreset {
    id: string;
    name: string;
    path: string;
    description: string;
    category: string;
}

const formatBadgeClass = (format?: string | null) =>
    format === 'mmcif' || format === 'cif'
        ? 'bg-cyan-500/15 text-cyan-300 border border-cyan-500/30'
        : 'bg-indigo-500/15 text-indigo-300 border border-indigo-500/30';

const formatBadgeLabel = (format?: string | null) =>
    format === 'mmcif' || format === 'cif' ? 'mmCIF' : 'PDB';

export function TargetAntigenSelector({ onSelect, selectedTarget, initialTab, label = 'Target Antigen PDB', onInspect, requiredFormat = 'native' }: TargetAntigenSelectorProps) {
    const selectionEpoch = useRef(0);
    const alive = useRef(true);
    useEffect(() => { alive.current = true; return () => { alive.current = false; selectionEpoch.current++; }; }, []);
    useEffect(() => { selectionEpoch.current++; }, [selectedTarget]);
    const [sourceSession] = useState(createBC2SourceSession);
    const [preparationError, setPreparationError] = useState('');
    const [pendingConformation, setPendingConformation] = useState<{ source: SelectedTarget; models: number[] }>();
    const select = (source: SelectedTarget | null) => {
        const token = ++selectionEpoch.current; setPreparationError(''); setPendingConformation(undefined); setFetchError(null);
        if (!source || requiredFormat === 'native') { onSelect(source); return; }
        void (async () => {
            const native = await sourceSession.acquire(source);
            if (!alive.current || token !== selectionEpoch.current) return;
            if (native.document.format === 'cif' && native.document.models.length > 1 && source.modelNumber === undefined) {
                setPendingConformation({ source: { ...source, ...native.document.source, path: native.path }, models: native.document.models.map(model => model.number) });
                return;
            }
            const result = await preparePdbStructureSource(source, sourceSession);
            if (!alive.current || token !== selectionEpoch.current) return;
            onSelect({ ...source, ...result.document.source, path: result.path, file: undefined, url: `/api/files/download/${encodeURIComponent(result.path)}` });
        })().catch(error => {
            if (!alive.current || token !== selectionEpoch.current) return;
            setPreparationError(error instanceof Error ? error.message : String(error));
            onSelect(null); // Never retain an older source as an implicit fallback.
        });
    };
    const [documentDesign, setDocumentDesign] = useState<{ id: string; name: string; jobId: string } | null>(null);
    const documentsQuery = useQuery({
        queryKey: ['source-documents', documentDesign?.jobId],
        queryFn: () => fetchDiagnosticSelectionContext(documentDesign!.jobId),
        enabled: !!documentDesign,
    });
    const documents: SelectedSourceDocument[] = documentDesign ? documentsQuery.data?.candidate_documents[documentDesign.id] ?? [] : [];
    const [activeTab, setActiveTab] = useState<'upload' | 'runs' | 'presets' | 'rcsb' | 'project'>(initialTab ?? 'upload');
    const [pdbIdInput, setPdbIdInput] = useState('');
    const [fetchError, setFetchError] = useState<string | null>(null);
    const [selectedJob, setSelectedJob] = useState<JobStructureSourceJob | null>(null);
    const [runsSearch, setRunsSearch] = useState('');
    const [debouncedRunsSearch, setDebouncedRunsSearch] = useState('');
    const [runsModelFilter, setRunsModelFilter] = useState('');
    const [runsPage, setRunsPage] = useState(0);
    const [searchQuery, setSearchQuery] = useState('');
    const [debouncedSearch, setDebouncedSearch] = useState('');
    const [itemsPage, setItemsPage] = useState(0);
    const [sortBy, setSortBy] = useState<'plddt' | 'iptm' | 'ptm' | 'pae' | 'conf_score' | 'created_at'>('plddt');
    const [sortDesc, setSortDesc] = useState(true);
    const [cachedRcsbSortBy, setCachedRcsbSortBy] = useState<'last_used_at' | 'cached_at' | 'pdb_id'>('last_used_at');
    const RUNS_PER_PAGE = 20;
    const ITEMS_PER_PAGE = 50;
    const queryClient = useQueryClient();

    // Reset item page and alternate document panel when job changes
    useEffect(() => {
        setItemsPage(0);
        setDocumentDesign(null);
    }, [selectedJob]);

    useEffect(() => {
        if (initialTab) {
            setActiveTab(initialTab);
        }
    }, [initialTab]);

    // Debounce Your Runs search input
    useEffect(() => {
        const trimmed = runsSearch.trim();
        if (trimmed === debouncedRunsSearch) return;
        const timer = setTimeout(() => {
            setDebouncedRunsSearch(trimmed);
            setRunsPage(0);
        }, 250);
        return () => clearTimeout(timer);
    }, [runsSearch, debouncedRunsSearch]);

    // Debounce RCSB search input
    useEffect(() => {
        const timer = setTimeout(() => {
            if (searchQuery.length >= 3) {
                setDebouncedSearch(searchQuery);
            } else {
                setDebouncedSearch('');
            }
        }, 500);
        return () => clearTimeout(timer);
    }, [searchQuery]);

    // Search RCSB
    interface SearchResult {
        pdb_id: string;
        title: string;
        resolution?: number;
        organism?: string;
    }
    const { data: searchData, isLoading: searchLoading } = useQuery({
        queryKey: ['rcsb-search', debouncedSearch],
        queryFn: async () => {
            const res = await fetch(`/api/rcsb/search?q=${encodeURIComponent(debouncedSearch)}&max_results=10`);
            if (!res.ok) throw new Error('Search failed');
            return res.json();
        },
        enabled: debouncedSearch.length >= 3,
    });
    const searchResults: SearchResult[] = searchData?.results ?? [];

    const { data: cachedRcsbData, isLoading: cachedRcsbLoading } = useQuery({
        queryKey: ['rcsb-cached'],
        queryFn: listCachedRcsbPdbs,
        enabled: activeTab === 'rcsb',
    });
    const cachedRcsb: CachedRcsbEntry[] = useMemo(() => (cachedRcsbData as UntypedApiValue)?.data?.cached ?? [], [cachedRcsbData]);
    const sortedCachedRcsb = useMemo(() => {
        const entries = [...cachedRcsb];
        entries.sort((a, b) => {
            if (cachedRcsbSortBy === 'pdb_id') {
                const cmp = a.pdb_id.localeCompare(b.pdb_id);
                return cmp !== 0 ? cmp : (a.format || 'pdb').localeCompare(b.format || 'pdb');
            }

            const aTime = Date.parse(a[cachedRcsbSortBy] || '') || 0;
            const bTime = Date.parse(b[cachedRcsbSortBy] || '') || 0;
            if (bTime !== aTime) return bTime - aTime;

            const aCached = Date.parse(a.cached_at || '') || 0;
            const bCached = Date.parse(b.cached_at || '') || 0;
            if (bCached !== aCached) return bCached - aCached;

            const cmp = a.pdb_id.localeCompare(b.pdb_id);
            return cmp !== 0 ? cmp : (a.format || 'pdb').localeCompare(b.format || 'pdb');
        });
        return entries;
    }, [cachedRcsb, cachedRcsbSortBy]);

    // Fetch structure-bearing runs for Your Runs tab
    const { data: structureJobsData, isLoading: structureJobsLoading, isError: structureJobsError } = useQuery({
        queryKey: ['job-structure-sources', debouncedRunsSearch, runsModelFilter, runsPage],
        queryFn: () => fetchJobStructureSources({
            search: debouncedRunsSearch || undefined,
            model_id: runsModelFilter || undefined,
            limit: RUNS_PER_PAGE,
            offset: runsPage * RUNS_PER_PAGE,
        }),
        enabled: activeTab === 'runs' && !selectedJob,
    });
    const structureJobs = structureJobsData?.jobs ?? [];
    const totalStructureJobs = structureJobsData?.total ?? 0;
    const totalRunsPages = Math.ceil(totalStructureJobs / RUNS_PER_PAGE);
    const runModelFacets = structureJobsData?.models ?? [];
    const totalModelFacetCount = useMemo(
        () => runModelFacets.reduce((sum, facet) => sum + facet.count, 0),
        [runModelFacets],
    );

    // Fetch structure items for selected job
    const { data: structureItemsData, isLoading: structureItemsLoading, isError: structureItemsError } = useQuery({
        queryKey: ['job-structure-source-items', selectedJob?.id, itemsPage, sortBy, sortDesc],
        queryFn: () => fetchJobStructureSourceItems(selectedJob!.id, {
            limit: ITEMS_PER_PAGE,
            offset: itemsPage * ITEMS_PER_PAGE,
            sort_by: sortBy === 'created_at' ? undefined : sortBy,
            sort_desc: sortDesc,
        }),
        enabled: activeTab === 'runs' && !!selectedJob,
    });
    const structureItems = structureItemsData?.items ?? [];
    const totalStructureItems = structureItemsData?.total ?? 0;
    const totalItemsPages = Math.ceil(totalStructureItems / ITEMS_PER_PAGE);

    // Fetch preset PDBs
    const { data: presetsData } = useQuery({
        queryKey: ['presets', 'pdb'],
        queryFn: () => fetchInputPresets('pdb'),
    });
    const presets: PdbPreset[] = presetsData?.data ?? [];

    // Group presets by category
    const groupedPresets = presets.reduce((acc, p) => {
        const cat = p.category || 'Other';
        if (!acc[cat]) acc[cat] = [];
        acc[cat].push(p);
        return acc;
    }, {} as Record<string, PdbPreset[]>);

    // Mutation to fetch from RCSB
    const defaultRcsbFormat: 'cif' | 'pdb' = requiredFormat === 'pdb' ? 'pdb' : 'cif';
    const fetchRcsbMutation = useMutation({
        mutationFn: async ({ pdbId, epoch, preset, format }: { pdbId: string; epoch: number; preset?: PdbPreset; format?: 'cif' | 'pdb' }) => {
            const requestedFormat = requiredFormat === 'pdb' ? 'pdb' : (format ?? defaultRcsbFormat);
            const res = await fetch(`/api/rcsb/${pdbId.toUpperCase()}?format=${requestedFormat}`);
            if (!res.ok) {
                const err = await res.json();
                throw new Error(err.detail || 'Fetch failed');
            }
            return { data: await res.json(), epoch, preset };
        },
        onSuccess: ({ data, epoch, preset }) => {
            queryClient.invalidateQueries({ queryKey: ['rcsb-cached'] });
            if (!alive.current || epoch !== selectionEpoch.current) return;
            setFetchError(null);
            const target: SelectedTarget = {
                type: preset ? 'preset' : 'rcsb',
                url: data.url,
                path: data.path,
                name: preset?.name ?? `RCSB: ${data.pdb_id}`,
                pdbId: data.pdb_id,
            };
            if (data.format || data.filename) {
                target.document = {
                    format: data.format,
                    logical_path: data.filename || data.path,
                    download_url: data.url,
                };
            }
            select(target);
            setPdbIdInput('');
        },
        onError: (err: Error, variables) => {
            if (!alive.current || variables.epoch !== selectionEpoch.current) return;
            setFetchError(err.message);
        }
    });

    const handleFileUpload = (e: React.ChangeEvent<HTMLInputElement>) => {
        const file = e.target.files?.[0] || null;
        if (file) {
            select({
                type: 'upload',
                file,
                name: file.name
            });
        }
    };

    const handleStructureItemSelect = (item: JobStructureSourceItem) => {
        if (!selectedJob) return;
        select({
            type: 'run',
            url: item.download_url,
            name: item.name || item.filename,
            designId: item.design_id || undefined,
            jobId: selectedJob.id,
            document: {
                artifact_id: item.artifact_id || undefined,
                logical_path: item.filename,
                download_url: item.download_url,
                sha256: item.sha256 || undefined,
                format: item.format,
            },
        });
    };

    const isStructureItemSelected = (item: JobStructureSourceItem) =>
        selectedTarget?.type === 'run' && (
            selectedTarget.url === item.download_url ||
            (!!item.design_id && selectedTarget.designId === item.design_id && (!item.artifact_id || selectedTarget.document?.artifact_id === item.artifact_id))
        );

    const handlePresetSelect = (preset: PdbPreset) => {
        // The RCSB owner handles both cache hits and acquisition; preset paths
        // advertise an entry, not proof that its bytes already exist locally.
        const rcsb = /^rcsb\/([a-z0-9]{4})\.(?:pdb|cif|mmcif)$/i.exec(preset.path);
        if (rcsb) {
            setFetchError(null); setPreparationError(''); setPendingConformation(undefined);
            fetchRcsbMutation.mutate({ pdbId: rcsb[1], epoch: ++selectionEpoch.current, preset });
            return;
        }
        select({
            type: 'preset',
            path: preset.path,
            url: `/api/files/pdb/${preset.path}`,
            name: preset.name,
        });
    };

    const handleClearSelection = () => {
        select(null);
        setDocumentDesign(null);
    };

    const formatCacheTimestamp = (value?: string | null) => {
        if (!value) return 'unknown';
        const parsed = new Date(value);
        if (Number.isNaN(parsed.getTime())) return 'unknown';
        return parsed.toLocaleString([], {
            month: 'short',
            day: 'numeric',
            hour: 'numeric',
            minute: '2-digit'
        });
    };

    const tabs = [
        { id: 'upload', label: 'Upload' },
        { id: 'runs', label: 'Your Runs' },
        { id: 'project', label: 'Project resources' },
        { id: 'presets', label: 'Presets' },
        { id: 'rcsb', label: 'RCSB' },
    ] as const;

    return (
        <div className="space-y-3">
            <label className="block text-sm font-medium text-slate-400">{label}</label>

            {preparationError && <p role="alert">{preparationError}</p>}
            {fetchError && <p role="alert">{fetchError}</p>}
            {pendingConformation && <label className="block text-sm">Select the exact CIF conformation for PDB consumption
                <select aria-label="Source conformation" value="" onChange={event => select({ ...pendingConformation.source, modelNumber: Number(event.target.value) })}>
                    <option value="" disabled>Choose source model</option>
                    {pendingConformation.models.map(number => <option key={number} value={number}>Model {number}</option>)}
                </select>
                <button type="button" onClick={() => select(null)}>Clear pending source</button>
            </label>}
            {/* Selected target indicator */}
            {selectedTarget && (
                <div className="flex items-center justify-between px-3 py-2 bg-emerald-500/10 border border-emerald-500/30 rounded-lg">
                    <div className="flex items-center gap-2 text-sm">
                        <span className="w-2 h-2 bg-emerald-400 rounded-full" />
                        <span className="text-emerald-300 truncate">
                            {selectedTarget.type === 'upload' && 'Upload: '}
                            {selectedTarget.type === 'run' && 'Run: '}
                            {selectedTarget.type === 'preset' && 'Preset: '}
                            {selectedTarget.type === 'rcsb' && !/^RCSB:\s*/i.test(selectedTarget.name) && 'RCSB: '}
                            {selectedTarget.name}
                            {selectedTarget.document && (
                                <span className="block text-xs">
                                    {selectedTarget.document.target_state
                                        ? `${selectedTarget.document.target_state} · `
                                        : selectedTarget.document.format
                                            ? `${formatBadgeLabel(selectedTarget.document.format)} · `
                                            : 'State not recorded · '}
                                    {selectedTarget.document.logical_path ?? selectedTarget.document.artifact_id}
                                </span>
                            )}
                        </span>
                    </div>
                    {onInspect && <button type="button" className="text-xs text-accent" onClick={() => onInspect(selectedTarget)}>Inspect source</button>}
                    <button type="button"
                        onClick={handleClearSelection}
                        className="text-xs text-red-400 hover:text-red-300"
                    >
                        Clear
                    </button>
                </div>
            )}

            {/* Tabs */}
            <div className="flex gap-1 border-b border-slate-700">
                {tabs.map(tab => (
                    <button type="button"
                        key={tab.id}
                        onClick={() => setActiveTab(tab.id)}
                        className={`px-3 py-2 text-xs font-medium transition-colors ${activeTab === tab.id
                            ? 'text-blue-400 border-b-2 border-blue-400 -mb-px'
                            : 'text-slate-400 hover:text-slate-200'
                            }`}
                    >
                        {tab.label}
                    </button>
                ))}
            </div>

            {/* Tab Content */}
            <div className="bg-slate-800/30 rounded-lg p-3">
                {/* Upload Tab */}
                {activeTab === 'upload' && (
                    <div className="space-y-2">
                        <input
                            type="file"
                            accept=".pdb,.cif,.mmcif"
                            aria-label={`${label} upload`}
                            onChange={handleFileUpload}
                            className="w-full bg-slate-900 border border-slate-700 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-blue-500 outline-none file:mr-4 file:py-1 file:px-4 file:rounded-lg file:border-0 file:bg-blue-600 file:text-white file:cursor-pointer"
                        />
                        <p className="text-xs text-slate-500">Upload a PDB or CIF file from your computer</p>
                        <StructuralSourceFiles onSelect={source => select({ type: 'upload', ...source, url: `/api/files/download/${encodeURIComponent(source.path)}` })} />
                    </div>
                )}

                {activeTab === 'project' && <ProjectStructureSources onSelect={select} />}

                {/* Your Runs Tab */}
                {activeTab === 'runs' && (
                    <div className="space-y-3">
                        {!selectedJob ? (
                            <div className="space-y-2.5">
                                <input
                                    type="text"
                                    aria-label="Search structure runs"
                                    placeholder="Search runs by name..."
                                    value={runsSearch}
                                    onChange={(e) => setRunsSearch(e.target.value)}
                                    className="w-full px-3 py-2 bg-slate-900 border border-slate-700 rounded-lg text-sm text-slate-200 placeholder-slate-500 focus:outline-none focus:ring-2 focus:ring-blue-500"
                                />

                                {(runModelFacets.length > 0 || runsModelFilter) && (
                                    <div className="flex flex-wrap gap-1.5" role="group" aria-label="Filter runs by model">
                                        <button
                                            type="button"
                                            aria-pressed={runsModelFilter === ''}
                                            onClick={() => { setRunsModelFilter(''); setRunsPage(0); }}
                                            className={`px-2 py-1 rounded-md text-xs font-medium transition-colors ${runsModelFilter === ''
                                                ? 'bg-blue-500/20 text-blue-300 border border-blue-500/40'
                                                : 'bg-slate-900/70 text-slate-400 border border-slate-700 hover:text-slate-200'
                                                }`}
                                        >
                                            All{totalModelFacetCount > 0 ? ` (${totalModelFacetCount})` : ''}
                                        </button>
                                        {runModelFacets.map((facet) => (
                                            <button
                                                type="button"
                                                key={facet.model_id}
                                                aria-pressed={runsModelFilter === facet.model_id}
                                                onClick={() => { setRunsModelFilter(facet.model_id); setRunsPage(0); }}
                                                className={`px-2 py-1 rounded-md text-xs font-medium transition-colors ${runsModelFilter === facet.model_id
                                                    ? 'bg-blue-500/20 text-blue-300 border border-blue-500/40'
                                                    : 'bg-slate-900/70 text-slate-400 border border-slate-700 hover:text-slate-200'
                                                    }`}
                                            >
                                                {getModelDisplayName(facet.model_id)} ({facet.count})
                                            </button>
                                        ))}
                                    </div>
                                )}

                                <div className="max-h-72 overflow-y-auto border border-slate-700 rounded-lg bg-slate-900/50 divide-y divide-slate-700/50">
                                    {structureJobsLoading ? (
                                        <div className="text-center py-6 text-slate-400 text-xs">Loading runs...</div>
                                    ) : structureJobsError ? (
                                        <div className="text-center py-6 text-red-400 text-xs">Error loading runs.</div>
                                    ) : structureJobs.length === 0 ? (
                                        <div className="text-center py-6 text-slate-500 text-xs">No runs with structures found.</div>
                                    ) : (
                                        structureJobs.map((job) => (
                                            <button
                                                type="button"
                                                key={job.id}
                                                onClick={() => setSelectedJob(job)}
                                                className="w-full text-left p-2.5 hover:bg-slate-800/70 transition-colors"
                                            >
                                                <div className="flex items-start justify-between gap-2">
                                                    <div className="min-w-0">
                                                        <div className="text-sm font-medium text-slate-200 truncate">{job.name}</div>
                                                        <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-slate-400">
                                                            <span className="px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700">
                                                                {getModelDisplayName(job.model_id)}
                                                            </span>
                                                            {job.mode && <span>{getModeDisplayName(job.mode)}</span>}
                                                            {job.created_at && <span>· {new Date(job.created_at).toLocaleDateString()}</span>}
                                                        </div>
                                                    </div>
                                                    <div className="shrink-0 text-right space-y-1">
                                                        <div className="flex items-center justify-end gap-1">
                                                            {(job.formats ?? []).map((fmt) => (
                                                                <span key={fmt} className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${formatBadgeClass(fmt)}`}>
                                                                    {formatBadgeLabel(fmt)}
                                                                </span>
                                                            ))}
                                                            <span
                                                                className={`inline-flex px-1.5 py-0.5 text-[10px] rounded ${job.status === 'completed'
                                                                    ? 'bg-emerald-500/20 text-emerald-400'
                                                                    : job.status === 'failed'
                                                                        ? 'bg-red-500/20 text-red-400'
                                                                        : 'bg-slate-600/30 text-slate-400'
                                                                    }`}
                                                            >
                                                                {job.status}
                                                            </span>
                                                        </div>
                                                        <div className="text-[11px] text-slate-400">
                                                            {job.structure_count} {job.structure_count === 1 ? 'structure' : 'structures'}
                                                        </div>
                                                    </div>
                                                </div>
                                            </button>
                                        ))
                                    )}
                                </div>

                                {totalRunsPages > 1 && (
                                    <div className="flex items-center justify-between pt-1 text-xs text-slate-400">
                                        <button
                                            type="button"
                                            disabled={runsPage === 0}
                                            onClick={() => setRunsPage(p => Math.max(0, p - 1))}
                                            className="px-2.5 py-1 bg-slate-800 border border-slate-700 rounded text-slate-300 hover:bg-slate-700 disabled:opacity-40 disabled:cursor-not-allowed"
                                        >
                                            Previous
                                        </button>
                                        <span>Page {runsPage + 1} of {totalRunsPages}</span>
                                        <button
                                            type="button"
                                            disabled={runsPage >= totalRunsPages - 1}
                                            onClick={() => setRunsPage(p => Math.min(totalRunsPages - 1, p + 1))}
                                            className="px-2.5 py-1 bg-slate-800 border border-slate-700 rounded text-slate-300 hover:bg-slate-700 disabled:opacity-40 disabled:cursor-not-allowed"
                                        >
                                            Next
                                        </button>
                                    </div>
                                )}
                            </div>
                        ) : (
                            <div className="space-y-3">
                                <button type="button"
                                    onClick={() => setSelectedJob(null)}
                                    className="text-sm text-blue-400 hover:text-blue-300 flex items-center gap-1"
                                >
                                    ← Back to Runs
                                </button>

                                <div className="flex flex-wrap items-center justify-between gap-2 bg-slate-900 border border-slate-600 rounded-lg px-3 py-2 text-sm text-white">
                                    <div className="min-w-0 flex items-center gap-2">
                                        <span className="font-medium truncate">{selectedJob.name}</span>
                                        <span className="px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 border border-slate-700 text-[11px]">
                                            {getModelDisplayName(selectedJob.model_id)}
                                        </span>
                                        <span className="text-slate-400 text-xs">
                                            ({selectedJob.structure_count} {selectedJob.structure_count === 1 ? 'structure' : 'structures'})
                                        </span>
                                    </div>
                                    <div className="flex items-center gap-1">
                                        {(selectedJob.formats ?? []).map((fmt) => (
                                            <span key={fmt} className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${formatBadgeClass(fmt)}`}>
                                                {formatBadgeLabel(fmt)}
                                            </span>
                                        ))}
                                    </div>
                                </div>

                                {/* Sort Controls */}
                                <div className="flex gap-2 text-xs">
                                    <select
                                        aria-label="Sort structures"
                                        value={sortBy}
                                        onChange={(e) => { setSortBy(e.target.value as typeof sortBy); setItemsPage(0); }}
                                        className="bg-slate-900 border border-slate-600 rounded px-2 py-1 text-slate-300 outline-none focus:border-blue-500"
                                    >
                                        <option value="plddt">Sort by pLDDT</option>
                                        <option value="iptm">Sort by iPTM</option>
                                        <option value="pae">Sort by pAE</option>
                                        <option value="ptm">Sort by pTM</option>
                                        <option value="conf_score">Sort by Confidence</option>
                                        <option value="created_at">Sort by Date</option>
                                    </select>
                                    <button type="button"
                                        onClick={() => { setSortDesc(prev => !prev); setItemsPage(0); }}
                                        className="px-2 py-1 bg-slate-900 border border-slate-600 rounded text-slate-300 hover:bg-slate-800"
                                    >
                                        {sortDesc ? 'Desc' : 'Asc'}
                                    </button>
                                </div>

                                <div className="space-y-1 max-h-64 overflow-y-auto">
                                    {structureItemsLoading ? (
                                        <div className="text-center py-2 text-slate-500 text-sm">Loading structures...</div>
                                    ) : structureItemsError ? (
                                        <div className="text-center py-2 text-red-400 text-sm">Error loading structures.</div>
                                    ) : structureItems.length === 0 ? (
                                        <div className="text-center py-2 text-slate-500 text-sm">
                                            No structures found in this run.
                                        </div>
                                    ) : (
                                        structureItems.map((item) => {
                                            const displayName = item.name || item.filename;
                                            return (
                                                <div key={`${item.source_kind}:${item.source_id}`}>
                                                    <button type="button"
                                                        onClick={() => handleStructureItemSelect(item)}
                                                        className={`w-full flex items-center justify-between gap-2 px-3 py-2 rounded-lg text-sm transition-colors ${isStructureItemSelected(item)
                                                            ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/30'
                                                            : 'bg-slate-900/50 text-slate-300 hover:bg-slate-700/50'
                                                            }`}
                                                    >
                                                        <div className="min-w-0 text-left">
                                                            <div className="flex items-center gap-1.5">
                                                                <span className="truncate">{displayName}</span>
                                                                <span className={`shrink-0 px-1.5 py-0.5 rounded text-[10px] font-medium ${formatBadgeClass(item.format)}`}>
                                                                    {formatBadgeLabel(item.format)}
                                                                </span>
                                                                {item.role && (
                                                                    <span className="shrink-0 text-[10px] text-slate-400">
                                                                        {item.role}
                                                                    </span>
                                                                )}
                                                            </div>
                                                            {item.filename && item.filename !== displayName && (
                                                                <div className="text-[11px] text-slate-500 truncate">{item.filename}</div>
                                                            )}
                                                        </div>
                                                        <div className="shrink-0 flex flex-wrap items-center justify-end gap-2 text-xs text-slate-400">
                                                            {item.plddt != null && Number.isFinite(item.plddt) && <span>pLDDT: {item.plddt.toFixed(1)}</span>}
                                                            {item.iptm != null && Number.isFinite(item.iptm) && <span>ipTM: {item.iptm.toFixed(2)}</span>}
                                                            {item.ptm != null && Number.isFinite(item.ptm) && <span>pTM: {item.ptm.toFixed(2)}</span>}
                                                            {item.pae != null && Number.isFinite(item.pae) && <span>pAE: {item.pae.toFixed(1)}</span>}
                                                            {item.conf_score != null && Number.isFinite(item.conf_score) && <span>Conf: {item.conf_score.toFixed(2)}</span>}
                                                        </div>
                                                    </button>
                                                    {item.design_id && (
                                                        <button type="button" className="px-3 py-1 text-xs text-blue-400 hover:text-blue-300" onClick={() => setDocumentDesign({ id: item.design_id!, name: displayName, jobId: selectedJob.id })}>Documents / states for {displayName}</button>
                                                    )}
                                                </div>
                                            );
                                        })
                                    )}
                                </div>

                                {documentDesign && <div className="space-y-2 rounded-lg border border-[var(--border-color)] p-3" aria-label="Saved structure documents">
                                    <div className="flex justify-between gap-2"><span className="text-sm">{documentDesign.name} · exact documents / states</span><button type="button" onClick={() => setDocumentDesign(null)}>Close documents</button></div>
                                    {documentsQuery.isFetching && <p role="status">Loading documents…</p>}
                                    {documentsQuery.error && <p role="alert">{documentsQuery.error.message}</p>}
                                    {!documentsQuery.isFetching && !documentsQuery.error && !documents.length && <p className="text-xs">No alternate documents are recorded. The Design primary source remains available above.</p>}
                                    {documents.map((document, index) => <div key={document.artifact_id ?? index} className="text-xs">
                                        {document.download_url ? <button type="button" className="w-full rounded border border-[var(--border-color)] p-2 text-left hover:text-accent" onClick={() => select({ type: 'run', name: `${documentDesign.name} · ${document.target_state ?? 'document'}`, designId: documentDesign.id, jobId: documentDesign.jobId, url: document.download_url, document: { ...document } })}>{document.target_state ?? 'State not recorded'} · {document.logical_path ?? document.artifact_id} {document.primary ? '· primary' : ''}</button> : <span>{document.target_state ?? 'State not recorded'} · {document.logical_path ?? document.artifact_id} · no download supplied</span>}
                                    </div>)}
                                </div>}

                                {/* Pagination Controls */}
                                {selectedJob && totalItemsPages > 1 && (
                                    <div className="flex items-center justify-between pt-2 border-t border-slate-700/50">
                                        <button type="button"
                                            onClick={() => setItemsPage(p => Math.max(0, p - 1))}
                                            disabled={itemsPage === 0}
                                            className="px-2 py-1 text-xs bg-slate-800 hover:bg-slate-700 text-slate-300 rounded disabled:opacity-50 disabled:cursor-not-allowed"
                                        >
                                            Previous
                                        </button>
                                        <span className="text-xs text-slate-500">
                                            Page {itemsPage + 1} of {totalItemsPages}
                                        </span>
                                        <button type="button"
                                            onClick={() => setItemsPage(p => Math.min(totalItemsPages - 1, p + 1))}
                                            disabled={itemsPage >= totalItemsPages - 1}
                                            className="px-2 py-1 text-xs bg-slate-800 hover:bg-slate-700 text-slate-300 rounded disabled:opacity-50 disabled:cursor-not-allowed"
                                        >
                                            Next
                                        </button>
                                    </div>
                                )}
                            </div>
                        )}
                    </div>
                )}

                {/* Presets Tab */}
                {activeTab === 'presets' && (
                    <div className="space-y-3 max-h-48 overflow-y-auto">
                        {Object.keys(groupedPresets).length === 0 ? (
                            <p className="text-xs text-slate-500">No presets configured.</p>
                        ) : (
                            Object.entries(groupedPresets).map(([category, items]) => (
                                <div key={category}>
                                    <div className="text-xs text-slate-500 uppercase tracking-wider mb-1.5">{category}</div>
                                    <div className="flex flex-wrap gap-1.5">
                                        {items.map(preset => (
                                            <button type="button"
                                                key={preset.id}
                                                onClick={() => handlePresetSelect(preset)}
                                                title={preset.description}
                                                className={`px-2 py-1 text-xs rounded-md transition-colors ${selectedTarget?.path === preset.path
                                                    ? 'bg-emerald-500/20 text-emerald-300 border border-emerald-500/50'
                                                    : 'bg-slate-700/50 text-slate-300 hover:bg-slate-600/50'
                                                    }`}
                                            >
                                                {preset.name}
                                            </button>
                                        ))}
                                    </div>
                                </div>
                            ))
                        )}
                    </div>
                )}

                {/* RCSB Tab */}
                {activeTab === 'rcsb' && (
                    <div className="space-y-3">
                        {/* Direct PDB ID */}
                        <div>
                            <div className="text-xs text-slate-500 mb-1">Direct PDB ID</div>
                            <div className="flex gap-2">
                                <input
                                    type="text"
                                    value={pdbIdInput}
                                    onChange={(e) => setPdbIdInput(e.target.value.toUpperCase())}
                                    placeholder="4I27"
                                    maxLength={4}
                                    className="w-24 bg-slate-900 border border-slate-600 rounded-lg px-3 py-2 text-sm text-white placeholder-slate-500 focus:ring-2 focus:ring-blue-500 font-mono"
                                />
                                <button type="button"
                                    onClick={() => fetchRcsbMutation.mutate({ pdbId: pdbIdInput, epoch: ++selectionEpoch.current })}
                                    disabled={pdbIdInput.length !== 4 || fetchRcsbMutation.isPending}
                                    className="px-4 py-2 bg-blue-600 text-white rounded-lg text-sm font-medium hover:bg-blue-500 disabled:opacity-50 disabled:cursor-not-allowed"
                                >
                                    {fetchRcsbMutation.isPending ? '...' : 'Fetch'}
                                </button>
                            </div>
                        </div>

                        {/* Keyword Search */}
                        <div>
                            <div className="text-xs text-slate-500 mb-1">Search by keyword</div>
                            <input
                                type="text"
                                value={searchQuery}
                                onChange={(e) => setSearchQuery(e.target.value)}
                                placeholder="e.g., CD20 antigen"
                                className="w-full bg-slate-900 border border-slate-600 rounded-lg px-3 py-2 text-sm text-white placeholder-slate-500 focus:ring-2 focus:ring-blue-500"
                            />

                            {searchLoading && (
                                <div className="text-xs text-slate-400 mt-2">Searching...</div>
                            )}
                            {searchResults.length > 0 && (
                                <div className="mt-2 space-y-1 max-h-32 overflow-y-auto">
                                    {searchResults.map(result => (
                                        <button type="button"
                                            key={result.pdb_id}
                                            onClick={() => fetchRcsbMutation.mutate({ pdbId: result.pdb_id, epoch: ++selectionEpoch.current })}
                                            disabled={fetchRcsbMutation.isPending}
                                            className="w-full text-left px-2 py-1.5 rounded-lg bg-slate-900/50 hover:bg-slate-700/50 transition-colors"
                                        >
                                            <div className="flex items-center gap-2">
                                                <span className="font-mono text-xs text-blue-400 font-medium">
                                                    {result.pdb_id}
                                                </span>
                                                {result.resolution && (
                                                    <span className="text-xs text-slate-500">
                                                        {result.resolution.toFixed(1)}Å
                                                    </span>
                                                )}
                                            </div>
                                            <div className="text-xs text-slate-300 truncate">
                                                {result.title}
                                            </div>
                                        </button>
                                    ))}
                                </div>
                            )}
                        </div>

                        <div className="pt-2 border-t border-slate-700/50 space-y-2">
                            <div className="flex items-center gap-2">
                                <div className="text-xs text-slate-500">Cached PDBs</div>
                                <select
                                    value={cachedRcsbSortBy}
                                    onChange={(e) => setCachedRcsbSortBy(e.target.value as 'last_used_at' | 'cached_at' | 'pdb_id')}
                                    className="flex-1 bg-slate-900 border border-slate-600 rounded-lg px-2 py-1.5 text-sm text-white"
                                >
                                    <option value="last_used_at">Recently Used</option>
                                    <option value="cached_at">Recently Cached</option>
                                    <option value="pdb_id">PDB ID</option>
                                </select>
                                <span className="text-xs text-slate-500">
                                    {cachedRcsb.length} cached
                                </span>
                            </div>

                            {cachedRcsbLoading ? (
                                <div className="text-xs text-slate-400">Loading cached PDBs...</div>
                            ) : sortedCachedRcsb.length === 0 ? (
                                <div className="text-xs text-slate-500">
                                    No cached RCSB PDBs yet.
                                </div>
                            ) : (
                                <div className="space-y-1 max-h-40 overflow-y-auto">
                                    {sortedCachedRcsb.map((entry) => (
                                        <button type="button"
                                            key={`${entry.pdb_id}:${entry.format || 'pdb'}`}
                                            onClick={() => fetchRcsbMutation.mutate({
                                                pdbId: entry.pdb_id,
                                                epoch: ++selectionEpoch.current,
                                                format: entry.format === 'mmcif' ? 'cif' : entry.format === 'pdb' ? 'pdb' : undefined,
                                            })}
                                            disabled={fetchRcsbMutation.isPending}
                                            className="w-full text-left px-2 py-1.5 rounded-lg bg-slate-900/50 hover:bg-slate-700/50 transition-colors"
                                        >
                                            <div className="flex items-center justify-between gap-2">
                                                <div className="flex items-center gap-1.5">
                                                    <span className="font-mono text-xs text-blue-400 font-medium">
                                                        {entry.pdb_id}
                                                    </span>
                                                    <span className={`px-1.5 py-0.5 rounded text-[10px] font-medium ${formatBadgeClass(entry.format)}`}>
                                                        {formatBadgeLabel(entry.format)}
                                                    </span>
                                                </div>
                                                <span className="text-xs text-slate-500">
                                                    {(entry.size_bytes / 1024).toFixed(1)} KB
                                                </span>
                                            </div>
                                            <div className="mt-1 flex items-center justify-between text-[11px] text-slate-500">
                                                <span>Used {formatCacheTimestamp(entry.last_used_at)}</span>
                                                <span>Cached {formatCacheTimestamp(entry.cached_at)}</span>
                                            </div>
                                        </button>
                                    ))}
                                </div>
                            )}
                        </div>
                    </div>
                )}
            </div>
        </div>
    );
}

export default TargetAntigenSelector;
