import { useEffect, useState } from 'react';
import { X, Upload, Download, Plus, Trash2, Sparkles } from 'lucide-react';
import type { Job } from '../../lib/api';
import { Button } from '../../components/ui/Button';
import { Input } from '../../components/ui/Input';
import {
    PROJECT_ANALYTICS_CONFIG_SCHEMA,
    parseFactorRowsFromTsv,
    serializeFactorRowsToTsv,
    type ProjectAnalyticsConfig,
    type ProjectAnalyticsFactorRow,
    type ProjectAnalyticsPocketPair,
    type ProjectAnalyticsSubdomain,
    type SuggestFactorTableResponse,
} from './projectAnalyticsApi';

interface ProjectConfigDrawerProps {
    open: boolean;
    onClose: () => void;
    config: ProjectAnalyticsConfig;
    recordId: string | null;
    jobs: readonly Job[];
    saving: boolean;
    suggestedFactors?: SuggestFactorTableResponse | null;
    suggestingFactors?: boolean;
    onSuggestFactors?: () => void;
    onClearSuggestedFactors?: () => void;
    onSave: (next: ProjectAnalyticsConfig) => Promise<void>;
}

function parseRangesText(raw: string): Array<[number, number]> {
    const out: Array<[number, number]> = [];
    for (const part of raw.split(/[,;∪]+/)) {
        const match = part.trim().match(/^(-?\d+)\s*[-–:]\s*(-?\d+)$/);
        if (match) {
            const a = Number(match[1]);
            const b = Number(match[2]);
            if (Number.isFinite(a) && Number.isFinite(b) && a <= b) {
                out.push([a, b]);
            }
        }
    }
    return out;
}

function formatRangesText(ranges: readonly [number, number][]): string {
    return ranges.map(([a, b]) => `${a}-${b}`).join(', ');
}

