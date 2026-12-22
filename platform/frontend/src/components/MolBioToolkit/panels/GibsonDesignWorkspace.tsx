import { useEffect, useMemo, useRef, useState } from 'react';
import {
    calculatePrimerThermo,
    designGibsonAssembly,
    saveDesignedGibsonAssembly,
    type AssemblyFragmentInput,
    type GibsonDesignRequest,
    type GibsonDesignResponse,
    type GibsonDesignedPrimer,
    type GibsonJunctionDistribution,
    type GibsonJunctionInput,
    type PrimerThermoResponse,
    type SavedGibsonDesignRequest,
} from '../../../lib/api';
import { buildAssemblyPrimersCsv, buildFragmentsFasta } from '../utils/exportData';
import type { SequenceData } from '../types';
import { GibsonStairsView } from './assembly/GibsonStairsView';

interface GibsonDesignWorkspaceProps {
    fragments: AssemblyFragmentInput[];
    preparations: Record<string, 'pcr' | 'ready_linear'>;
    saveName: string;
    saveDescription: string;
    sequenceName: string;
    initialCircular: boolean;
    restored?: SavedGibsonDesignRequest | null;
    onSaved?: () => void;
    onLoadProduct: (sequenceData: SequenceData, savedSequenceId?: string | null) => void;
    onUpdateFragment?: (fragmentId: string, patch: Partial<AssemblyFragmentInput>) => void;
    onPreparationChange?: (fragmentId: string, preparation: 'pcr' | 'ready_linear') => void;
    onMoveFragment?: (index: number, direction: -1 | 1) => void;
}

/** Mapped product site when the server supplies one; otherwise "needs review" (never 0/0). */
function primerProductSite(primer: GibsonDesignResponse['primers'][number]): { start: number; end: number; binding_status?: 'needs_review' } {
    const site = primer.product_site;
    return site ? { start: site.start, end: site.end } : { start: 0, end: 0, binding_status: 'needs_review' };
}

type JunctionEdit = { overlap: string; distribution: '' | GibsonJunctionDistribution };
const DISTRIBUTION_LABEL: Record<string, string> = {
    split: 'split between both primers',
    left: 'on left primer',
    right: 'on right primer',
    homology: 'shared homology, no tail needed',
};
/** Fragments of this length or shorter are carried as linkers on their neighbours' primers. */
const LINKER_MAX = 40;

function errorMessage(error: unknown): string {
    const value = error as {
        response?: { data?: { detail?: unknown } };
        message?: string;
    };
    const detail = value?.response?.data?.detail;
    if (typeof detail === 'string') return detail;
    if (Array.isArray(detail)) {
        return detail.map((item) => {
            if (item && typeof item === 'object' && 'msg' in item) return String(item.msg);
            return JSON.stringify(item);
        }).join('; ');
    }
    return value?.message || 'Gibson design failed';
}

function inlinePrimerDeltaG(primer: GibsonDesignedPrimer): number | null {
    const raw = primer as unknown as Record<string, unknown>;
    const candidates = [
        raw.hairpin_dg,
        raw.delta_g,
        raw.dg_kcal_mol,
        (raw.thermo as { hairpin?: { dg_kcal_mol?: unknown } } | undefined)?.hairpin?.dg_kcal_mol,
    ];
    for (const candidate of candidates) {
        if (typeof candidate === 'number' && Number.isFinite(candidate)) {
            return candidate;
        }
    }
    return null;
}

function splitPrimerTailAndAnneal(primer: GibsonDesignedPrimer): { tail: string; anneal: string } {
    const full = primer.full_sequence || '';
    const tail = primer.tail_sequence || '';
    const anneal = primer.annealing_sequence || '';
    if (tail && anneal && `${tail}${anneal}` === full) {
        return { tail, anneal };
    }
    if (tail && full.startsWith(tail)) {
        return { tail, anneal: full.slice(tail.length) };
    }
    if (anneal && full.endsWith(anneal)) {
        return { tail: full.slice(0, full.length - anneal.length), anneal };
    }
    return { tail, anneal: anneal || full };
}

function buildPrimersFasta(primers: GibsonDesignedPrimer[]): string {
    return `${primers.map((primer) => {
        const dir = primer.direction === 'forward' ? 'F' : 'R';
        return `>${primer.fragment_name}_${dir}|len=${primer.full_sequence.length}|tm=${primer.tm.toFixed(1)}C\n${primer.full_sequence}`;
    }).join('\n')}\n`;
}

