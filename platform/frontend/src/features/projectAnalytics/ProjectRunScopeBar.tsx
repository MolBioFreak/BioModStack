import { useMemo, useState } from 'react';
import { ChevronDown, ChevronRight, ExternalLink, Filter, FolderCheck, History, Plus, Search, Trash2 } from 'lucide-react';
import type { ProjectHubItem } from '../../lib/projectManager';
import { Button } from '../../components/ui/Button';
import type { ProjectAnalyticsSavedCohort } from './projectAnalyticsTypes';

interface ProjectRunScopeBarProps {
    allItems: readonly ProjectHubItem[];
    selectedJobIds: readonly string[];
    onChangeSelectedJobIds: (nextIds: string[]) => void;
    savedCohorts: readonly ProjectAnalyticsSavedCohort[];
    onSaveCohort: (name: string, jobIds: string[], filterQuery: string) => Promise<void> | void;
    onDeleteCohort: (cohortId: string) => Promise<void> | void;
    savingConfig: boolean;
    savedAnalyticsRuns: readonly ProjectHubItem[];
    activeAnalysisRunId: string | null;
    onLoadSavedAnalysisRun: (item: ProjectHubItem) => void;
    onSaveRunLabel?: (item: ProjectHubItem, title: string, caption: string) => Promise<void>;
    autoSaveToHub: boolean;
    onToggleAutoSaveToHub: (next: boolean) => void;
}

const PAGE_SIZE = 50;

