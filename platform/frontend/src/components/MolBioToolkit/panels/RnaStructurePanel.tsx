import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
    fetchRnaStructureOptions,
    foldRnaStructure,
    partitionRnaStructure,
    type RnaPairProbability,
    type RnaStructureResult,
    type RnaStructureSettings,
} from '../../../lib/api';
import type { AnalysisTrack, SequenceData } from '../types';
import type { RnaStructureDisplayMode } from '../RnaStructureViewer';
import { useInputOwnership } from './useInputOwnership';

interface RnaStructurePanelProps {
    sequenceData: SequenceData;
    structureResult: RnaStructureResult | null;
    displayMode: RnaStructureDisplayMode;
    onDisplayModeChange: (mode: RnaStructureDisplayMode) => void;
    onStructureResultChange: (result: RnaStructureResult | null) => void;
    selectedTrackId: string | null;
    onSelectedTrackChange: (trackId: string | null) => void;
    onAnalysisTracksChange: (tracks: AnalysisTrack[]) => void;
    hideSummaryCards?: boolean;
}

const VIENNARNA_GAS_CONSTANT_KCAL = 0.00198717;

const RNA_OPEN_TO_CLOSE: Record<string, string> = {
    '(': ')',
    '[': ']',
    '{': '}',
    '<': '>',
};

const RNA_CLOSE_TO_OPEN: Record<string, string> = {
    ')': '(',
    ']': '[',
    '}': '{',
    '>': '<',
};

type ExtendedRnaPartition = NonNullable<RnaStructureResult['partition']> & {
    mfe_frequency?: number | null;
    ensemble_diversity?: number | null;
    pairs?: RnaPairProbability[] | null;
};

export interface RnaThermodynamicMetrics {
    mfeEnergy: number | null;
    ensembleEnergy: number | null;
    mfeFrequencyPct: number | null;
    ensembleDiversity: number | null;
    pairedBasesCount: number;
    totalLength: number;
    pairedBasesPct: number;
    basePairsCount: number;
}

export interface RnaPredictedStem {
    id: string;
    start1: number;
    end1: number;
    leftStart1: number;
    leftEnd1: number;
    rightStart1: number;
    rightEnd1: number;
    lengthBp: number;
    meanProbability: number | null;
    motifKind: 'hairpin' | 'helix';
    loopLength: number | null;
}

export function computeRnaThermodynamicMetrics(result: RnaStructureResult): RnaThermodynamicMetrics {
    const dotBracket = result.mfe?.dot_bracket ?? '';
    let pairedBasesCount = 0;
    for (let idx = 0; idx < dotBracket.length; idx += 1) {
        const ch = dotBracket[idx];
        if (ch === '(' || ch === ')') {
            pairedBasesCount += 1;
        }
    }
    const totalLength = dotBracket.length || result.length || 0;
    const pairedBasesPct = totalLength > 0 ? (pairedBasesCount / totalLength) * 100 : 0;

    const mfeEnergy = typeof result.mfe?.energy_kcal_mol === 'number' && Number.isFinite(result.mfe.energy_kcal_mol)
        ? result.mfe.energy_kcal_mol
        : null;

    const partition = (result.partition ?? null) as ExtendedRnaPartition | null;
    const ensembleEnergy = partition && typeof partition.ensemble_free_energy_kcal_mol === 'number' && Number.isFinite(partition.ensemble_free_energy_kcal_mol)
        ? partition.ensemble_free_energy_kcal_mol
        : null;

    let mfeFrequencyPct: number | null = null;
    if (partition) {
        if (typeof partition.mfe_frequency === 'number' && Number.isFinite(partition.mfe_frequency)) {
            const rawFreq = partition.mfe_frequency;
            mfeFrequencyPct = Math.max(0, Math.min(100, rawFreq <= 1 ? rawFreq * 100 : rawFreq));
        } else if (mfeEnergy !== null && ensembleEnergy !== null) {
            const tempC = typeof result.settings?.temperature_c === 'number' && Number.isFinite(result.settings.temperature_c)
                ? result.settings.temperature_c
                : 37;
            const rt = VIENNARNA_GAS_CONSTANT_KCAL * (tempC + 273.15);
            if (rt > 0) {
                const prob = Math.exp(-(mfeEnergy - ensembleEnergy) / rt);
                if (Number.isFinite(prob)) {
                    mfeFrequencyPct = Math.max(0, Math.min(100, prob * 100));
                }
            }
        }
    }

    let ensembleDiversity: number | null = null;
    if (partition) {
        if (typeof partition.ensemble_diversity === 'number' && Number.isFinite(partition.ensemble_diversity)) {
            ensembleDiversity = partition.ensemble_diversity;
        } else if (typeof partition.mean_bp_distance === 'number' && Number.isFinite(partition.mean_bp_distance)) {
            ensembleDiversity = partition.mean_bp_distance;
        }
    }

    return {
        mfeEnergy,
        ensembleEnergy,
        mfeFrequencyPct,
        ensembleDiversity,
        pairedBasesCount,
        totalLength,
        pairedBasesPct,
        basePairsCount: Math.floor(pairedBasesCount / 2),
    };
}