export function ProjectConfigDrawer({
    open,
    onClose,
    config,
    recordId,
    jobs,
    saving,
    suggestedFactors,
    suggestingFactors = false,
    onSuggestFactors,
    onClearSuggestedFactors,
    onSave,
}: ProjectConfigDrawerProps) {
    const [title, setTitle] = useState(config.title);
    const [referenceLabel, setReferenceLabel] = useState(config.reference_label ?? '');
    const [referenceOffset, setReferenceOffset] = useState(String(config.reference_offset ?? 1));
    const [plddtCutoff, setPlddtCutoff] = useState(String(config.rigid_core_plddt_cutoff ?? 80));
    const [excludeText, setExcludeText] = useState(formatRangesText(config.exclude_ranges ?? []));
    const [subdomains, setSubdomains] = useState<Array<{ name: string; rangesText: string }>>([]);
    const [pockets, setPockets] = useState<ProjectAnalyticsPocketPair[]>(config.pocket_pairs ?? []);
    const [factorRows, setFactorRows] = useState<ProjectAnalyticsFactorRow[]>(config.factor_rows ?? []);
    const [tsvDraft, setTsvDraft] = useState('');
    const [showTsvImport, setShowTsvImport] = useState(false);
    const [error, setError] = useState<string | null>(null);

    useEffect(() => {
        if (!open) return;
        setTitle(config.title || 'Project Analytics Configuration');
        setReferenceLabel(config.reference_label ?? '');
        setReferenceOffset(String(config.reference_offset ?? 1));
        setPlddtCutoff(String(config.rigid_core_plddt_cutoff ?? 80));
        setExcludeText(formatRangesText(config.exclude_ranges ?? []));
        setSubdomains(
            (config.subdomains ?? []).map((sd) => ({
                name: sd.name,
                rangesText: formatRangesText(sd.ranges),
            })),
        );
        setPockets([...(config.pocket_pairs ?? [])]);
        setFactorRows([...(config.factor_rows ?? [])]);
        setError(null);
    }, [open, config]);

    if (!open) return null;

    const handleAutoSeedFactors = () => {
        const existingIds = new Set(factorRows.map((r) => r.job_id));
        const added: ProjectAnalyticsFactorRow[] = [];
        for (const job of jobs) {
            if (existingIds.has(job.id)) continue;
            const tokens = job.name.split('__').filter(Boolean);
            const rowFactor = tokens.length >= 2 ? tokens[1]! : job.name;
            const colFactor = tokens.length >= 3 ? tokens[2]! : (job.mode || 'default');
            added.push({
                job_id: job.id,
                row_factor: rowFactor,
                col_factor: colFactor,
                expected_positive: null,
                subgroup: job.batch_name || null,
                label: job.name,
            });
        }
        setFactorRows([...factorRows, ...added]);
    };

    const handleApplySuggestedRows = () => {
        if (!suggestedFactors || suggestedFactors.suggested_rows.length === 0) return;
        setFactorRows(
            suggestedFactors.suggested_rows.map((r) => ({
                job_id: r.job_id,
                row_factor: r.row_factor,
                col_factor: r.col_factor,
                label: r.label ?? null,
                expected_positive: r.expected_positive ?? null,
                subgroup: null,
            })),
        );
        onClearSuggestedFactors?.();
    };

    const handleImportTsv = () => {
        const parsed = parseFactorRowsFromTsv(tsvDraft);
        if (parsed.length === 0) {
            setError('TSV requires header columns: job_id, row_factor, col_factor (tab-separated).');
            return;
        }
        setFactorRows(parsed);
        setShowTsvImport(false);
        setError(null);
    };

    const handleExportTsv = () => {
        const tsv = serializeFactorRowsToTsv(factorRows);
        const blob = new Blob([tsv], { type: 'text/tab-separated-values;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const link = document.createElement('a');
        link.href = url;
        link.download = 'project-analytics-factors.tsv';
        link.click();
        URL.revokeObjectURL(url);
    };

    const handleSubmit = async () => {
        setError(null);
        const parsedSubdomains: ProjectAnalyticsSubdomain[] = [];
        for (const sd of subdomains) {
            const name = sd.name.trim();
            const ranges = parseRangesText(sd.rangesText);
            if (!name) continue;
            if (ranges.length === 0) {
                setError(`Subdomain "${name}" needs at least one valid interval (e.g. 10-120, 180-210).`);
                return;
            }
            parsedSubdomains.push({ name, ranges });
        }
        const nextConfig: ProjectAnalyticsConfig = {
            ...config,
            schema: PROJECT_ANALYTICS_CONFIG_SCHEMA,
            title: title.trim() || 'Project Analytics Configuration',
            reference_label: referenceLabel.trim() || null,
            reference_offset: Number.isFinite(Number(referenceOffset)) ? Number(referenceOffset) : 1,
            rigid_core_plddt_cutoff: Math.max(0, Math.min(100, Number(plddtCutoff) || 80)),
            exclude_ranges: parseRangesText(excludeText),
            factor_rows: factorRows.filter((r) => r.job_id.trim() && r.row_factor.trim() && r.col_factor.trim()),
            subdomains: parsedSubdomains,
            pocket_pairs: pockets.filter((p) => p.label.trim() && Number.isFinite(p.pos_a) && Number.isFinite(p.pos_b)),
            residue_crosswalk: config.residue_crosswalk ?? {},
            linked_msa_receipt_id: config.linked_msa_receipt_id ?? null,
        };
        try {
            await onSave(nextConfig);
            onClose();
        } catch (err) {
            setError(err instanceof Error ? err.message : 'Unable to save project analytics configuration.');
        }
    };

    return (
        <div
            role="dialog"
            aria-modal="true"
            aria-label="Project Analytics Configuration"
            className="fixed inset-0 z-50 flex justify-end bg-black/60 backdrop-blur-xs"
            onClick={(e) => { if (e.target === e.currentTarget) onClose(); }}
        >
            <div className="flex h-full w-full max-w-2xl flex-col border-l border-border-primary bg-surface-secondary text-content-primary shadow-2xl">
                <div className="flex items-center justify-between border-b border-border-primary px-5 py-4">
                    <div>
                        <h2 className="text-sm font-bold text-content-primary">Project Analytics Config</h2>
                        <p className="text-xs text-content-muted">
                            Stored per-project as versioned ResearchRecord{recordId ? ` (${recordId.slice(0, 12)})` : ' (new)'} and snapshotted into each AnalysisRun.
                        </p>
                    </div>
                    <Button variant="ghost" size="sm" onClick={onClose} aria-label="Close config drawer">
                        <X className="h-4 w-4" />
                    </Button>
                </div>

                <div className="flex-1 space-y-5 overflow-y-auto p-5 text-xs">
                    {error && (
                        <div role="alert" className="rounded-lg border border-error/50 bg-error/10 px-3 py-2 text-error">
                            {error}
                        </div>
                    )}

                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                        <label className="space-y-1">
                            <span className="font-semibold text-content-muted">Configuration title</span>
                            <Input value={title} onChange={(e) => setTitle(e.target.value)} />
                        </label>
                        <label className="space-y-1">
                            <span className="font-semibold text-content-muted">Reference frame label (optional)</span>
                            <Input value={referenceLabel} onChange={(e) => setReferenceLabel(e.target.value)} placeholder="Optional canonical reference ID" />
                        </label>
                        <label className="space-y-1">
                            <span className="font-semibold text-content-muted">Reference numbering offset</span>
                            <Input type="number" value={referenceOffset} onChange={(e) => setReferenceOffset(e.target.value)} />
                        </label>
                        <label className="space-y-1">
                            <span className="font-semibold text-content-muted">Rigid-core pLDDT cutoff</span>
                            <Input type="number" value={plddtCutoff} onChange={(e) => setPlddtCutoff(e.target.value)} />
                        </label>
                    </div>

                    <label className="block space-y-1">
                        <span className="font-semibold text-content-muted">Excluded loop ranges (comma-separated, e.g. 40-65, 190-205)</span>
                        <Input value={excludeText} onChange={(e) => setExcludeText(e.target.value)} placeholder="Optional excluded ranges" />
                    </label>

                    <section className="space-y-2 rounded-lg border border-border-primary bg-surface p-3">
                        <div className="flex items-center justify-between">
                            <h3 className="font-bold text-content-primary">Subdomain Definitions</h3>
                            <Button
                                size="sm"
                                variant="secondary"
                                onClick={() => setSubdomains([...subdomains, { name: `Subdomain ${subdomains.length + 1}`, rangesText: '' }])}
                            >
                                <Plus className="h-3.5 w-3.5" /> Add Subdomain
                            </Button>
                        </div>
                        {subdomains.map((sd, idx) => (
                            <div key={idx} className="grid grid-cols-12 items-center gap-2">
                                <div className="col-span-4">
                                    <Input
                                        value={sd.name}
                                        placeholder="Subdomain name"
                                        onChange={(e) => setSubdomains(subdomains.map((item, i) => (i === idx ? { ...item, name: e.target.value } : item)))}
                                    />
                                </div>
                                <div className="col-span-7">
                                    <Input
                                        value={sd.rangesText}
                                        placeholder="e.g. 10-120, 180-210"
                                        onChange={(e) => setSubdomains(subdomains.map((item, i) => (i === idx ? { ...item, rangesText: e.target.value } : item)))}
                                    />
                                </div>
                                <Button
                                    size="sm"
                                    variant="ghost"
                                    onClick={() => setSubdomains(subdomains.filter((_, i) => i !== idx))}
                                    aria-label="Remove subdomain"
                                >
                                    <Trash2 className="h-3.5 w-3.5" />
                                </Button>
                            </div>
                        ))}
                    </section>

                    <section className="space-y-2 rounded-lg border border-border-primary bg-surface p-3">
                        <div className="flex items-center justify-between">
                            <h3 className="font-bold text-content-primary">Pocket Width Residue Pairs</h3>
                            <Button
                                size="sm"
                                variant="secondary"
                                onClick={() => setPockets([...pockets, { label: `Pocket_${pockets.length + 1}`, pos_a: 1, pos_b: 10 }])}
                            >
                                <Plus className="h-3.5 w-3.5" /> Add Pocket Pair
                            </Button>
                        </div>
                        {pockets.map((pk, idx) => (
                            <div key={idx} className="grid grid-cols-12 items-center gap-2">
                                <div className="col-span-5">
                                    <Input
                                        value={pk.label}
                                        onChange={(e) => setPockets(pockets.map((item, i) => (i === idx ? { ...item, label: e.target.value } : item)))}
                                    />
                                </div>
                                <div className="col-span-3">
                                    <Input
                                        type="number"
                                        value={String(pk.pos_a)}
                                        onChange={(e) => setPockets(pockets.map((item, i) => (i === idx ? { ...item, pos_a: Number(e.target.value) } : item)))}
                                    />
                                </div>
                                <div className="col-span-3">
                                    <Input
                                        type="number"
                                        value={String(pk.pos_b)}
                                        onChange={(e) => setPockets(pockets.map((item, i) => (i === idx ? { ...item, pos_b: Number(e.target.value) } : item)))}
                                    />
                                </div>
                                <Button
                                    size="sm"
                                    variant="ghost"
                                    onClick={() => setPockets(pockets.filter((_, i) => i !== idx))}
                                    aria-label="Remove pocket pair"
                                >
                                    <Trash2 className="h-3.5 w-3.5" />
                                </Button>
                            </div>
                        ))}
                    </section>

                    <section className="space-y-2 rounded-lg border border-border-primary bg-surface p-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <div>
                                <h3 className="font-bold text-content-primary">Factorial Matrix Factor Table ({factorRows.length} jobs)</h3>
                                <p className="text-content-muted">Maps jobs to Row factor × Column factor, expected positives, and subgroups.</p>
                            </div>
                            <div className="flex flex-wrap gap-1.5">
                                {onSuggestFactors && (
                                    <Button
                                        size="sm"
                                        variant="secondary"
                                        disabled={suggestingFactors}
                                        onClick={onSuggestFactors}
                                    >
                                        <Sparkles className="h-3.5 w-3.5" />
                                        {suggestingFactors ? 'Suggesting…' : 'Auto-Suggest Factor Table'}
                                    </Button>
                                )}
                                <Button size="sm" variant="secondary" onClick={handleAutoSeedFactors}>Auto-seed from jobs</Button>
                                <Button size="sm" variant="secondary" onClick={() => setShowTsvImport(!showTsvImport)}>
                                    <Upload className="h-3.5 w-3.5" /> Import TSV
                                </Button>
                                <Button size="sm" variant="secondary" onClick={handleExportTsv}>
                                    <Download className="h-3.5 w-3.5" /> Export TSV
                                </Button>
                            </div>
                        </div>

                        {suggestedFactors && (
                            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-accent/40 bg-accent/10 p-2.5">
                                <div className="min-w-0">
                                    <div className="font-semibold text-content-primary">
                                        {suggestedFactors.suggested_rows.length} matched jobs ({suggestedFactors.row_factors.length}×{suggestedFactors.col_factors.length})
                                    </div>
                                    <div className="text-content-muted">{suggestedFactors.confidence_note}</div>
                                </div>
                                <Button
                                    size="sm"
                                    disabled={suggestedFactors.suggested_rows.length === 0}
                                    onClick={handleApplySuggestedRows}
                                >
                                    Apply Suggested Factor Table
                                </Button>
                            </div>
                        )}

                        {showTsvImport && (
                            <div className="space-y-2 rounded border border-border-primary bg-surface-secondary p-2">
                                <textarea
                                    rows={5}
                                    value={tsvDraft}
                                    onChange={(e) => setTsvDraft(e.target.value)}
                                    placeholder={'job_id\trow_factor\tcol_factor\texpected_positive\tsubgroup'}
                                    className="w-full rounded border border-border-primary bg-surface p-2 font-mono text-xs text-content-primary"
                                />
                                <Button size="sm" onClick={handleImportTsv}>Apply TSV rows</Button>
                            </div>
                        )}

                        <div className="max-h-56 space-y-1.5 overflow-y-auto">
                            {factorRows.map((row, idx) => (
                                <div key={`${row.job_id}-${idx}`} className="grid grid-cols-12 items-center gap-1.5">
                                    <div className="col-span-3 truncate font-mono text-content-muted" title={row.label || row.job_id}>
                                        {row.label || row.job_id}
                                    </div>
                                    <div className="col-span-3">
                                        <Input
                                            value={row.row_factor}
                                            placeholder="Row factor"
                                            onChange={(e) => setFactorRows(factorRows.map((r, i) => (i === idx ? { ...r, row_factor: e.target.value } : r)))}
                                        />
                                    </div>
                                    <div className="col-span-3">
                                        <Input
                                            value={row.col_factor}
                                            placeholder="Column factor"
                                            onChange={(e) => setFactorRows(factorRows.map((r, i) => (i === idx ? { ...r, col_factor: e.target.value } : r)))}
                                        />
                                    </div>
                                    <div className="col-span-2">
                                        <select
                                            value={row.expected_positive === true ? '1' : row.expected_positive === false ? '0' : ''}
                                            onChange={(e) => {
                                                const v = e.target.value === '1' ? true : e.target.value === '0' ? false : null;
                                                setFactorRows(factorRows.map((r, i) => (i === idx ? { ...r, expected_positive: v } : r)));
                                            }}
                                            className="w-full rounded border border-border-primary bg-surface-tertiary px-1.5 py-1 text-xs text-content-primary"
                                        >
                                            <option value="">Unlabeled</option>
                                            <option value="1">Pos (+)</option>
                                            <option value="0">Neg (−)</option>
                                        </select>
                                    </div>
                                    <Button
                                        size="sm"
                                        variant="ghost"
                                        onClick={() => setFactorRows(factorRows.filter((_, i) => i !== idx))}
                                        aria-label="Remove factor row"
                                    >
                                        <Trash2 className="h-3.5 w-3.5" />
                                    </Button>
                                </div>
                            ))}
                        </div>
                    </section>
                </div>

                <div className="flex items-center justify-end gap-2 border-t border-border-primary px-5 py-3">
                    <Button variant="secondary" onClick={onClose}>Cancel</Button>
                    <Button onClick={() => void handleSubmit()} disabled={saving}>
                        {saving ? 'Saving revision…' : 'Save New Revision'}
                    </Button>
                </div>
            </div>
        </div>
    );
}