export function ProjectRunScopeBar({
    allItems,
    selectedJobIds,
    onChangeSelectedJobIds,
    savedCohorts,
    onSaveCohort,
    onDeleteCohort,
    savingConfig,
    savedAnalyticsRuns,
    activeAnalysisRunId,
    onLoadSavedAnalysisRun,
    onSaveRunLabel,
    autoSaveToHub,
    onToggleAutoSaveToHub,
}: ProjectRunScopeBarProps) {
    const [scopeOpen, setScopeOpen] = useState(false);
    const [savedOpen, setSavedOpen] = useState(false);

    // Run selector filter state
    const [searchText, setSearchText] = useState('');
    const [useRegex, setUseRegex] = useState(false);
    const [statusFilter, setStatusFilter] = useState<'completed' | 'all'>('completed');
    const [metricFilter,setMetricFilter]=useState<'all'|'max_ipsae'|'max_iptm'|'max_plddt'>('all');
    const [modeFilter, setModeFilter] = useState<string>('all');
    const [page, setPage] = useState(0);
    const [newCohortName, setNewCohortName] = useState('');
    const [savedRunSearch, setSavedRunSearch] = useState('');
    const [editingRunKey, setEditingRunKey] = useState<string | null>(null);
    const [editTitle, setEditTitle] = useState('');
    const [editCaption, setEditCaption] = useState('');
    const [savingRunLabel, setSavingRunLabel] = useState(false);

    const selectedSet = useMemo(() => new Set(selectedJobIds), [selectedJobIds]);
    const completedCount = useMemo(
        () => allItems.filter((item) => item.status === 'completed').length,
        [allItems],
    );

    const modeOptions = useMemo(() => {
        const set = new Set<string>();
        for (const item of allItems) {
            if (item.mode) set.add(item.mode);
        }
        return [...set].sort();
    }, [allItems]);

    const batchGroups = useMemo(() => {
        const map = new Map<string, { label: string; ids: string[]; completedIds: string[] }>();
        for (const item of allItems) {
            const b = item.batch_name || item.batch_id;
            if (!b) continue;
            const entry = map.get(b) ?? { label: b, ids: [], completedIds: [] };
            entry.ids.push(item.id);
            if (item.status === 'completed') entry.completedIds.push(item.id);
            map.set(b, entry);
        }
        return [...map.values()].sort((a, b) => b.ids.length - a.ids.length);
    }, [allItems]);

    const regexError = useMemo(() => {
        if (!useRegex || !searchText.trim()) return null;
        try {
            new RegExp(searchText.trim(), 'i');
            return null;
        } catch (err) {
            return err instanceof Error ? err.message : 'Invalid regex';
        }
    }, [useRegex, searchText]);

    const filteredItems = useMemo(() => {
        const q = searchText.trim();
        let rx: RegExp | null = null;
        if (q && useRegex && !regexError) {
            rx = new RegExp(q, 'i');
        }
        const qLow = q.toLowerCase();
        return allItems.filter((item) => {
            if (statusFilter === 'completed' && item.status !== 'completed') return false;
            if (modeFilter !== 'all' && item.mode !== modeFilter) return false;
            if(metricFilter!=='all' && item[metricFilter]==null) return false;
            if (!q) return true;
            const hay = `${item.id} ${item.experiment_id??''} ${item.title} ${item.subtitle ?? ''} ${item.batch_name ?? ''} ${item.model_id ?? ''} ${item.mode ?? ''}`;
            if (rx) return rx.test(hay);
            return hay.toLowerCase().includes(qLow);
        });
    }, [allItems, searchText, useRegex, regexError, statusFilter, modeFilter,metricFilter]);

    const totalPages = Math.max(1, Math.ceil(filteredItems.length / PAGE_SIZE));
    const safePage = Math.min(page, totalPages - 1);
    const visibleItems = filteredItems.slice(safePage * PAGE_SIZE, (safePage + 1) * PAGE_SIZE);

    const filteredSavedRuns = useMemo(() => {
        const q = savedRunSearch.trim().toLowerCase();
        if (!q) return savedAnalyticsRuns;
        return savedAnalyticsRuns.filter((r) =>
            `${r.title} ${r.caption ?? ''} ${r.subtitle ?? ''} ${r.tool_id ?? ''} ${r.id}`.toLowerCase().includes(q),
        );
    }, [savedAnalyticsRuns, savedRunSearch]);

    const toggleOne = (id: string) => {
        if (selectedSet.has(id)) {
            onChangeSelectedJobIds(selectedJobIds.filter((x) => x !== id));
        } else {
            onChangeSelectedJobIds([...selectedJobIds, id]);
        }
    };

    const handleSaveCohort = async () => {
        const name = newCohortName.trim();
        if (!name || selectedJobIds.length === 0) return;
        await onSaveCohort(name, [...selectedJobIds], searchText.trim());
        setNewCohortName('');
    };

    return (
        <section className="space-y-2 rounded-xl border border-border-primary bg-surface-secondary/70 p-3">
            {/* Compact always-visible bar */}
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                    <button
                        type="button"
                        onClick={() => setScopeOpen((prev) => !prev)}
                        className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 font-semibold transition ${
                            scopeOpen
                                ? 'border-accent bg-accent/15 text-accent'
                                : 'border-border-primary bg-surface-tertiary text-content-primary hover:border-accent/60'
                        }`}
                    >
                        {scopeOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                        <Filter className="h-3.5 w-3.5" />
                        Select Runs &amp; Cohorts
                        <span className="rounded-full bg-accent/20 px-2 py-0.5 font-mono text-[11px] text-accent">
                            {selectedJobIds.length} / {allItems.length}
                        </span>
                    </button>

                    <button
                        type="button"
                        onClick={() => setSavedOpen((prev) => !prev)}
                        className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 font-semibold transition ${
                            savedOpen
                                ? 'border-accent bg-accent/15 text-accent'
                                : 'border-border-primary bg-surface-tertiary text-content-primary hover:border-accent/60'
                        }`}
                    >
                        {savedOpen ? <ChevronDown className="h-3.5 w-3.5" /> : <ChevronRight className="h-3.5 w-3.5" />}
                        <History className="h-3.5 w-3.5" />
                        Saved Analyses ({savedAnalyticsRuns.length})
                    </button>

                    <span className="text-[11px] text-content-muted">
                        {completedCount} completed in project
                        {savedCohorts.length > 0 ? ` · ${savedCohorts.length} saved cohorts` : ''}
                    </span>
                </div>

                <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11px] text-content-muted hover:text-content-primary">
                    <input
                        type="checkbox"
                        checked={autoSaveToHub}
                        onChange={(e) => onToggleAutoSaveToHub(e.target.checked)}
                        className="rounded border-border-primary"
                    />
                    Auto-save runs to Project Hub
                </label>
            </div>

            {/* Collapsible Run / Cohort Selector */}
            {scopeOpen && (
                <div className="space-y-3 border-t border-border-primary pt-3 text-xs">
                    {/* Search + Quick Filters */}
                    <div className="flex flex-wrap items-center gap-2">
                        <div className="relative flex-1 min-w-[220px]">
                            <Search className="pointer-events-none absolute left-2.5 top-2 h-3.5 w-3.5 text-content-muted" />
                            <input
                                type="text"
                                value={searchText}
                                onChange={(e) => {
                                    setSearchText(e.target.value);
                                    setPage(0);
                                }}
                                placeholder="Filter runs by name, batch, mode, model..."
                                className="w-full rounded-lg border border-border-primary bg-surface-tertiary py-1.5 pl-8 pr-3 text-xs text-content-primary placeholder:text-content-muted"
                            />
                        </div>
                        <label className="inline-flex items-center gap-1 text-content-muted">
                            <input
                                type="checkbox"
                                checked={useRegex}
                                onChange={(e) => setUseRegex(e.target.checked)}
                            />
                            Regex
                        </label>
                        <select
                            aria-label="Filter status"
                            value={statusFilter}
                            onChange={(e) => {
                                setStatusFilter(e.target.value as 'completed' | 'all');
                                setPage(0);
                            }}
                            className="rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1.5 text-xs text-content-primary"
                        >
                            <option value="completed">Completed only</option>
                            <option value="all">All statuses</option>
                        </select>
                        <select aria-label="Available metric" className="rounded-lg bg-surface-tertiary p-1 text-xs" value={metricFilter} onChange={e=>{setMetricFilter(e.target.value as typeof metricFilter);setPage(0);}}>
                            <option value="all">All metrics</option><option value="max_ipsae">Has ipSAE</option><option value="max_iptm">Has ipTM</option><option value="max_plddt">Has pLDDT</option>
                        </select>
                        <select
                            aria-label="Filter mode"
                            value={modeFilter}
                            onChange={(e) => {
                                setModeFilter(e.target.value);
                                setPage(0);
                            }}
                            className="rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1.5 text-xs text-content-primary"
                        >
                            <option value="all">All modes</option>
                            {modeOptions.map((m) => (
                                <option key={m} value={m}>{m}</option>
                            ))}
                        </select>
                        <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => onChangeSelectedJobIds(filteredItems.map((i) => i.id))}
                            disabled={filteredItems.length === 0}
                        >
                            Select Filtered ({filteredItems.length})
                        </Button>
                        <Button size="sm" variant="secondary" onClick={()=>{const excluded=new Set(filteredItems.map(i=>i.id));onChangeSelectedJobIds(selectedJobIds.filter(id=>!excluded.has(id)));}}>Exclude filtered</Button>
                        <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => {
                                const merged = new Set(selectedJobIds);
                                for (const i of filteredItems) merged.add(i.id);
                                onChangeSelectedJobIds([...merged]);
                            }}
                            disabled={filteredItems.length === 0}
                        >
                            + Add Filtered
                        </Button>
                        <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => onChangeSelectedJobIds(allItems.filter((i) => i.status === 'completed').map((i) => i.id))}
                        >
                            All Completed ({completedCount})
                        </Button>
                        <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => onChangeSelectedJobIds([])}
                            disabled={selectedJobIds.length === 0}
                        >
                            Clear
                        </Button>
                    </div>

                    {regexError && (
                        <div className="rounded border border-error/40 bg-error/10 px-2.5 py-1 text-[11px] text-error">
                            Regex error: {regexError}
                        </div>
                    )}

                    {/* All Batches / Tranches */}
                    {batchGroups.length > 0 && (
                        <div className="space-y-1">
                            <div className="text-[11px] font-semibold text-content-muted">
                                Batches ({batchGroups.length}) — click to select batch
                            </div>
                            <div className="flex max-h-24 flex-wrap gap-1.5 overflow-y-auto pr-1">
                                {batchGroups.map((bg) => {
                                    const targetIds = statusFilter === 'completed'
                                        ? bg.completedIds
                                        : bg.ids;
                                    const isExact = targetIds.length === selectedJobIds.length
                                        && targetIds.every((id) => selectedSet.has(id));
                                    return (
                                        <button
                                            key={bg.label}
                                            type="button"
                                            onClick={() => onChangeSelectedJobIds(targetIds)}
                                            className={`rounded-full border px-2.5 py-0.5 text-[11px] transition ${
                                                isExact
                                                    ? 'border-accent bg-accent/20 font-semibold text-accent'
                                                    : 'border-border-primary bg-surface-tertiary text-content-primary hover:border-accent/60'
                                            }`}
                                            title={bg.label}
                                        >
                                            {bg.label.length > 48 ? `${bg.label.slice(0, 46)}…` : bg.label} ({targetIds.length})
                                        </button>
                                    );
                                })}
                            </div>
                        </div>
                    )}

                    {/* Saved Named Cohorts */}
                    <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border-primary bg-surface/60 px-2.5 py-2">
                        <span className="inline-flex items-center gap-1 font-semibold text-content-muted">
                            <FolderCheck className="h-3.5 w-3.5" /> Saved Cohorts:
                        </span>
                        {savedCohorts.map((c) => (
                            <span
                                key={c.id}
                                className="inline-flex items-center gap-1 rounded-full border border-border-primary bg-surface-tertiary px-2 py-0.5"
                            >
                                <button
                                    type="button"
                                    onClick={() => onChangeSelectedJobIds(c.job_ids)}
                                    className="text-content-primary hover:text-accent"
                                >
                                    {c.name} ({c.job_ids.length})
                                </button>
                                <button
                                    type="button"
                                    aria-label={`Delete cohort ${c.name}`}
                                    onClick={() => onDeleteCohort(c.id)}
                                    className="text-content-muted hover:text-error"
                                >
                                    <Trash2 className="h-3 w-3" />
                                </button>
                            </span>
                        ))}
                        <div className="ml-auto flex items-center gap-1.5">
                            <input
                                type="text"
                                value={newCohortName}
                                onChange={(e) => setNewCohortName(e.target.value)}
                                placeholder="Save current selection as..."
                                className="w-44 rounded border border-border-primary bg-surface-tertiary px-2 py-1 text-[11px] text-content-primary placeholder:text-content-muted"
                            />
                            <Button
                                size="sm"
                                variant="secondary"
                                disabled={savingConfig || !newCohortName.trim() || selectedJobIds.length === 0}
                                onClick={handleSaveCohort}
                            >
                                <Plus className="h-3 w-3" /> Save Cohort
                            </Button>
                        </div>
                    </div>

                    {/* Paginated Run Checklist */}
                    <div className="max-h-60 overflow-y-auto rounded-lg border border-border-primary bg-surface">
                        <table className="w-full border-collapse text-left text-[11px]">
                            <thead className="sticky top-0 bg-surface-tertiary text-content-muted">
                                <tr>
                                    <th className="w-8 px-2 py-1.5"></th>
                                    <th className="px-2 py-1.5">Run Name</th>
                                    <th className="px-2 py-1.5">Batch</th>
                                    <th className="px-2 py-1.5">Mode</th>
                                    <th className="px-2 py-1.5 text-right">Designs</th>
                                    <th className="px-2 py-1.5 text-right">ipSAE</th>
                                    <th className="px-2 py-1.5 text-right">ipTM</th>
                                    <th className="px-2 py-1.5">Status</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-border-primary/50">
                                {visibleItems.map((item) => {
                                    const checked = selectedSet.has(item.id);
                                    return (
                                        <tr
                                            key={item.id}
                                            onClick={() => toggleOne(item.id)}
                                            className={`cursor-pointer hover:bg-surface-secondary ${checked ? 'bg-accent/5' : ''}`}
                                        >
                                            <td className="px-2 py-1">
                                                <input
                                                    type="checkbox"
                                                    checked={checked}
                                                    onChange={() => toggleOne(item.id)}
                                                    onClick={(e) => e.stopPropagation()}
                                                />
                                            </td>
                                            <td className="max-w-[280px] truncate px-2 py-1 font-medium text-content-primary" title={item.title}>
                                                {item.title}
                                            </td>
                                            <td className="max-w-[200px] truncate px-2 py-1 text-content-muted" title={item.batch_name ?? ''}>
                                                {item.batch_name ?? '—'}
                                            </td>
                                            <td className="px-2 py-1 text-content-muted">{item.mode ?? '—'}</td>
                                            <td className="px-2 py-1 text-right font-mono text-content-muted">{item.design_count ?? '—'}</td>
                                            <td className="px-2 py-1 text-right font-mono text-content-primary">
                                                {item.max_ipsae != null ? item.max_ipsae.toFixed(3) : '—'}
                                            </td>
                                            <td className="px-2 py-1 text-right font-mono text-content-primary">
                                                {item.max_iptm != null ? item.max_iptm.toFixed(3) : '—'}
                                            </td>
                                            <td className="px-2 py-1 text-content-muted">{item.status}</td>
                                        </tr>
                                    );
                                })}
                                {visibleItems.length === 0 && (
                                    <tr>
                                        <td colSpan={8} className="px-3 py-4 text-center text-content-muted">
                                            No runs match current filter.
                                        </td>
                                    </tr>
                                )}
                            </tbody>
                        </table>
                    </div>

                    {totalPages > 1 && (
                        <div className="flex items-center justify-between text-[11px] text-content-muted">
                            <span>
                                Showing {safePage * PAGE_SIZE + 1}–{Math.min((safePage + 1) * PAGE_SIZE, filteredItems.length)} of {filteredItems.length} matching runs
                            </span>
                            <div className="flex items-center gap-1.5">
                                <Button size="sm" variant="secondary" disabled={safePage === 0} onClick={() => setPage((p) => Math.max(0, p - 1))}>
                                    Prev
                                </Button>
                                <span className="font-mono">
                                    {safePage + 1} / {totalPages}
                                </span>
                                <Button size="sm" variant="secondary" disabled={safePage >= totalPages - 1} onClick={() => setPage((p) => Math.min(totalPages - 1, p + 1))}>
                                    Next
                                </Button>
                            </div>
                        </div>
                    )}
                </div>
            )}

            {/* Collapsible Saved Analyses Switcher */}
            {savedOpen && (
                <div className="space-y-2 border-t border-border-primary pt-3 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <input
                            type="text"
                            value={savedRunSearch}
                            onChange={(e) => setSavedRunSearch(e.target.value)}
                            placeholder="Search saved analyses..."
                            className="w-72 rounded-lg border border-border-primary bg-surface-tertiary px-2.5 py-1 text-xs text-content-primary placeholder:text-content-muted"
                        />
                        <span className="text-[11px] text-content-muted">
                            Click Load to open any saved AnalysisRun directly here without recomputing.
                        </span>
                    </div>
                    {filteredSavedRuns.length === 0 ? (
                        <div className="rounded-lg border border-border-primary bg-surface px-3 py-4 text-center text-content-muted">
                            No saved analyses found for this project yet.
                        </div>
                    ) : (
                        <div className="max-h-64 divide-y divide-border-primary/60 overflow-y-auto rounded-lg border border-border-primary bg-surface">
                            {filteredSavedRuns.map((item) => {
                                const isToolkit = item.kind === 'stats_toolkit_run';
                                const isActive = activeAnalysisRunId === item.id;
                                const rowKey = `${item.kind}:${item.id}`;
                                const isEditing = editingRunKey === rowKey;
                                return (
                                    <div
                                        key={rowKey}
                                        className={`px-3 py-2 ${isActive ? 'bg-accent/10' : 'hover:bg-surface-secondary'}`}
                                    >
                                        <div className="flex flex-wrap items-center justify-between gap-2">
                                            <div className="min-w-0 flex-1">
                                                <div className="flex items-center gap-2">
                                                    <span className="truncate font-semibold text-content-primary">{item.title}</span>
                                                    <span className="rounded border border-border-primary bg-surface-tertiary px-1.5 py-0.5 font-mono text-[10px] text-content-muted">
                                                        {item.tool_id ?? item.kind}
                                                    </span>
                                                    {isActive && (
                                                        <span className="rounded bg-accent/20 px-1.5 py-0.5 text-[10px] font-semibold text-accent">
                                                            Loaded
                                                        </span>
                                                    )}
                                                </div>
                                                <div className="text-[11px] text-content-muted">
                                                    {item.subtitle}
                                                    {item.updated_at ? ` · ${item.updated_at.slice(0, 16).replace('T', ' ')}` : ''}
                                                </div>
                                                {item.caption && (
                                                    <div className="mt-0.5 text-[11px] text-content-secondary">{item.caption}</div>
                                                )}
                                            </div>
                                            <div className="flex items-center gap-1.5">
                                                {onSaveRunLabel && (
                                                    <Button
                                                        size="sm"
                                                        variant="secondary"
                                                        onClick={() => {
                                                            setEditTitle(item.title);
                                                            setEditCaption(item.caption ?? '');
                                                            setEditingRunKey(isEditing ? null : rowKey);
                                                        }}
                                                    >
                                                        {isEditing ? 'Close' : 'Rename'}
                                                    </Button>
                                                )}
                                                {isToolkit ? (
                                                    <a
                                                        href={item.open_href ?? `/stats?run_id=${encodeURIComponent(item.id)}`}
                                                        target="_blank"
                                                        rel="noreferrer"
                                                        className="inline-flex items-center gap-1 rounded-md border border-border-primary bg-surface-tertiary px-2.5 py-1 text-[11px] font-semibold text-content-primary hover:border-accent hover:text-accent"
                                                    >
                                                        Open in Stats Toolkit <ExternalLink className="h-3 w-3" />
                                                    </a>
                                                ) : (
                                                    <Button
                                                        size="sm"
                                                        variant={isActive ? 'primary' : 'secondary'}
                                                        onClick={() => {
                                                            onLoadSavedAnalysisRun(item);
                                                            setSavedOpen(false);
                                                        }}
                                                    >
                                                        Load Saved Run
                                                    </Button>
                                                )}
                                            </div>
                                        </div>
                                        {isEditing && onSaveRunLabel && (
                                            <form
                                                className="mt-2 grid gap-1.5 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_auto]"
                                                onSubmit={async (e) => {
                                                    e.preventDefault();
                                                    setSavingRunLabel(true);
                                                    try {
                                                        await onSaveRunLabel(item, editTitle, editCaption);
                                                        setEditingRunKey(null);
                                                    } finally {
                                                        setSavingRunLabel(false);
                                                    }
                                                }}
                                            >
                                                <input
                                                    type="text"
                                                    aria-label="Saved run name"
                                                    value={editTitle}
                                                    onChange={(e) => setEditTitle(e.target.value)}
                                                    maxLength={255}
                                                    placeholder="Run name"
                                                    className="rounded border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                                                />
                                                <input
                                                    type="text"
                                                    aria-label="Saved run caption"
                                                    value={editCaption}
                                                    onChange={(e) => setEditCaption(e.target.value)}
                                                    maxLength={4000}
                                                    placeholder="Optional caption or notes"
                                                    className="rounded border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                                                />
                                                <Button size="sm" type="submit" disabled={savingRunLabel}>
                                                    {savingRunLabel ? 'Saving…' : 'Save'}
                                                </Button>
                                            </form>
                                        )}
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </div>
            )}
        </section>
    );
}