export function extractRnaPredictedStems(result: RnaStructureResult, minStemLength = 3): RnaPredictedStem[] {
    const dotBracket = result.mfe?.dot_bracket ?? '';
    if (!dotBracket) return [];

    const stacks = new Map<string, number[]>();
    const pairs: Array<{ i: number; j: number }> = [];
    for (let index = 0; index < dotBracket.length; index += 1) {
        const ch = dotBracket[index];
        if (RNA_OPEN_TO_CLOSE[ch]) {
            const stack = stacks.get(ch) ?? [];
            stack.push(index);
            stacks.set(ch, stack);
            continue;
        }
        const opener = RNA_CLOSE_TO_OPEN[ch];
        if (!opener) continue;
        const stack = stacks.get(opener);
        const partner = stack?.pop();
        if (partner !== undefined) {
            pairs.push({ i: partner, j: index });
        }
    }
    if (pairs.length === 0) return [];
    pairs.sort((a, b) => a.i - b.i || a.j - b.j);

    const probMap = new Map<string, number>();
    const partitionPairs = ((result.partition as ExtendedRnaPartition | null | undefined)?.pairs ?? []) as RnaPairProbability[];
    const allProbEntries = [...(result.pair_probabilities ?? []), ...partitionPairs];
    for (const pair of allProbEntries) {
        if (typeof pair.probability !== 'number' || !Number.isFinite(pair.probability)) continue;
        const lo = Math.min(pair.i, pair.j);
        const hi = Math.max(pair.i, pair.j);
        probMap.set(`${lo}:${hi}`, pair.probability);
    }

    const runs: Array<Array<{ i: number; j: number }>> = [];
    let currentRun: Array<{ i: number; j: number }> = [pairs[0]];
    for (let idx = 1; idx < pairs.length; idx += 1) {
        const prev = currentRun[currentRun.length - 1];
        const next = pairs[idx];
        if (next.i === prev.i + 1 && next.j === prev.j - 1) {
            currentRun.push(next);
        } else {
            runs.push(currentRun);
            currentRun = [next];
        }
    }
    runs.push(currentRun);

    const stems: RnaPredictedStem[] = [];
    for (const run of runs) {
        if (run.length < minStemLength) continue;
        const outer = run[0];
        const inner = run[run.length - 1];
        const enclosed = dotBracket.slice(inner.i + 1, inner.j);
        const isHairpin = enclosed.length > 0 && /^\.+$/.test(enclosed);

        const matchedProbs: number[] = [];
        for (const pair of run) {
            const p = probMap.get(`${pair.i}:${pair.j}`);
            if (p !== undefined) {
                matchedProbs.push(p);
            }
        }
        const meanProbability = matchedProbs.length > 0
            ? matchedProbs.reduce((sum, v) => sum + v, 0) / matchedProbs.length
            : null;

        stems.push({
            id: `${outer.i + 1}-${outer.j + 1}`,
            start1: outer.i + 1,
            end1: outer.j + 1,
            leftStart1: outer.i + 1,
            leftEnd1: inner.i + 1,
            rightStart1: inner.j + 1,
            rightEnd1: outer.j + 1,
            lengthBp: run.length,
            meanProbability,
            motifKind: isHairpin ? 'hairpin' : 'helix',
            loopLength: isHairpin ? enclosed.length : null,
        });
    }

    stems.sort((a, b) => (
        b.lengthBp - a.lengthBp
        || (b.meanProbability ?? -1) - (a.meanProbability ?? -1)
        || a.start1 - b.start1
    ));

    return stems;
}

function sanitizeExportFilename(name: string): string {
    const cleaned = name.trim().replace(/[^A-Za-z0-9._-]+/g, '_').replace(/^_+|_+$/g, '');
    return cleaned || 'rna_structure';
}

function triggerClientDownload(blob: Blob, filename: string): boolean {
    if (typeof document === 'undefined' || typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') {
        return false;
    }
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.click();
    if (typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(url);
    }
    return true;
}

export function buildRnaDotBracketContent(
    result: RnaStructureResult,
    displayMode: RnaStructureDisplayMode = 'mfe',
    fallbackName?: string,
): string {
    const headerName = (result.name || fallbackName || 'rna_structure').replace(/[\r\n]+/g, ' ').trim();
    const dotBracket = displayMode === 'centroid' && result.centroid?.dot_bracket
        ? result.centroid.dot_bracket
        : displayMode === 'mea' && result.mea?.dot_bracket
            ? result.mea.dot_bracket
            : result.mfe.dot_bracket;
    return `>${headerName}\n${result.sequence}\n${dotBracket}\n`;
}

export function exportRnaDotBracket(
    result: RnaStructureResult,
    displayMode: RnaStructureDisplayMode = 'mfe',
    fallbackName?: string,
): boolean {
    const headerName = result.name || fallbackName || 'rna_structure';
    const content = buildRnaDotBracketContent(result, displayMode, fallbackName);
    const blob = new Blob([content], { type: 'text/plain;charset=utf-8' });
    return triggerClientDownload(blob, `${sanitizeExportFilename(headerName)}.dbn`);
}