function buildIdtOrderCsv(primers: GibsonDesignedPrimer[]): string {
    const csvCell = (value: unknown) => `"${String(value ?? '').replace(/"/g, '""')}"`;
    const header = ['Name', 'Sequence', 'Scale', 'Purification', 'Tm_C', 'Length_nt', 'Tail_5prime', 'Anneal_3prime'];
    const rows = primers.map((primer) => {
        const dir = primer.direction === 'forward' ? 'F' : 'R';
        const scale = primer.full_sequence.length > 60 ? '100nm' : '25nm';
        const purification = primer.full_sequence.length > 60 ? 'PAGE' : 'STD';
        return [
            `${primer.fragment_name}_${dir}`,
            primer.full_sequence,
            scale,
            purification,
            primer.tm.toFixed(1),
            primer.full_sequence.length,
            primer.tail_sequence,
            primer.annealing_sequence,
        ].map(csvCell).join(',');
    });
    return `${[header.join(','), ...rows].join('\n')}\n`;
}

export function GibsonDesignWorkspace({
    fragments,
    preparations,
    saveName,
    saveDescription,
    sequenceName,
    initialCircular,
    restored,
    onLoadProduct,
    onSaved,
    onUpdateFragment,
    onPreparationChange,
    onMoveFragment,
}: GibsonDesignWorkspaceProps) {
    const [circular, setCircular] = useState(initialCircular);
    const [overlap, setOverlap] = useState(30);
    const [targetTm, setTargetTm] = useState(60);
    const [minAnneal, setMinAnneal] = useState(13);
    const [result, setResult] = useState<GibsonDesignResponse | null>(null);
    const [loading, setLoading] = useState<'design' | 'save' | null>(null);
    const [error, setError] = useState<string | null>(null);
    const [junctionEdits, setJunctionEdits] = useState<Record<string, JunctionEdit>>({});
    const [selectedFragmentId, setSelectedFragmentId] = useState<string | null>(fragments[0]?.id ?? null);
    const [copiedFasta, setCopiedFasta] = useState(false);
    const [thermoState, setThermoState] = useState<{ loading: boolean; data: PrimerThermoResponse | null; error: string | null }>({
        loading: false,
        data: null,
        error: null,
    });
    const requestScopeRef = useRef('');

    useEffect(() => {
        setSelectedFragmentId((current) => (
            current && fragments.some((fragment) => fragment.id === current) ? current : (fragments[0]?.id ?? null)
        ));
    }, [fragments]);

    // One row per join between consecutive fragments longer than 40 nt, plus the circular closure.
    const junctionRows = useMemo(() => {
        const main = fragments.filter((fragment) => fragment.sequence.length > LINKER_MAX);
        const rows: Array<{ left: AssemblyFragmentInput; right: AssemblyFragmentInput }> = [];
        main.forEach((left, index) => {
            const right = main[index + 1] ?? (circular ? main[0] : undefined);
            if (right) rows.push({ left, right });
        });
        return rows;
    }, [circular, fragments]);
    const prep = (fragmentId: string) => preparations[fragmentId] || 'pcr';
    // Only rows the user changed from Auto/default are sent.
    const junctions = useMemo<GibsonJunctionInput[]>(() => junctionRows.flatMap(({ left }) => {
        const edit = junctionEdits[left.id];
        if (!edit) return [];
        const overlapText = edit.overlap.trim();
        const overlapValue = overlapText === '' ? null : Number(overlapText);
        const distribution = edit.distribution || null;
        return overlapValue === null && distribution === null ? [] : [{ after_fragment_id: left.id, overlap: overlapValue, distribution }];
    }), [junctionEdits, junctionRows]);
    const editJunction = (fragmentId: string, patch: Partial<JunctionEdit>) => setJunctionEdits((current) => ({
        ...current,
        [fragmentId]: { ...(current[fragmentId] ?? { overlap: '', distribution: '' }), ...patch },
    }));
    const distributionOption = (value: GibsonJunctionDistribution, left: AssemblyFragmentInput, right: AssemblyFragmentInput) => {
        const label = value === 'split' ? 'Split between both primers' : value === 'left' ? 'On left primer' : 'On right primer';
        const blocker = (value !== 'right' && prep(left.id) !== 'pcr') ? left : (value !== 'left' && prep(right.id) !== 'pcr') ? right : null;
        return { value, disabled: blocker !== null, label: blocker ? `${label} (${blocker.name} is ready linear: no primers)` : label };
    };

    const payload = useMemo<GibsonDesignRequest>(() => ({
        fragments: fragments.map((fragment) => ({
            ...fragment,
            preparation: preparations[fragment.id] || 'pcr',
        })),
        circular,
        overlap,
        target_tm: targetTm,
        min_anneal: minAnneal,
        ...(junctions.length > 0 ? { junctions } : {}),
    }), [circular, fragments, junctions, minAnneal, overlap, preparations, targetTm]);
    const requestScope = JSON.stringify({ ...payload, fragments: payload.fragments.map((fragment) => ({ ...fragment, name: undefined, source_name: undefined })) });
    requestScopeRef.current = requestScope;

    useEffect(() => {
        setCircular(initialCircular);
    }, [initialCircular]);

    // A reopened saved design restores its settings for editing; calculating again makes a new result.
    useEffect(() => {
        if (!restored) return;
        if (typeof restored.circular === 'boolean') setCircular(restored.circular);
        if (typeof restored.overlap === 'number') setOverlap(restored.overlap);
        if (typeof restored.target_tm === 'number') setTargetTm(restored.target_tm);
        if (typeof restored.min_anneal === 'number') setMinAnneal(restored.min_anneal);
        setJunctionEdits(Object.fromEntries((restored.junctions ?? []).map((junction) => [junction.after_fragment_id, {
            overlap: junction.overlap == null ? '' : String(junction.overlap),
            distribution: junction.distribution ?? '',
        } satisfies JunctionEdit])));
    }, [restored]);

    const download = (content: string, filename: string, type: string) => {
        const url = URL.createObjectURL(new Blob([content], { type }));
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = filename;
        anchor.click();
        URL.revokeObjectURL(url);
    };
    const exportName = (saveName.trim() || sequenceName || 'gibson-design').replace(/[^A-Za-z0-9._-]+/g, '_');
    const downloadPrimers = () => {
        if (!result) return;
        download(buildAssemblyPrimersCsv(result.primers.map((primer) => ({
            id: primer.id, name: `${primer.fragment_name} ${primer.direction === 'forward' ? 'F' : 'R'}`, direction: primer.direction,
            full_sequence: primer.full_sequence, annealing_sequence: primer.annealing_sequence, tail_sequence: primer.tail_sequence,
            tm: primer.tm, tm_model: primer.tm_model ?? '', warnings: primer.warnings,
        }))), `${exportName}-primers.csv`, 'text/csv');
    };
    const downloadIdtCsv = () => {
        if (!result || result.primers.length === 0) return;
        download(buildIdtOrderCsv(result.primers), `${exportName}-idt-primers.csv`, 'text/csv');
    };
    const copyPrimersFasta = () => {
        if (!result || result.primers.length === 0) return;
        const text = buildPrimersFasta(result.primers);
        const write = navigator.clipboard?.writeText(text);
        if (write) {
            void write.then(() => {
                setCopiedFasta(true);
                window.setTimeout(() => setCopiedFasta(false), 1800);
            }).catch(() => {
                setError('Clipboard copy failed.');
            });
        }
    };
    const downloadFragments = () => {
        if (!result) return;
        download(buildFragmentsFasta(result.designed_fragments.map((fragment) => ({ id: fragment.id, name: fragment.name, sequence: fragment.sequence }))), `${exportName}-fragments.fasta`, 'text/plain');
    };

    const runViennaRnaThermo = async () => {
        if (!result || result.primers.length === 0) return;
        setThermoState({ loading: true, data: null, error: null });
        const scope = requestScope;
        try {
            const response = await calculatePrimerThermo({
                primers: result.primers.map((primer) => ({
                    id: primer.id,
                    name: `${primer.fragment_name} ${primer.direction === 'forward' ? 'F' : 'R'}`,
                    sequence: primer.full_sequence,
                })),
            });
            if (requestScopeRef.current === scope) {
                setThermoState({ loading: false, data: response.data, error: null });
            }
        } catch (thermoError: unknown) {
            if (requestScopeRef.current === scope) {
                setThermoState({ loading: false, data: null, error: errorMessage(thermoError) });
            }
        }
    };

    useEffect(() => {
        setResult(null);
        setError(null);
        setThermoState({ loading: false, data: null, error: null });
    }, [requestScope]);

    const previewController = useRef<AbortController | null>(null);
    useEffect(() => {
        setLoading(null);
        return () => previewController.current?.abort();
    }, [requestScope]);

    const runDesign = async () => {
        if (fragments.length < 1) {
            setError('Add a fragment before designing.');
            return;
        }
        previewController.current?.abort();
        const controller = new AbortController();
        previewController.current = controller;
        setLoading('design');
        setError(null);
        setThermoState({ loading: false, data: null, error: null });
        const scope = requestScope;
        try {
            const response = await designGibsonAssembly(payload, controller.signal);
            if (!controller.signal.aborted && requestScopeRef.current === scope) setResult(response.data);
        } catch (runError: unknown) {
            if (!controller.signal.aborted && requestScopeRef.current === scope) setError(errorMessage(runError));
        } finally {
            if (!controller.signal.aborted && requestScopeRef.current === scope) setLoading(null);
        }
    };

    const saveDesign = async () => {
        if (!result) return;
        setLoading('save');
        setError(null);
        const scope = requestScope;
        try {
            const response = await saveDesignedGibsonAssembly({
                ...payload,
                selected_candidate_checksum: result.selected_candidate_checksum,
                computation_id: result.computation_id,
                new_name: saveName.trim() || `${sequenceName} Gibson product`,
                save_description: saveDescription.trim() || undefined,
            });
            onSaved?.();
            if (requestScopeRef.current === scope) setResult(response.data);
        } catch (saveError: unknown) {
            if (requestScopeRef.current === scope) setError(errorMessage(saveError));
        } finally {
            if (requestScopeRef.current === scope) setLoading(null);
        }
    };

    const loadPreview = () => {
        if (!result) return;
        const saved = result.saved_sequence;
        const product = result.selected_product;
        const preservedFeatures = (saved?.features ?? (product as { features?: SequenceData['features'] }).features ?? []) as SequenceData['features'];
        onLoadProduct({
            name: saved?.name || saveName.trim() || `${sequenceName} Gibson preview`,
            description: saved?.description || saveDescription || 'pydna-designed Gibson assembly preview',
            sequence: product.sequence,
            circular: product.circular,
            sequenceType: 'dna',
            features: preservedFeatures,
            primers: result.primers.map((primer) => ({
                id: primer.id,
                name: `${primer.fragment_name} ${primer.direction}`,
                sequence: primer.full_sequence,
                sequenceType: 'dna' as const,
                ...primerProductSite(primer),
                strand: primer.direction === 'forward' ? 1 as const : -1 as const,
                tm: primer.tm,
                ...(primerProductSite(primer).binding_status ? { binding_warning: 'No mapped binding site; review before use.' } : {}),
                notes: {
                    fragment_id: primer.fragment_id,
                    annealing_sequence: primer.annealing_sequence,
                    tail_sequence: primer.tail_sequence,
                    warnings: primer.warnings,
                },
            })),
            translations: [],
            analysisTracks: [],
            parentId: saved?.parent_id ?? null,
            operation: saved?.operation ?? 'gibson',
            operationParams: saved?.operation_params ?? {
                engine: result.engine,
                engine_version: result.engine_version,
                candidate_checksum: result.selected_candidate_checksum,
                overlap: result.overlap,
                target_tm: result.target_tm,
                min_anneal: result.min_anneal,
                primers: result.primers,
            },
            version: saved?.version ?? 1,
        }, saved?.id || null);
    };

    const groupedPrimerCards = useMemo(() => {
        if (!result || result.primers.length === 0) return [];
        const groups = new Map<string, { fragmentId: string; fragmentName: string; fragmentIndex: number; primers: GibsonDesignedPrimer[] }>();
        result.primers.forEach((primer) => {
            const existing = groups.get(primer.fragment_id);
            if (existing) {
                existing.primers.push(primer);
            } else {
                const idx = fragments.findIndex((fragment) => fragment.id === primer.fragment_id);
                groups.set(primer.fragment_id, {
                    fragmentId: primer.fragment_id,
                    fragmentName: primer.fragment_name,
                    fragmentIndex: idx >= 0 ? idx : groups.size,
                    primers: [primer],
                });
            }
        });
        return Array.from(groups.values()).sort((a, b) => a.fragmentIndex - b.fragmentIndex);
    }, [fragments, result]);

    const thermoByPrimerId = useMemo(() => {
        const map = new Map<string, number>();
        if (!thermoState.data) return map;
        for (const entry of thermoState.data.primers) {
            const dgValues = [entry.hairpin?.dg_kcal_mol, entry.self_dimer?.dg_kcal_mol].filter(
                (v): v is number => typeof v === 'number' && Number.isFinite(v),
            );
            if (entry.id && dgValues.length > 0) {
                map.set(entry.id, Math.min(...dgValues));
            }
        }
        return map;
    }, [thermoState.data]);

    return (
        <div className="@container space-y-4">
            {fragments.length > 0 && (
                <GibsonStairsView
                    fragments={fragments}
                    circular={circular}
                    workflowLabel="DNAWeaver + pydna"
                    preparations={preparations}
                    junctions={result?.selected_product.junctions}
                    configuredOverlap={overlap}
                    targetTm={targetTm}
                    junctionEdits={junctionEdits}
                    warnings={result?.warnings}
                    validationNotes={result?.selected_product.validation_notes}
                    hasDesignResult={Boolean(result)}
                    candidateCount={result?.candidates.length}
                    engineLabel={result ? `${result.engine} ${result.engine_version}` : 'pydna'}
                    selectedFragmentId={selectedFragmentId}
                    onSelectFragment={setSelectedFragmentId}
                    onUpdateFragment={onUpdateFragment}
                    onPreparationChange={onPreparationChange}
                    onMoveFragment={onMoveFragment}
                    onEditJunction={editJunction}
                />
            )}

            <div className="grid gap-3 rounded-xl border border-[#24324a] bg-[#131f36] p-3.5 sm:grid-cols-4">
                <label className="space-y-1">
                    <span className="text-[11px] uppercase tracking-[0.12em] text-slate-400">Product topology</span>
                    <select
                        value={circular ? 'circular' : 'linear'}
                        onChange={(event) => setCircular(event.target.value === 'circular')}
                        className="w-full rounded-lg border border-slate-700 bg-[#0f172a] px-2.5 py-1.5 text-xs text-slate-100"
                    >
                        <option value="circular">Circular plasmid</option>
                        <option value="linear">Linear product</option>
                    </select>
                </label>
                <label className="space-y-1">
                    <span className="text-[11px] uppercase tracking-[0.12em] text-slate-400">Overlap</span>
                    <input
                        type="number"
                        min={15}
                        max={80}
                        value={overlap}
                        onChange={(event) => setOverlap(Number(event.target.value))}
                        className="w-full rounded-lg border border-slate-700 bg-[#0f172a] px-2.5 py-1.5 text-xs text-slate-100"
                    />
                    <div className="text-[11px] text-slate-500">15–80 nt</div>
                </label>
                <label className="space-y-1">
                    <span className="text-[11px] uppercase tracking-[0.12em] text-slate-400">Target annealing Tm</span>
                    <input
                        type="number"
                        min={45}
                        max={72}
                        step={0.5}
                        value={targetTm}
                        onChange={(event) => setTargetTm(Number(event.target.value))}
                        className="w-full rounded-lg border border-slate-700 bg-[#0f172a] px-2.5 py-1.5 text-xs text-slate-100"
                    />
                    <div className="text-[11px] text-slate-500">°C</div>
                </label>
                <label className="space-y-1">
                    <span className="text-[11px] uppercase tracking-[0.12em] text-slate-400">Minimum anneal</span>
                    <input
                        type="number"
                        min={10}
                        max={30}
                        value={minAnneal}
                        onChange={(event) => setMinAnneal(Number(event.target.value))}
                        className="w-full rounded-lg border border-slate-700 bg-[#0f172a] px-2.5 py-1.5 text-xs text-slate-100"
                    />
                    <div className="text-[11px] text-slate-500">nt</div>
                </label>
            </div>

            {junctionRows.length > 0 && (
                <div data-junction-editor className="space-y-2 rounded-xl border border-[#24324a] bg-[#131f36] p-3.5">
                    <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-slate-400">Junction overlaps</div>
                    <p className="text-xs text-slate-400">Build bottom-up: order your parts, then set each junction&apos;s overlap; a part of 40 nt or less is carried as a linker on its neighbours&apos; primers.</p>
                    {junctionRows.map(({ left, right }) => {
                        const edit = junctionEdits[left.id];
                        return (
                            <div key={left.id} data-junction-row={left.id} className="grid items-center gap-2 text-xs sm:grid-cols-[minmax(0,1fr)_110px_minmax(0,1.3fr)]">
                                <div className="min-w-0 break-words text-slate-200">{left.name} → {right.name}</div>
                                <input
                                    type="number"
                                    min={15}
                                    max={80}
                                    aria-label={`Overlap after ${left.name} (nt)`}
                                    placeholder={String(overlap)}
                                    value={edit?.overlap ?? ''}
                                    onChange={(event) => editJunction(left.id, { overlap: event.target.value })}
                                    className="w-full rounded-lg border border-slate-700 bg-[#0f172a] px-2 py-1.5 text-xs text-slate-100"
                                />
                                <select
                                    aria-label={`Overlap distribution after ${left.name}`}
                                    value={edit?.distribution ?? ''}
                                    onChange={(event) => editJunction(left.id, { distribution: event.target.value as '' | GibsonJunctionDistribution })}
                                    className="w-full rounded-lg border border-slate-700 bg-[#0f172a] px-2 py-1.5 text-xs text-slate-100"
                                >
                                    <option value="">Auto</option>
                                    {(['split', 'left', 'right'] as const).map((value) => {
                                        const option = distributionOption(value, left, right);
                                        return <option key={value} value={value} disabled={option.disabled}>{option.label}</option>;
                                    })}
                                </select>
                            </div>
                        );
                    })}
                </div>
            )}

            <button
                type="button"
                onClick={() => void runDesign()}
                disabled={loading !== null || fragments.length < 1}
                className="w-full rounded-lg bg-gradient-to-b from-blue-500 to-blue-600 px-4 py-2.5 font-semibold text-white shadow-sm transition-colors hover:from-blue-400 hover:to-blue-500 disabled:opacity-50"
            >
                {loading === 'design' ? 'Designing…' : 'Design & Simulate'}
            </button>

            {error && (
                <div className="rounded-lg border border-red-800 bg-red-900/30 px-3 py-2 text-sm text-red-300">
                    {error}
                </div>
            )}

            {result && (
                <div className="space-y-4">
                    {/* LIVE 3-COLUMN GIBSON OVERLAP PRIMER CARDS */}
                    <section
                        data-gibson-primer-cards="true"
                        aria-label="Live Gibson overlap primer set"
                        className="space-y-3 rounded-xl border border-[#24324a] bg-[#131f36] p-4 shadow-sm"
                    >
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <h5 className="text-[11px] font-bold uppercase tracking-[0.06em] text-slate-400">
                                Live Gibson Overlap Primer Set ({result.primers.length} {result.primers.length === 1 ? 'Primer' : 'Primers'} · Cyan = 5&prime; Homology Tail · White = Annealing)
                            </h5>
                            <div className="flex flex-wrap items-center gap-2">
                                {result.primers.length > 0 && (
                                    <button
                                        type="button"
                                        onClick={() => void runViennaRnaThermo()}
                                        disabled={thermoState.loading}
                                        className="rounded-md border border-teal-500/40 bg-teal-500/15 px-2.5 py-1 text-[11px] font-semibold text-teal-200 transition-colors hover:bg-teal-500/25 disabled:opacity-50"
                                    >
                                        {thermoState.loading ? 'Computing ΔG…' : thermoState.data ? 'Re-run ViennaRNA ΔG' : 'ViennaRNA ΔG QC'}
                                    </button>
                                )}
                                <button
                                    type="button"
                                    onClick={copyPrimersFasta}
                                    disabled={result.primers.length === 0}
                                    className="rounded-md border border-slate-600 bg-slate-800 px-2.5 py-1 text-[11px] font-semibold text-slate-200 transition-colors hover:bg-slate-700 disabled:opacity-40"
                                >
                                    {copiedFasta ? 'Copied FASTA' : 'Copy FASTA'}
                                </button>
                                <button
                                    type="button"
                                    onClick={downloadIdtCsv}
                                    disabled={result.primers.length === 0}
                                    className="rounded-md border border-slate-600 bg-slate-800 px-2.5 py-1 text-[11px] font-semibold text-slate-200 transition-colors hover:bg-slate-700 disabled:opacity-40"
                                >
                                    Download IDT CSV
                                </button>
                            </div>
                        </div>

                        {thermoState.error && (
                            <div className="rounded-lg border border-amber-800/60 bg-amber-950/30 px-3 py-1.5 text-xs text-amber-300">
                                ViennaRNA QC unavailable: {thermoState.error}
                            </div>
                        )}

                        {result.primers.length === 0 ? (
                            <div className="rounded-lg border border-dashed border-slate-700 bg-[#0f172a] px-3 py-3 text-xs text-slate-400">
                                No PCR primers were generated for ready-linear inputs.
                            </div>
                        ) : (
                            <div className="grid grid-cols-1 gap-3 @3xl:grid-cols-3">
                                {groupedPrimerCards.map((group) => {
                                    const isSelected = group.fragmentId === selectedFragmentId;
                                    const groupDgValues = group.primers
                                        .map((primer) => thermoByPrimerId.get(primer.id) ?? inlinePrimerDeltaG(primer))
                                        .filter((value): value is number => value !== null);
                                    const worstDg = groupDgValues.length > 0 ? Math.min(...groupDgValues) : null;
                                    const totalWarnings = group.primers.reduce((sum, primer) => sum + primer.warnings.length, 0);

                                    const dgClassName = worstDg === null
                                        ? (totalWarnings === 0
                                            ? 'border-emerald-500/35 bg-emerald-500/15 text-emerald-300'
                                            : 'border-amber-500/40 bg-amber-500/15 text-amber-300')
                                        : worstDg <= -6.0
                                            ? 'border-rose-500/40 bg-rose-500/15 text-rose-300'
                                            : worstDg <= -3.0
                                                ? 'border-amber-500/40 bg-amber-500/15 text-amber-300'
                                                : 'border-emerald-500/35 bg-emerald-500/15 text-emerald-300';

                                    return (
                                        <div
                                            key={group.fragmentId}
                                            data-gibson-primer-card={group.fragmentId}
                                            onClick={() => setSelectedFragmentId(group.fragmentId)}
                                            className={`flex min-w-0 cursor-pointer flex-col gap-2 rounded-lg border bg-[#0f172a] p-3 transition-colors ${
                                                isSelected
                                                    ? 'border-teal-400/60 ring-1 ring-teal-400/20'
                                                    : 'border-[#24324a] hover:border-slate-600'
                                            }`}
                                        >
                                            <div className="flex items-center justify-between gap-2 text-xs">
                                                <strong className="truncate font-semibold text-slate-100" title={group.fragmentName}>
                                                    F{group.fragmentIndex + 1} · {group.fragmentName}
                                                </strong>
                                                {worstDg !== null ? (
                                                    <span
                                                        data-primer-dg-badge="true"
                                                        className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${dgClassName}`}
                                                    >
                                                        {worstDg > -3.0 ? `ΔG OK (${worstDg.toFixed(1)})` : `ΔG ${worstDg.toFixed(1)}`}
                                                    </span>
                                                ) : (
                                                    <span className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${dgClassName}`}>
                                                        {totalWarnings === 0 ? 'QC OK' : `${totalWarnings} warn`}
                                                    </span>
                                                )}
                                            </div>

                                            <div className="space-y-2">
                                                {group.primers.map((primer) => {
                                                    const { tail, anneal } = splitPrimerTailAndAnneal(primer);
                                                    const dirLabel = primer.direction === 'forward' ? 'Fwd' : 'Rev';
                                                    const primerDg = thermoByPrimerId.get(primer.id) ?? inlinePrimerDeltaG(primer);
                                                    return (
                                                        <div key={primer.id} className="space-y-1">
                                                            <div className="break-all font-mono text-[11px] leading-relaxed">
                                                                <span className="text-slate-400">
                                                                    {dirLabel} ({primer.full_sequence.length} nt · {primer.tm.toFixed(1)}°C
                                                                    {primerDg !== null ? ` · ΔG ${primerDg.toFixed(1)}` : ''}):{' '}
                                                                </span>
                                                                {tail && (
                                                                    <span data-primer-tail="true" className="font-semibold text-cyan-300">
                                                                        {tail}
                                                                    </span>
                                                                )}
                                                                <span data-primer-anneal="true" className="text-slate-100">
                                                                    {anneal}
                                                                </span>
                                                            </div>
                                                            {!primer.product_site && (
                                                                <div className="text-[10px] text-amber-300">Binding site needs review</div>
                                                            )}
                                                            {(primer.template_site || primer.product_site) && (
                                                                <div className="flex flex-wrap gap-x-2 text-[10px] text-slate-500">
                                                                    {primer.template_site && (
                                                                        <span>template {primer.template_site.start + 1}–{primer.template_site.end} ({primer.template_site.strand === -1 ? '−' : '+'})</span>
                                                                    )}
                                                                    {primer.product_site && (
                                                                        <span>product {primer.product_site.start + 1}–{primer.product_site.end} ({primer.product_site.strand === -1 ? '−' : '+'})</span>
                                                                    )}
                                                                </div>
                                                            )}
                                                            {primer.warnings.length > 0 && (
                                                                <div className="text-[10px] text-amber-300">{primer.warnings.join(' • ')}</div>
                                                            )}
                                                        </div>
                                                    );
                                                })}
                                            </div>
                                        </div>
                                    );
                                })}
                            </div>
                        )}
                    </section>

                    {/* RESULT SUMMARY, VALIDATED JUNCTIONS & PROVENANCE FOOTER */}
                    <div className="space-y-4 rounded-xl border border-[#24324a] bg-[#131f36] p-4">
                        <div className="flex flex-wrap items-start justify-between gap-3">
                            <div>
                                <div className="font-medium text-slate-100">Exact intended product selected</div>
                                <div className="mt-1 text-xs text-slate-400">
                                    {result.selected_product.length.toLocaleString()} nt • {result.circular ? 'circular' : 'linear'} • {result.engine} {result.engine_version}
                                </div>
                                <div className="mt-1 text-[11px] text-slate-500">
                                    {result.candidates.length} unique candidate{result.candidates.length === 1 ? '' : 's'} • checksum {result.selected_candidate_checksum.slice(0, 12)}…
                                </div>
                            </div>
                            <div className="flex flex-wrap gap-2">
                                <button
                                    type="button"
                                    onClick={loadPreview}
                                    className="rounded-lg bg-cyan-600 px-3 py-2 text-xs font-medium text-white hover:bg-cyan-500"
                                >
                                    Load preview
                                </button>
                                <button type="button" onClick={downloadPrimers} disabled={result.primers.length === 0} className="rounded-lg bg-slate-700 px-3 py-2 text-xs font-medium text-white hover:bg-slate-600 disabled:opacity-40">Download primers CSV</button>
                                <button type="button" onClick={downloadFragments} disabled={result.designed_fragments.length === 0} className="rounded-lg bg-slate-700 px-3 py-2 text-xs font-medium text-white hover:bg-slate-600 disabled:opacity-40">Download fragments FASTA</button>
                            </div>
                        </div>

                        {result.warnings.length > 0 && (
                            <div className="space-y-1 rounded-lg border border-amber-900/50 bg-amber-950/40 px-3 py-2 text-xs text-amber-300">
                                {result.warnings.map((warning) => <div key={warning}>{warning}</div>)}
                            </div>
                        )}

                        <div className="space-y-2">
                            <div className="text-[11px] font-bold uppercase tracking-[0.06em] text-slate-400">Validated junctions</div>
                            <div className="grid gap-2 @3xl:grid-cols-2">
                                {result.selected_product.junctions.map((junction, index) => (
                                    <div key={`${junction.left_fragment_id}:${junction.right_fragment_id}:${index}`} className="rounded-lg border border-slate-800 bg-[#0f172a] px-3 py-2">
                                        <div className="text-xs font-medium text-slate-200">{junction.left_fragment_name} → {junction.right_fragment_name}</div>
                                        <div className="mt-1 text-xs text-slate-400">{junction.overlap_length} nt overlap{typeof junction.overlap_tm === 'number' ? ` • overlap Tm ${junction.overlap_tm.toFixed(1)} °C` : ''}{typeof junction.overlap_gc === 'number' ? ` • GC ${junction.overlap_gc.toFixed(1)} %` : ''}{junction.distribution ? ` • ${DISTRIBUTION_LABEL[junction.distribution] ?? junction.distribution}` : ''}</div>
                                        {junction.notes.length > 0 && <div className="mt-1 text-[11px] text-amber-300">{junction.notes.join(' • ')}</div>}
                                        <div className="mt-1 break-all font-mono text-[11px] text-cyan-300/80">{junction.overlap_sequence}</div>
                                    </div>
                                ))}
                            </div>
                        </div>

                        <button
                            type="button"
                            onClick={() => void saveDesign()}
                            disabled={loading !== null || Boolean(result.saved_sequence)}
                            className="w-full rounded-lg bg-emerald-600 px-3 py-2 font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
                        >
                            {result.saved_sequence
                                ? `Saved as ${result.saved_sequence.name}`
                                : loading === 'save'
                                    ? 'Saving…'
                                    : 'Save as new construct'}
                        </button>
                    </div>
                </div>
            )}
        </div>
    );
}