export function exportRnaStructureSvg(
    container: ParentNode | null,
    fallbackName?: string,
): boolean {
    const svg = container?.querySelector<SVGSVGElement>('.rna-structure-viewer svg')
        ?? container?.querySelector<SVGSVGElement>('svg')
        ?? (typeof document !== 'undefined'
            ? (document.querySelector<SVGSVGElement>('[data-popout-studio="rna"] .rna-structure-viewer svg')
                ?? document.querySelector<SVGSVGElement>('[data-popout-studio="rna"] svg'))
            : null);
    if (!svg) return false;

    const clone = svg.cloneNode(true) as SVGSVGElement;
    if (!clone.getAttribute('xmlns')) {
        clone.setAttribute('xmlns', 'http://www.w3.org/2000/svg');
    }
    if (!clone.getAttribute('xmlns:xlink')) {
        clone.setAttribute('xmlns:xlink', 'http://www.w3.org/1999/xlink');
    }
    const viewBox = clone.getAttribute('viewBox');
    if (viewBox) {
        const parts = viewBox.trim().split(/[\s,]+/).map(Number);
        if (parts.length === 4 && Number.isFinite(parts[2]) && Number.isFinite(parts[3])) {
            if (!clone.getAttribute('width')) clone.setAttribute('width', String(parts[2]));
            if (!clone.getAttribute('height')) clone.setAttribute('height', String(parts[3]));
        }
    }

    const serialized = typeof XMLSerializer !== 'undefined'
        ? new XMLSerializer().serializeToString(clone)
        : clone.outerHTML;
    const svgMarkup = `<?xml version="1.0" encoding="UTF-8"?>\n${serialized}\n`;
    const blob = new Blob([svgMarkup], { type: 'image/svg+xml;charset=utf-8' });
    return triggerClientDownload(blob, `${sanitizeExportFilename(fallbackName || 'rna_structure')}_arcs.svg`);
}

export function RnaThermodynamicKpiStrip({ result }: { result: RnaStructureResult }) {
    const metrics = useMemo(() => computeRnaThermodynamicMetrics(result), [result]);
    const hasPartition = Boolean(result.partition);

    return (
        <div
            data-rna-kpi-strip="true"
            className="grid grid-cols-2 @3xl:grid-cols-5 gap-2.5"
        >
            <div className="rounded-xl border border-slate-700/90 bg-slate-900/75 px-3 py-2.5">
                <div className="text-[10px] font-semibold uppercase tracking-[0.08em] text-slate-400">
                    MFE (ΔG)
                </div>
                <div className="mt-1 font-mono text-sm font-bold text-emerald-300">
                    {metrics.mfeEnergy !== null ? `${metrics.mfeEnergy.toFixed(2)} kcal/mol` : '—'}
                </div>
                <div className="mt-0.5 text-[10px] text-slate-500">
                    {result.settings?.temperature_c != null ? `${result.settings.temperature_c.toFixed(1)}°C` : '37.0°C'}
                </div>
            </div>

            <div className="rounded-xl border border-slate-700/90 bg-slate-900/75 px-3 py-2.5">
                <div className="text-[10px] font-semibold uppercase tracking-[0.08em] text-slate-400">
                    Ensemble ΔG
                </div>
                <div className="mt-1 font-mono text-sm font-bold text-slate-100">
                    {hasPartition && metrics.ensembleEnergy !== null
                        ? `${metrics.ensembleEnergy.toFixed(2)} kcal/mol`
                        : '—'}
                </div>
                <div className="mt-0.5 text-[10px] text-slate-500">
                    {hasPartition ? 'Partition function' : 'Run partition'}
                </div>
            </div>

            <div className="rounded-xl border border-slate-700/90 bg-slate-900/75 px-3 py-2.5">
                <div className="text-[10px] font-semibold uppercase tracking-[0.08em] text-slate-400">
                    MFE Freq.
                </div>
                <div className="mt-1 font-mono text-sm font-bold text-cyan-300">
                    {hasPartition && metrics.mfeFrequencyPct !== null
                        ? `${metrics.mfeFrequencyPct < 1 && metrics.mfeFrequencyPct > 0
                            ? metrics.mfeFrequencyPct.toFixed(2)
                            : metrics.mfeFrequencyPct.toFixed(1)}%`
                        : '—'}
                </div>
                <div className="mt-0.5 text-[10px] text-slate-500">
                    {hasPartition ? 'Boltzmann weight' : 'Run partition'}
                </div>
            </div>

            <div className="rounded-xl border border-slate-700/90 bg-slate-900/75 px-3 py-2.5">
                <div className="text-[10px] font-semibold uppercase tracking-[0.08em] text-slate-400">
                    Diversity
                </div>
                <div className="mt-1 font-mono text-sm font-bold text-violet-200">
                    {hasPartition && metrics.ensembleDiversity !== null
                        ? metrics.ensembleDiversity.toFixed(2)
                        : '—'}
                </div>
                <div className="mt-0.5 text-[10px] text-slate-500">
                    {hasPartition ? 'Mean bp dist.' : 'Run partition'}
                </div>
            </div>

            <div className="col-span-2 @3xl:col-span-1 rounded-xl border border-slate-700/90 bg-slate-900/75 px-3 py-2.5">
                <div className="text-[10px] font-semibold uppercase tracking-[0.08em] text-slate-400">
                    Paired Bases
                </div>
                <div className="mt-1 font-mono text-sm font-bold text-amber-200">
                    {metrics.pairedBasesPct.toFixed(1)}%
                </div>
                <div className="mt-0.5 text-[10px] text-slate-500">
                    {metrics.pairedBasesCount}/{metrics.totalLength} nt · {metrics.basePairsCount} bp
                </div>
            </div>
        </div>
    );
}

export function RnaPredictedStemsCard({ result }: { result: RnaStructureResult }) {
    const stems = useMemo(() => extractRnaPredictedStems(result, 3), [result]);
    const topStems = stems.slice(0, 8);

    return (
        <section
            data-rna-stems-card="true"
            className="space-y-2.5 rounded-xl border border-slate-700 bg-slate-900/65 p-3 text-xs"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h5 className="font-semibold text-slate-100">Predicted Stems &amp; Motifs</h5>
                    <p className="text-[11px] text-slate-400">
                        Contiguous helical stems (≥3 consecutive base pairs) parsed from ViennaRNA MFE dot-bracket.
                    </p>
                </div>
                <span className="rounded-full border border-violet-500/40 bg-violet-950/50 px-2 py-0.5 font-mono text-[11px] text-violet-200">
                    {stems.length} {stems.length === 1 ? 'stem' : 'stems'}
                </span>
            </div>

            {topStems.length === 0 ? (
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-slate-400">
                    No contiguous helical stems (≥3 bp) detected in the current MFE structure.
                </div>
            ) : (
                <div className="grid gap-2 @2xl:grid-cols-2">
                    {topStems.map((stem, idx) => (
                        <div
                            key={stem.id}
                            data-rna-stem-id={stem.id}
                            className="flex items-center justify-between gap-2.5 rounded-lg border border-slate-800 bg-slate-950/80 px-3 py-2"
                        >
                            <div className="min-w-0">
                                <div className="flex flex-wrap items-center gap-1.5">
                                    <span className="font-semibold text-slate-100">
                                        Stem {idx + 1}
                                    </span>
                                    <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] text-slate-300">
                                        {stem.motifKind === 'hairpin'
                                            ? `Hairpin (${stem.loopLength} nt loop)`
                                            : 'Helix'}
                                    </span>
                                </div>
                                <div className="mt-0.5 font-mono text-[11px] text-slate-400">
                                    {stem.start1}..{stem.end1}
                                    <span className="ml-1.5 text-[10px] text-slate-500">
                                        (5&prime; {stem.leftStart1}–{stem.leftEnd1} / 3&prime; {stem.rightStart1}–{stem.rightEnd1})
                                    </span>
                                </div>
                            </div>
                            <div className="flex shrink-0 items-center gap-1.5 font-mono text-[11px]">
                                <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-semibold text-slate-200">
                                    {stem.lengthBp} bp
                                </span>
                                {stem.meanProbability !== null && (
                                    <span
                                        className={`rounded-full border px-2 py-0.5 font-semibold ${
                                            stem.meanProbability >= 0.85
                                                ? 'border-emerald-500/50 bg-emerald-950/50 text-emerald-300'
                                                : stem.meanProbability >= 0.5
                                                    ? 'border-cyan-500/50 bg-cyan-950/50 text-cyan-200'
                                                    : 'border-amber-500/50 bg-amber-950/50 text-amber-200'
                                        }`}
                                    >
                                        P={stem.meanProbability.toFixed(2)}
                                    </span>
                                )}
                            </div>
                        </div>
                    ))}
                </div>
            )}
        </section>
    );
}

type TrackKind = AnalysisTrack['kind'];

const TRACK_KIND_COLORS: Record<TrackKind, string> = {
    reactivity: '#67e8f9',
    coverage: '#f59e0b',
    mismatch: '#f87171',
    custom: '#a78bfa',
};

function coerceNumber(value: unknown): number | null {
    if (value == null || value === '') return null;
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric : null;
}

function parseTrackValues(
    rawText: string,
    sequenceLength: number,
): { values: Array<number | null>; sourceFormat: string } {
    const trimmed = rawText.trim();
    if (!trimmed) {
        throw new Error('Track input is empty');
    }

    if (trimmed.startsWith('[')) {
        const parsed = JSON.parse(trimmed);
        if (!Array.isArray(parsed)) {
            throw new Error('JSON input must be an array');
        }
        if (parsed.length !== sequenceLength) {
            throw new Error(`JSON array has ${parsed.length} values but the RNA is ${sequenceLength} nt long`);
        }
        return {
            values: parsed.map((value) => {
                if (value == null) return null;
                const numeric = coerceNumber(value);
                if (numeric == null) {
                    throw new Error('JSON array contains a non-numeric value');
                }
                return numeric;
            }),
            sourceFormat: 'json_array',
        };
    }

    const lines = trimmed
        .split(/\r?\n/)
        .map((line) => line.trim())
        .filter((line) => line && !line.startsWith('#'));
    if (lines.length === 0) {
        throw new Error('Track input does not contain any data rows');
    }

    const firstColumns = lines[0].split(/[\t,\s]+/).filter(Boolean);
    if (firstColumns.length >= 4) {
        const values = Array.from<number | null>({ length: sequenceLength }).fill(null);
        for (const line of lines) {
            const [chrom, startToken, endToken, valueToken] = line.split(/[\t,\s]+/).filter(Boolean);
            const start = coerceNumber(startToken);
            const end = coerceNumber(endToken);
            const value = coerceNumber(valueToken);
            if (start == null || end == null || value == null) {
                throw new Error(`Invalid bedGraph-style row: ${line}`);
            }
            const clampedStart = Math.max(0, Math.floor(start));
            const clampedEnd = Math.min(sequenceLength, Math.ceil(end));
            if (clampedEnd <= clampedStart) continue;
            void chrom;
            for (let index = clampedStart; index < clampedEnd; index += 1) {
                values[index] = value;
            }
        }
        return { values, sourceFormat: 'bedgraph' };
    }

    const rows = lines.map((line) => line.split(/[\t,\s]+/).filter(Boolean));
    const positions = rows.map((columns) => coerceNumber(columns[0]));
    const oneBased = positions.every((position) => position != null && position >= 1);
    const values = Array.from<number | null>({ length: sequenceLength }).fill(null);

    for (const columns of rows) {
        if (columns.length < 2) {
            throw new Error(`Expected "position value" rows, got: ${columns.join(' ')}`);
        }
        const rawPosition = coerceNumber(columns[0]);
        const numericValue = coerceNumber(columns[1]);
        if (rawPosition == null || numericValue == null) {
            throw new Error(`Invalid position/value row: ${columns.join(' ')}`);
        }
        const index = oneBased ? Math.floor(rawPosition) - 1 : Math.floor(rawPosition);
        if (index < 0 || index >= sequenceLength) {
            throw new Error(`Track position ${rawPosition} is outside the RNA length (${sequenceLength})`);
        }
        values[index] = numericValue;
    }

    return { values, sourceFormat: oneBased ? 'position_value_1based' : 'position_value_0based' };
}

export function RnaStructurePanel({
    sequenceData,
    structureResult,
    displayMode,
    onDisplayModeChange,
    onStructureResultChange,
    selectedTrackId,
    onSelectedTrackChange,
    onAnalysisTracksChange,
    hideSummaryCards = false,
}: RnaStructurePanelProps) {
    const optionsQuery = useQuery({
        queryKey: ['molbio-rna-structure-options'],
        queryFn: async () => (await fetchRnaStructureOptions()).data,
        staleTime: 300_000,
        refetchOnWindowFocus: false,
    });
    const options = optionsQuery.data ?? null;
    const [settings, setSettings] = useState<RnaStructureSettings | null>(null);
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [trackName, setTrackName] = useState('');
    const [trackKind, setTrackKind] = useState<TrackKind>('reactivity');
    const [trackDescription, setTrackDescription] = useState('');
    const [trackNormalization, setTrackNormalization] = useState('');
    const [trackSourceUrl, setTrackSourceUrl] = useState('');
    const [trackRawInput, setTrackRawInput] = useState('');
    const [useSelectedTrackForGuidance, setUseSelectedTrackForGuidance] = useState(false);

    const analysisTracks = useMemo(() => sequenceData.analysisTracks || [], [sequenceData.analysisTracks]);

    useEffect(() => {
        if (options?.defaults) {
            setSettings((current) => current ?? options.defaults);
        }
    }, [options?.defaults]);

    useEffect(() => {
        if (optionsQuery.error) {
            setError(optionsQuery.error instanceof Error ? optionsQuery.error.message : 'Failed to load RNA structure options');
        }
    }, [optionsQuery.error]);

    const analysisAbortRef = useRef<AbortController | null>(null);
    const analysisOwner = useInputOwnership([
        sequenceData.sequence,
        sequenceData.circular,
        sequenceData.name,
        settings,
        useSelectedTrackForGuidance,
        selectedTrackId,
    ]);
    useEffect(() => {
        setLoading(false);
        return () => {
            analysisAbortRef.current?.abort();
        };
    }, [analysisOwner.token]);

    useEffect(() => {
        if (selectedTrackId && analysisTracks.some((track) => track.id === selectedTrackId)) {
            return;
        }
        onSelectedTrackChange(analysisTracks[0]?.id || null);
    }, [analysisTracks, onSelectedTrackChange, selectedTrackId]);

    const selectedTrack = useMemo(
        () => analysisTracks.find((track) => track.id === selectedTrackId) || null,
        [analysisTracks, selectedTrackId],
    );

    const structureModes = useMemo(() => {
        const modes: Array<{ id: RnaStructureDisplayMode; label: string; available: boolean }> = [
            { id: 'mfe', label: 'MFE', available: Boolean(structureResult?.mfe) },
            { id: 'centroid', label: 'Centroid', available: Boolean(structureResult?.centroid) },
            { id: 'mea', label: 'MEA', available: Boolean(structureResult?.mea) },
            { id: 'probability', label: 'Probability', available: Boolean(structureResult?.partition && structureResult?.pair_probabilities.length) },
        ];
        return modes;
    }, [structureResult]);

    if (sequenceData.sequenceType !== 'rna') {
        return (
            <div className="p-3 text-sm text-slate-400">
                RNA secondary structure analysis is only available for RNA constructs.
            </div>
        );
    }

    const activeSettings = settings ?? options?.defaults ?? null;
    const limitText = options
        ? `Global fold ≤ ${options.limits.max_global_fold_length} nt, partition ≤ ${options.limits.max_partition_length} nt, bounded fold ≤ ${options.limits.max_bounded_fold_length} nt`
        : null;

    const handleSettingsChange = <K extends keyof RnaStructureSettings>(key: K, value: RnaStructureSettings[K]) => {
        setSettings((current) => ({
            ...(current ?? options?.defaults ?? {
                temperature_c: 37,
                no_lonely_pairs: false,
                dangles: 2,
                gamma: 1,
                probability_cutoff: 0.02,
                max_pairs: 800,
            }),
            [key]: value,
        }));
    };

    const runAnalysis = async (mode: 'fold' | 'partition' | 'mfe') => {
        if (!activeSettings) return;
        analysisAbortRef.current?.abort();
        const controller = new AbortController();
        analysisAbortRef.current = controller;
        setLoading(true);
        setError(null);

        const requestPayload = {
            name: sequenceData.name,
            sequence: sequenceData.sequence,
            is_circular: sequenceData.circular,
            settings: {
                ...activeSettings,
                circular: sequenceData.circular,
                shape_method: useSelectedTrackForGuidance && selectedTrack ? 'deigan' : null,
                shape_reactivities: useSelectedTrackForGuidance && selectedTrack ? selectedTrack.values : null,
            },
        };

        try {
            const response = mode === 'partition'
                ? await partitionRnaStructure(requestPayload)
                : await foldRnaStructure({
                    ...requestPayload,
                    include_partition: mode !== 'mfe',
                });
            if (controller.signal.aborted || !analysisOwner.isCurrent()) return;
            onStructureResultChange(response.data);
            if (mode === 'partition' || mode === 'fold') {
                onDisplayModeChange(response.data.partition ? 'probability' : 'mfe');
            } else {
                onDisplayModeChange('mfe');
            }
        } catch (analysisError) {
            if (controller.signal.aborted || !analysisOwner.isCurrent()) return;
            setError(
                analysisError instanceof Error
                    ? analysisError.message
                    : 'RNA structure analysis failed',
            );
        } finally {
            if (!controller.signal.aborted && analysisOwner.isCurrent()) {
                setLoading(false);
            }
        }
    };

    const handleImportTrack = () => {
        try {
            const { values, sourceFormat } = parseTrackValues(trackRawInput, sequenceData.sequence.length);
            let minVal: number | undefined;
            let maxVal: number | undefined;
            for (let i = 0; i < values.length; i += 1) {
                const value = values[i];
                if (typeof value === 'number' && Number.isFinite(value)) {
                    if (minVal === undefined || value < minVal) minVal = value;
                    if (maxVal === undefined || value > maxVal) maxVal = value;
                }
            }
            const nextTrack: AnalysisTrack = {
                id: `track_${Date.now().toString(36)}`,
                name: trackName.trim() || `${trackKind[0].toUpperCase()}${trackKind.slice(1)} track`,
                kind: trackKind,
                description: trackDescription.trim() || undefined,
                color: TRACK_KIND_COLORS[trackKind],
                sourceFormat,
                sourceName: trackName.trim() || undefined,
                sourceUrl: trackSourceUrl.trim() || undefined,
                normalization: trackNormalization.trim() || undefined,
                values,
                minValue: minVal,
                maxValue: maxVal,
                createdAt: new Date().toISOString(),
            };
            const updatedTracks = [...analysisTracks, nextTrack];
            onAnalysisTracksChange(updatedTracks);
            onSelectedTrackChange(nextTrack.id);
            setTrackRawInput('');
            setTrackDescription('');
            setTrackNormalization('');
            setTrackSourceUrl('');
            if (!trackName.trim()) {
                setTrackName('');
            }
        } catch (trackError) {
            setError(trackError instanceof Error ? trackError.message : 'Failed to import evidence track');
        }
    };

    const removeTrack = (trackId: string) => {
        const updatedTracks = analysisTracks.filter((track) => track.id !== trackId);
        onAnalysisTracksChange(updatedTracks);
        if (selectedTrackId === trackId) {
            onSelectedTrackChange(updatedTracks[0]?.id || null);
        }
    };

    return (
        <div className="space-y-4 p-3 text-sm">
            <div>
                <h4 className="font-semibold text-slate-200">RNA Structure</h4>
                <p className="mt-1 text-xs leading-5 text-slate-500">
                    ViennaRNA-backed folding, partition analysis, and aligned evidence tracks on the same RNA record.
                </p>
                {limitText && (
                    <p className="mt-1 text-[11px] leading-5 text-slate-500">{limitText}</p>
                )}
            </div>

            <div className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/60 p-3">
                <div className="grid grid-cols-2 gap-2">
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Temp °C</span>
                        <input
                            type="number"
                            value={activeSettings?.temperature_c ?? 37}
                            onChange={(event) => handleSettingsChange('temperature_c', Number(event.target.value))}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                        />
                    </label>
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Dangles</span>
                        <select
                            value={activeSettings?.dangles ?? 2}
                            onChange={(event) => handleSettingsChange('dangles', Number(event.target.value))}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                        >
                            <option value={0}>0</option>
                            <option value={1}>1</option>
                            <option value={2}>2</option>
                            <option value={3}>3</option>
                        </select>
                    </label>
                </div>
                <div className="grid grid-cols-1 gap-2">
                    <button
                        onClick={() => void runAnalysis('fold')}
                        disabled={loading || !activeSettings}
                        className="rounded-lg bg-violet-600 px-3 py-2 font-medium text-white transition-colors hover:bg-violet-500 disabled:opacity-50"
                    >
                        {loading ? 'Running…' : 'Fold + Partition'}
                    </button>
                    <div className="grid grid-cols-2 gap-2">
                        <button
                            onClick={() => void runAnalysis('mfe')}
                            disabled={loading || !activeSettings}
                            className="rounded-lg bg-slate-700 px-3 py-2 text-xs font-medium text-slate-200 transition-colors hover:bg-slate-600 disabled:opacity-50"
                        >
                            MFE Only
                        </button>
                        <button
                            onClick={() => void runAnalysis('partition')}
                            disabled={loading || !activeSettings}
                            className="rounded-lg bg-slate-700 px-3 py-2 text-xs font-medium text-slate-200 transition-colors hover:bg-slate-600 disabled:opacity-50"
                        >
                            Partition Refresh
                        </button>
                    </div>
                </div>
                <details className="rounded-lg border border-slate-700/80 bg-slate-950/40 px-2.5 py-2">
                    <summary className="cursor-pointer text-xs font-medium text-slate-300">Advanced folding &amp; constraints</summary>
                    <div className="mt-2.5 space-y-2">
                        <div className="grid grid-cols-2 gap-2">
                            <label className="space-y-1">
                                <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Pair cutoff</span>
                                <input
                                    type="number"
                                    min="0.001"
                                    max="0.99"
                                    step="0.005"
                                    value={activeSettings?.probability_cutoff ?? 0.02}
                                    onChange={(event) => handleSettingsChange('probability_cutoff', Number(event.target.value))}
                                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                                />
                            </label>
                            <label className="space-y-1">
                                <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Max pairs</span>
                                <input
                                    type="number"
                                    min="10"
                                    max="5000"
                                    step="10"
                                    value={activeSettings?.max_pairs ?? 800}
                                    onChange={(event) => handleSettingsChange('max_pairs', Number(event.target.value))}
                                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                                />
                            </label>
                            <label className="space-y-1">
                                <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Gamma</span>
                                <input
                                    type="number"
                                    min="0.1"
                                    max="10"
                                    step="0.1"
                                    value={activeSettings?.gamma ?? 1}
                                    onChange={(event) => handleSettingsChange('gamma', Number(event.target.value))}
                                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                                />
                            </label>
                            <label className="space-y-1">
                                <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Max bp span</span>
                                <input
                                    type="number"
                                    min="2"
                                    max={options?.limits.max_bp_span ?? 1000}
                                    step="1"
                                    value={activeSettings?.max_bp_span ?? ''}
                                    onChange={(event) => handleSettingsChange('max_bp_span', event.target.value ? Number(event.target.value) : null)}
                                    placeholder="unbounded"
                                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                                />
                            </label>
                            <label className="space-y-1">
                                <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">SHAPE slope</span>
                                <input
                                    type="number"
                                    step="0.1"
                                    value={activeSettings?.shape_slope ?? 1.8}
                                    onChange={(event) => handleSettingsChange('shape_slope', Number(event.target.value))}
                                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                                />
                            </label>
                            <label className="space-y-1">
                                <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">SHAPE intercept</span>
                                <input
                                    type="number"
                                    step="0.1"
                                    value={activeSettings?.shape_intercept ?? -0.6}
                                    onChange={(event) => handleSettingsChange('shape_intercept', Number(event.target.value))}
                                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                                />
                            </label>
                        </div>
                        <label className="flex items-center gap-2 text-xs text-slate-400">
                            <input
                                type="checkbox"
                                checked={activeSettings?.no_lonely_pairs ?? false}
                                onChange={(event) => handleSettingsChange('no_lonely_pairs', event.target.checked)}
                                className="rounded border-slate-600 bg-slate-800"
                            />
                            Disallow lonely base pairs
                        </label>
                        <label className="flex items-center gap-2 text-xs text-slate-400">
                            <input
                                type="checkbox"
                                checked={useSelectedTrackForGuidance && Boolean(selectedTrack)}
                                onChange={(event) => setUseSelectedTrackForGuidance(event.target.checked)}
                                disabled={!selectedTrack}
                                className="rounded border-slate-600 bg-slate-800"
                            />
                            Use selected evidence track as SHAPE-like soft constraints
                            {selectedTrack ? ` (${selectedTrack.name})` : ' (select a track below first)'}
                        </label>
                        <label className="space-y-1 block">
                            <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Hard constraints</span>
                            <textarea
                                value={activeSettings?.hard_constraints ?? ''}
                                onChange={(event) => handleSettingsChange('hard_constraints', event.target.value || null)}
                                rows={3}
                                className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 font-mono text-xs"
                                placeholder="Optional pseudo dot-bracket constraint string matching RNA length"
                            />
                        </label>
                    </div>
                </details>
            </div>

            {structureResult && (
                <div className="space-y-2 rounded-xl border border-slate-700 bg-slate-900/60 p-3">
                    <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Display</div>
                    <div className="flex flex-wrap gap-1">
                        {structureModes.map((mode) => (
                            <button
                                key={mode.id}
                                onClick={() => mode.available && onDisplayModeChange(mode.id)}
                                disabled={!mode.available}
                                className={`rounded px-2.5 py-1 text-xs transition-colors ${displayMode === mode.id
                                    ? 'bg-cyan-600 text-white'
                                    : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                                    } disabled:opacity-40`}
                            >
                                {mode.label}
                            </button>
                        ))}
                    </div>
                    <div className="rounded-lg border border-slate-800 bg-slate-950/70 p-2 text-xs text-slate-400">
                        {structureResult.partition
                            ? `${structureResult.length} nt • ${structureResult.partition.pair_count} pair probabilities above p ≥ ${structureResult.partition.probability_cutoff}`
                            : `${structureResult.length} nt • MFE structure only`}
                    </div>
                </div>
            )}

            {structureResult && !hideSummaryCards && (
                <div className="@container space-y-3">
                    <RnaThermodynamicKpiStrip result={structureResult} />
                    <RnaPredictedStemsCard result={structureResult} />
                    <div className="flex flex-wrap gap-2">
                        <button
                            type="button"
                            onClick={() => exportRnaDotBracket(structureResult, displayMode, sequenceData.name)}
                            className="rounded-lg border border-slate-600 bg-slate-800 px-2.5 py-1.5 text-xs font-medium text-slate-100 transition-colors hover:bg-slate-700"
                        >
                            Export Dot-Bracket (.dbn)
                        </button>
                        <button
                            type="button"
                            onClick={() => exportRnaStructureSvg(null, sequenceData.name)}
                            className="rounded-lg border border-violet-500/50 bg-violet-950/60 px-2.5 py-1.5 text-xs font-medium text-violet-100 transition-colors hover:bg-violet-900/70"
                        >
                            Export SVG Arcs (.svg)
                        </button>
                    </div>
                </div>
            )}

            <div className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/60 p-3">
                <div>
                    <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Evidence Tracks</div>
                    <p className="mt-1 text-xs leading-5 text-slate-500">
                        Import JSON arrays, `position value`, or bedGraph-like tracks exported from probing or IGV-style workflows.
                    </p>
                </div>

                {analysisTracks.length > 0 && (
                    <div className="space-y-2">
                        <select
                            value={selectedTrackId ?? ''}
                            onChange={(event) => onSelectedTrackChange(event.target.value || null)}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                        >
                            <option value="">No evidence overlay</option>
                            {analysisTracks.map((track) => (
                                <option key={track.id} value={track.id}>
                                    {track.name} ({track.kind})
                                </option>
                            ))}
                        </select>
                        <div className="space-y-2">
                            {analysisTracks.map((track) => (
                                <div key={track.id} className="flex items-start justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/70 px-2 py-2">
                                    <div className="min-w-0">
                                        <div className="flex items-center gap-2">
                                            <span
                                                className="inline-block h-2.5 w-2.5 rounded-full"
                                                style={{ backgroundColor: track.color || TRACK_KIND_COLORS[track.kind] }}
                                            />
                                            <span className="truncate text-sm text-slate-200">{track.name}</span>
                                        </div>
                                        <div className="mt-1 text-[11px] text-slate-500">
                                            {track.kind} • {track.values.length} values
                                            {track.sourceFormat ? ` • ${track.sourceFormat}` : ''}
                                        </div>
                                    </div>
                                    <button
                                        onClick={() => removeTrack(track.id)}
                                        className="rounded px-2 py-1 text-[11px] text-red-300 transition-colors hover:bg-red-500/10"
                                    >
                                        Remove
                                    </button>
                                </div>
                            ))}
                        </div>
                    </div>
                )}

                <details className="rounded-lg border border-slate-700/80 bg-slate-950/40 px-2.5 py-2">
                    <summary className="cursor-pointer text-xs font-medium text-slate-300">Import evidence track</summary>
                    <div className="mt-2.5 space-y-2.5">
                <div className="grid grid-cols-2 gap-2">
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Track name</span>
                        <input
                            value={trackName}
                            onChange={(event) => setTrackName(event.target.value)}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                            placeholder="e.g. SHAPE reactivity"
                        />
                    </label>
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Kind</span>
                        <select
                            value={trackKind}
                            onChange={(event) => setTrackKind(event.target.value as TrackKind)}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                        >
                            <option value="reactivity">Reactivity</option>
                            <option value="coverage">Coverage</option>
                            <option value="mismatch">Mismatch</option>
                            <option value="custom">Custom</option>
                        </select>
                    </label>
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Normalization</span>
                        <input
                            value={trackNormalization}
                            onChange={(event) => setTrackNormalization(event.target.value)}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                            placeholder="e.g. SHAPE-MaP"
                        />
                    </label>
                    <label className="space-y-1">
                        <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Source URL</span>
                        <input
                            value={trackSourceUrl}
                            onChange={(event) => setTrackSourceUrl(event.target.value)}
                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                            placeholder="Optional provenance link"
                        />
                    </label>
                </div>
                <label className="space-y-1 block">
                    <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Description</span>
                    <input
                        value={trackDescription}
                        onChange={(event) => setTrackDescription(event.target.value)}
                        className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-sm"
                        placeholder="Brief track description"
                    />
                </label>
                <label className="space-y-1 block">
                    <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Track data</span>
                    <textarea
                        value={trackRawInput}
                        onChange={(event) => setTrackRawInput(event.target.value)}
                        rows={8}
                        className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 font-mono text-xs"
                        placeholder={'[0.12, 0.08, null, ...]\n# or\n1 0.51\n2 0.42\n# or\nrna 0 25 0.31'}
                    />
                </label>
                <button
                    onClick={handleImportTrack}
                    disabled={!trackRawInput.trim()}
                    className="w-full rounded-lg bg-cyan-600 px-3 py-2 font-medium text-white transition-colors hover:bg-cyan-500 disabled:opacity-50"
                >
                    Import Evidence Track
                </button>
                    </div>
                </details>
                {selectedTrack && selectedTrack.sourceUrl && (
                    <a
                        href={selectedTrack.sourceUrl}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex text-xs text-cyan-300 hover:text-cyan-200"
                    >
                        Open selected track source
                    </a>
                )}
            </div>

            {error && (
                <div className="rounded-lg border border-red-800 bg-red-950/40 px-3 py-2 text-xs text-red-200">
                    {error}
                </div>
            )}
        </div>
    );
}

export default RnaStructurePanel;
