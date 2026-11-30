import { useEffect, useMemo, useState, type JSX } from 'react';
import {
    findResidueBySeqIndex,
    formatResidueDisplay,
    type Chain,
    type Residue,
} from '../utils/pdbUtils';
import {
    STANDARD_AMINO_ACIDS,
    applyManualMutations,
    formatMutationLabel,
    generateAlanineScanLibrary,
    generateRandomLibrary,
    generateSsmLibrary,
    normalizeAminoAcids,
    parseMutationString,
    parseRegions,
    variantsToCsv,
    type MutationRegion,
    type SubstitutionStrategy,
    type VariantSequence,
} from '../utils/mutationUtils';

export interface StructureMutagenesisPanelProps {
    baseSequence: string;
    chainId: string;
    activeChain?: Chain | null;
    selectedPositions: ReadonlySet<number>;
    onSelectedPositionsChange: (next: Set<number>) => void;
    focusedResidue?: { seqIndex: number; aa: string; residue?: Residue } | null;
    onApplyVariantsToBatch: (variants: VariantSequence[], mode: 'replace' | 'append') => void;
    initialVariants?: VariantSequence[];
    defaultOpen?: boolean;
    disabled?: boolean;
}

type MutagenesisTab = 'manual' | 'ssm' | 'alanine' | 'random';

const TAB_DEFS: ReadonlyArray<{ id: MutagenesisTab; label: string }> = [
    { id: 'manual', label: 'Manual' },
    { id: 'ssm', label: 'SSM' },
    { id: 'alanine', label: 'Alanine Scan' },
    { id: 'random', label: 'Random Library' },
];

const inputClass =
    'bg-slate-900 border border-slate-600 text-slate-100 placeholder:text-slate-500 rounded px-2.5 py-1.5 text-xs focus:border-blue-500 focus:outline-none disabled:opacity-50';
const labelClass = 'flex flex-col gap-1 text-xs text-slate-300';
const primaryBtnClass =
    'inline-flex items-center justify-center rounded-md border border-blue-500/60 bg-blue-600/90 px-3 py-1.5 text-xs font-medium text-white hover:bg-blue-500 disabled:opacity-40 disabled:cursor-not-allowed transition-colors';
const secondaryBtnClass =
    'inline-flex items-center justify-center rounded-md border border-slate-600 bg-slate-800/80 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 hover:text-white disabled:opacity-40 disabled:cursor-not-allowed transition-colors';
const dangerBtnClass =
    'inline-flex items-center justify-center rounded-md border border-red-500/30 bg-red-500/10 px-2 py-1 text-xs font-medium text-red-300 hover:bg-red-500/20 disabled:opacity-40 disabled:cursor-not-allowed transition-colors';

function positionsToRegions(positions: number[]): MutationRegion[] {
    if (positions.length === 0) return [];
    const sorted = Array.from(new Set(positions)).sort((a, b) => a - b);
    const regions: MutationRegion[] = [];
    let start = sorted[0];
    let end = sorted[0];

    for (let i = 1; i < sorted.length; i += 1) {
        if (sorted[i] === end + 1) {
            end = sorted[i];
        } else {
            regions.push({ id: `target-${regions.length}`, start, end, enabled: true });
            start = sorted[i];
            end = sorted[i];
        }
    }
    regions.push({ id: `target-${regions.length}`, start, end, enabled: true });
    return regions;
}

function resolveCombinedTargets(
    seqLength: number,
    selectedPositions: ReadonlySet<number>,
    regionInput: string,
    chain?: Chain,
): { positions: number[]; regions: MutationRegion[]; invalidRegion: boolean } {
    const unique = new Set<number>();
    for (const raw of selectedPositions) {
        const pos = Math.trunc(raw);
        if (Number.isInteger(pos) && pos >= 1 && pos <= seqLength) {
            unique.add(pos);
        }
    }

    const trimmed = regionInput.trim();
    let invalidRegion = false;
    if (trimmed.length > 0) {
        const parsed = parseRegions(trimmed, chain);
        if (parsed.length === 0) {
            invalidRegion = true;
        } else {
            for (const region of parsed) {
                const lo = Math.max(1, Math.min(region.start, region.end));
                const hi = Math.min(seqLength, Math.max(region.start, region.end));
                for (let pos = lo; pos <= hi; pos += 1) {
                    unique.add(pos);
                }
            }
        }
    }

    const positions = Array.from(unique).sort((a, b) => a - b);
    return {
        positions,
        regions: positionsToRegions(positions),
        invalidRegion,
    };
}

function formatPositionTag(seqIndex: number, baseSequence: string, chain?: Chain): string {
    const aa = baseSequence[seqIndex - 1] ?? '';
    if (chain) {
        const residue = findResidueBySeqIndex(chain, seqIndex);
        if (residue) {
            return `${residue.aa}${residue.resNum}${residue.iCode || ''}`;
        }
    }
    return `${aa}${seqIndex}`;
}

function triggerCsvDownload(csvText: string, filename: string): void {
    const blob = new Blob([csvText], { type: 'text/csv;charset=utf-8;' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = filename;
    anchor.style.display = 'none';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    if (typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(url);
    }
}

export function StructureMutagenesisPanel({
    baseSequence,
    chainId,
    activeChain,
    selectedPositions,
    onSelectedPositionsChange,
    focusedResidue,
    onApplyVariantsToBatch,
    initialVariants,
    defaultOpen = false,
    disabled = false,
}: StructureMutagenesisPanelProps): JSX.Element {
    const normalizedSequence = useMemo(() => baseSequence.trim().toUpperCase(), [baseSequence]);
    const resolvedChainId = chainId || activeChain?.id || 'A';
    const matchingChain = useMemo<Chain | undefined>(
        () => (
            activeChain && activeChain.sequence.toUpperCase() === normalizedSequence
                ? activeChain
                : undefined
        ),
        [activeChain, normalizedSequence],
    );

    const [isOpen, setIsOpen] = useState<boolean>(defaultOpen);
    const [activeTab, setActiveTab] = useState<MutagenesisTab>('manual');
    const [stagedVariants, setStagedVariants] = useState<VariantSequence[]>(() =>
        initialVariants ? initialVariants.slice() : [],
    );
    const [errorMessage, setErrorMessage] = useState<string | null>(null);
    const [statusNotice, setStatusNotice] = useState<string | null>(null);

    // Manual tab state
    const [quickPosInput, setQuickPosInput] = useState<string>(() =>
        focusedResidue ? String(focusedResidue.seqIndex) : normalizedSequence.length > 0 ? '1' : '',
    );
    const [quickToAa, setQuickToAa] = useState<string>('');
    const [manualSpecInput, setManualSpecInput] = useState<string>('');
    const [customVariantName, setCustomVariantName] = useState<string>('');

    // SSM tab state
    const [ssmRegionInput, setSsmRegionInput] = useState<string>('');
    const [ssmAllowedAAsInput, setSsmAllowedAAsInput] = useState<string>('');
    const [ssmBlockedAAsInput, setSsmBlockedAAsInput] = useState<string>('');

    // Alanine Scan tab state
    const [alaRegionInput, setAlaRegionInput] = useState<string>('');
    const [alaToGly, setAlaToGly] = useState<boolean>(false);

    // Random Library tab state
    const [randomRegionInput, setRandomRegionInput] = useState<string>('');
    const [randomVariantCount, setRandomVariantCount] = useState<string>('10');
    const [randomMinMutations, setRandomMinMutations] = useState<string>('1');
    const [randomMaxMutations, setRandomMaxMutations] = useState<string>('2');
    const [randomStrategy, setRandomStrategy] = useState<SubstitutionStrategy>('random');
    const [randomSeedInput, setRandomSeedInput] = useState<string>('');
    const [randomAllowedAAsInput, setRandomAllowedAAsInput] = useState<string>('');
    const [randomBlockedAAsInput, setRandomBlockedAAsInput] = useState<string>('');

    useEffect(() => {
        if (focusedResidue) {
            setQuickPosInput(String(focusedResidue.seqIndex));
            const wt = normalizedSequence[focusedResidue.seqIndex - 1] ?? focusedResidue.aa.toUpperCase();
            setQuickToAa((prev) => (prev && prev !== wt ? prev : ''));
            return;
        }
        setQuickPosInput((prev) => {
            if (!normalizedSequence.length) return '';
            const parsed = Number.parseInt(prev, 10);
            if (Number.isInteger(parsed) && parsed >= 1 && parsed <= normalizedSequence.length) {
                return prev;
            }
            return '1';
        });
    }, [focusedResidue, normalizedSequence]);

    const validSelectedPositions = useMemo(() => {
        const result: number[] = [];
        for (const raw of selectedPositions) {
            const pos = Math.trunc(raw);
            if (Number.isInteger(pos) && pos >= 1 && pos <= normalizedSequence.length) {
                result.push(pos);
            }
        }
        return result.sort((a, b) => a - b);
    }, [selectedPositions, normalizedSequence.length]);

    const quickSeqIndex = useMemo<number | null>(() => {
        const parsed = Number.parseInt(quickPosInput.trim(), 10);
        if (!Number.isInteger(parsed) || parsed < 1 || parsed > normalizedSequence.length) {
            return null;
        }
        return parsed;
    }, [quickPosInput, normalizedSequence.length]);

    const quickWtAa = quickSeqIndex !== null ? normalizedSequence[quickSeqIndex - 1] : '';
    const quickResidue = useMemo<Residue | undefined>(() => {
        if (quickSeqIndex === null) return undefined;
        if (focusedResidue && focusedResidue.seqIndex === quickSeqIndex && focusedResidue.residue) {
            return focusedResidue.residue;
        }
        return matchingChain ? findResidueBySeqIndex(matchingChain, quickSeqIndex) : undefined;
    }, [focusedResidue, matchingChain, quickSeqIndex]);

    const quickResidueLabel = useMemo(() => {
        if (quickSeqIndex === null || !quickWtAa) return 'No position selected';
        if (quickResidue) {
            return formatResidueDisplay({ ...quickResidue, seqIndex: quickSeqIndex }, { includeSeqIndex: true });
        }
        return `${quickWtAa}${quickSeqIndex}`;
    }, [quickResidue, quickSeqIndex, quickWtAa]);

    const ssmTarget = useMemo(
        () => resolveCombinedTargets(normalizedSequence.length, selectedPositions, ssmRegionInput, matchingChain),
        [normalizedSequence.length, selectedPositions, ssmRegionInput, matchingChain],
    );

    const ssmAllowedAAs = useMemo(() => normalizeAminoAcids(ssmAllowedAAsInput), [ssmAllowedAAsInput]);
    const ssmBlockedAAs = useMemo(() => normalizeAminoAcids(ssmBlockedAAsInput), [ssmBlockedAAsInput]);

    const ssmPreviewCount = useMemo(() => {
        if (!normalizedSequence || ssmTarget.positions.length === 0) return 0;
        if (ssmAllowedAAsInput.trim().length > 0 && ssmAllowedAAs.length === 0) return 0;
        let alphabet = ssmAllowedAAs.length > 0 ? ssmAllowedAAs.slice() : STANDARD_AMINO_ACIDS.slice();
        if (ssmBlockedAAs.length > 0) {
            alphabet = alphabet.filter((aa) => !ssmBlockedAAs.includes(aa));
        }
        let total = 0;
        for (const pos of ssmTarget.positions) {
            const wt = normalizedSequence[pos - 1];
            for (const aa of alphabet) {
                if (aa !== wt) total += 1;
            }
        }
        return total;
    }, [normalizedSequence, ssmTarget.positions, ssmAllowedAAsInput, ssmAllowedAAs, ssmBlockedAAs]);

    const alaTarget = useMemo(
        () => resolveCombinedTargets(normalizedSequence.length, selectedPositions, alaRegionInput, matchingChain),
        [normalizedSequence.length, selectedPositions, alaRegionInput, matchingChain],
    );

    const alaUseFullSequence = selectedPositions.size === 0 && alaRegionInput.trim().length === 0;

    const alaPreviewCount = useMemo(() => {
        if (!normalizedSequence) return 0;
        if (alaTarget.invalidRegion && alaTarget.positions.length === 0) return 0;
        const targetPositions = alaUseFullSequence
            ? Array.from({ length: normalizedSequence.length }, (_, idx) => idx + 1)
            : alaTarget.positions;
        let count = 0;
        for (const pos of targetPositions) {
            const wt = normalizedSequence[pos - 1];
            if (wt !== 'A' || alaToGly) count += 1;
        }
        return count;
    }, [normalizedSequence, alaTarget, alaUseFullSequence, alaToGly]);

    const randomTarget = useMemo(
        () => resolveCombinedTargets(normalizedSequence.length, selectedPositions, randomRegionInput, matchingChain),
        [normalizedSequence.length, selectedPositions, randomRegionInput, matchingChain],
    );

    const switchTab = (tab: MutagenesisTab) => {
        setActiveTab(tab);
        setErrorMessage(null);
        setStatusNotice(null);
    };

    const buildQuickPointToken = (): { token?: string; error?: string } => {
        if (!normalizedSequence) {
            return { error: 'Enter or load a base sequence before adding mutations.' };
        }
        if (quickSeqIndex === null || !quickWtAa) {
            return { error: `Choose a valid residue position between 1 and ${normalizedSequence.length}.` };
        }
        const targetAa = quickToAa.trim().toUpperCase();
        if (!targetAa || !STANDARD_AMINO_ACIDS.includes(targetAa)) {
            return { error: 'Select a target substitution amino acid.' };
        }
        if (targetAa === quickWtAa) {
            return { error: `No-op mutation: position ${quickResidueLabel} is already ${quickWtAa}.` };
        }
        const posToken = matchingChain && quickResidue
            ? `${quickResidue.resNum}${quickResidue.iCode || ''}`
            : String(quickSeqIndex);
        return { token: `${quickWtAa}${posToken}${targetAa}` };
    };

    const handleAppendQuickMutation = () => {
        setErrorMessage(null);
        setStatusNotice(null);
        const built = buildQuickPointToken();
        if (built.error || !built.token) {
            setErrorMessage(built.error ?? 'Invalid point mutation.');
            return;
        }
        setManualSpecInput((prev) => (prev.trim() ? `${prev.trim()}, ${built.token}` : built.token!));
    };

    const handleAddQuickPointVariant = () => {
        setErrorMessage(null);
        setStatusNotice(null);
        const built = buildQuickPointToken();
        if (built.error || !built.token) {
            setErrorMessage(built.error ?? 'Invalid point mutation.');
            return;
        }
        const parsed = parseMutationString(built.token, normalizedSequence, matchingChain);
        if (parsed.errors.length > 0 || parsed.mutations.length === 0) {
            setErrorMessage(parsed.errors.join(' ') || 'Unable to parse point mutation.');
            return;
        }
        const variant = applyManualMutations(
            normalizedSequence,
            parsed.mutations,
            customVariantName.trim() || undefined,
        );
        setStagedVariants((prev) => [...prev, variant]);
        setCustomVariantName('');
        setStatusNotice(`Staged manual variant ${variant.name}.`);
    };

    const handleAddManualSpecVariant = () => {
        setErrorMessage(null);
        setStatusNotice(null);
        if (!normalizedSequence) {
            setErrorMessage('Enter or load a base sequence before adding mutations.');
            return;
        }
        if (!manualSpecInput.trim()) {
            setErrorMessage('Enter at least one mutation specification (e.g. A42V, G105D).');
            return;
        }
        const parsed = parseMutationString(manualSpecInput, normalizedSequence, matchingChain);
        if (parsed.errors.length > 0) {
            setErrorMessage(parsed.errors.join(' '));
            return;
        }
        if (parsed.mutations.length === 0) {
            setErrorMessage('No valid mutations were parsed from the specification.');
            return;
        }
        const variant = applyManualMutations(
            normalizedSequence,
            parsed.mutations,
            customVariantName.trim() || undefined,
        );
        setStagedVariants((prev) => [...prev, variant]);
        setManualSpecInput('');
        setCustomVariantName('');
        setStatusNotice(`Staged manual variant ${variant.name}.`);
    };

    const handleGenerateSsm = () => {
        setErrorMessage(null);
        setStatusNotice(null);
        if (!normalizedSequence) {
            setErrorMessage('Enter or load a base sequence before generating an SSM library.');
            return;
        }
        if (ssmTarget.invalidRegion && ssmTarget.positions.length === 0) {
            setErrorMessage('No valid residues matched the SSM region specification.');
            return;
        }
        if (ssmTarget.positions.length === 0) {
            setErrorMessage('Select at least one residue on the strip or enter a target region for SSM.');
            return;
        }
        if (ssmAllowedAAsInput.trim().length > 0 && ssmAllowedAAs.length === 0) {
            setErrorMessage('Allowed amino acids filter contains no valid standard amino acids.');
            return;
        }
        const variants = generateSsmLibrary(normalizedSequence, ssmTarget.positions, {
            allowedAAs: ssmAllowedAAs.length > 0 ? ssmAllowedAAs : undefined,
            blockedAAs: ssmBlockedAAs.length > 0 ? ssmBlockedAAs : undefined,
        });
        if (variants.length === 0) {
            setErrorMessage('No SSM variants were produced after applying the amino acid filters.');
            return;
        }
        setStagedVariants(variants);
        setStatusNotice(`Staged ${variants.length} SSM variants across ${ssmTarget.positions.length} position${ssmTarget.positions.length === 1 ? '' : 's'}.`);
    };

    const handleGenerateAlanineScan = () => {
        setErrorMessage(null);
        setStatusNotice(null);
        if (!normalizedSequence) {
            setErrorMessage('Enter or load a base sequence before running Alanine Scan.');
            return;
        }
        if (alaTarget.invalidRegion && alaTarget.positions.length === 0) {
            setErrorMessage('No valid residues matched the Alanine Scan region specification.');
            return;
        }
        const regionsArg = alaUseFullSequence ? undefined : alaTarget.positions;
        const variants = generateAlanineScanLibrary(normalizedSequence, regionsArg, {
            alanineFallback: alaToGly ? 'G' : undefined,
        });
        if (variants.length === 0) {
            setErrorMessage(
                alaToGly
                    ? 'No Alanine Scan variants were produced for the selected positions.'
                    : 'All targeted positions are already Alanine (A). Enable Alanine-to-Glycine substitution or pick other residues.',
            );
            return;
        }
        setStagedVariants(variants);
        setStatusNotice(`Staged ${variants.length} Alanine Scan variant${variants.length === 1 ? '' : 's'}.`);
    };

    const handleGenerateRandomLibrary = () => {
        setErrorMessage(null);
        setStatusNotice(null);
        if (!normalizedSequence) {
            setErrorMessage('Enter or load a base sequence before generating a random library.');
            return;
        }
        if (randomTarget.invalidRegion && randomTarget.positions.length === 0) {
            setErrorMessage('No valid residues matched the Random Library region specification.');
            return;
        }

        const count = Number.parseInt(randomVariantCount.trim(), 10);
        const minMuts = Number.parseInt(randomMinMutations.trim(), 10);
        const maxMuts = Number.parseInt(randomMaxMutations.trim(), 10);
        if (!Number.isInteger(count) || count < 1) {
            setErrorMessage('Variant count must be a positive integer.');
            return;
        }
        if (!Number.isInteger(minMuts) || minMuts < 1 || !Number.isInteger(maxMuts) || maxMuts < minMuts) {
            setErrorMessage('Min and max mutations per variant must be positive integers with min <= max.');
            return;
        }

        let seed: number | undefined;
        if (randomSeedInput.trim().length > 0) {
            const parsedSeed = Number(randomSeedInput.trim());
            if (!Number.isFinite(parsedSeed)) {
                setErrorMessage('Seed must be a valid finite number.');
                return;
            }
            seed = parsedSeed;
        }

        const allowedAAs = normalizeAminoAcids(randomAllowedAAsInput);
        const blockedAAs = normalizeAminoAcids(randomBlockedAAsInput);
        if (randomAllowedAAsInput.trim().length > 0 && allowedAAs.length === 0) {
            setErrorMessage('Allowed amino acids filter contains no valid standard amino acids.');
            return;
        }

        const useFullSequence = selectedPositions.size === 0 && randomRegionInput.trim().length === 0;
        const targetRegions: MutationRegion[] = useFullSequence
            ? [{ id: 'full', start: 1, end: normalizedSequence.length, enabled: true }]
            : randomTarget.regions;

        if (targetRegions.length === 0) {
            setErrorMessage('No target positions available for random mutagenesis.');
            return;
        }

        const variants = generateRandomLibrary(
            normalizedSequence,
            targetRegions,
            randomStrategy,
            count,
            [minMuts, maxMuts],
            {
                seed,
                allowedAAs: allowedAAs.length > 0 ? allowedAAs : undefined,
                customAA: randomStrategy === 'custom' && allowedAAs.length > 0 ? allowedAAs : undefined,
                blockedAAs: blockedAAs.length > 0 ? blockedAAs : undefined,
            },
        );

        if (variants.length === 0) {
            setErrorMessage('No unique random variants could be generated with the current constraints.');
            return;
        }

        setStagedVariants(variants);
        if (variants.length < count) {
            setStatusNotice(
                `Generated ${variants.length} of ${count} requested unique variants (fewer unique variants exist within the selected search space).`,
            );
        } else {
            setStatusNotice(`Staged ${variants.length} unique random library variants.`);
        }
    };

    const handleRemoveVariant = (indexToRemove: number) => {
        setStagedVariants((prev) => prev.filter((_, idx) => idx !== indexToRemove));
    };

    const handleClearVariants = () => {
        setStagedVariants([]);
        setStatusNotice(null);
    };

    const handleExportCsv = () => {
        if (stagedVariants.length === 0) return;
        const csv = variantsToCsv(stagedVariants);
        const safeChain = resolvedChainId.replace(/[^A-Za-z0-9_-]/g, '_') || 'chain';
        triggerCsvDownload(csv, `${safeChain}_mutagenesis_variants.csv`);
    };

    const handleSyncRegionToSelection = (positions: number[]) => {
        if (disabled || positions.length === 0) return;
        onSelectedPositionsChange(new Set<number>(positions));
    };

    const sequenceEmpty = normalizedSequence.length === 0;

    return (
        <details
            open={isOpen}
            onToggle={(event) => setIsOpen(event.currentTarget.open)}
            className="rounded-xl border border-slate-700 bg-slate-900/50 p-4 space-y-3 min-w-0"
            data-testid="structure-mutagenesis-panel"
        >
            <summary
                onClick={(event) => {
                    event.preventDefault();
                    setIsOpen((prev) => !prev);
                }}
                className="cursor-pointer select-none list-none flex flex-wrap items-center justify-between gap-2 text-sm font-semibold text-slate-200 hover:text-white"
            >
                <span className="inline-flex items-center gap-2">
                    <span className="text-xs text-slate-400" aria-hidden="true">
                        {isOpen ? '▾' : '▸'}
                    </span>
                    <span>Mutagenesis &amp; Variant Library</span>
                </span>
                <span className="flex flex-wrap items-center gap-1.5 text-[11px] font-medium">
                    <span className="rounded-full border border-slate-600 bg-slate-800 px-2 py-0.5 text-slate-200">
                        Chain {resolvedChainId}
                    </span>
                    <span className="rounded-full border border-blue-500/30 bg-blue-500/10 px-2 py-0.5 text-blue-200">
                        {validSelectedPositions.length} selected
                    </span>
                    <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-0.5 text-emerald-200">
                        {stagedVariants.length} staged
                    </span>
                </span>
            </summary>

            {isOpen && (
                <div className="space-y-3 pt-1">
                    {/* Active selection summary bar */}
                    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-700/70 bg-slate-950/40 px-3 py-2 text-xs">
                        <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                            <span className="text-slate-400">Selected positions:</span>
                            {validSelectedPositions.length === 0 ? (
                                <span className="text-slate-500">None</span>
                            ) : (
                                <span className="font-mono text-slate-200 truncate max-w-full">
                                    {validSelectedPositions
                                        .slice(0, 12)
                                        .map((pos) => formatPositionTag(pos, normalizedSequence, matchingChain))
                                        .join(', ')}
                                    {validSelectedPositions.length > 12
                                        ? ` (+${validSelectedPositions.length - 12} more)`
                                        : ''}
                                </span>
                            )}
                        </div>
                        <button
                            type="button"
                            onClick={() => onSelectedPositionsChange(new Set<number>())}
                            disabled={disabled || validSelectedPositions.length === 0}
                            className="inline-flex items-center rounded border border-slate-600 bg-slate-800/80 px-2 py-0.5 text-[11px] font-medium text-slate-300 hover:bg-slate-700 hover:text-white disabled:opacity-40 disabled:cursor-not-allowed transition-colors"
                        >
                            Clear selected
                        </button>
                    </div>

                    {/* Mode tabs */}
                    <div
                        className="flex flex-wrap gap-1.5"
                        role="tablist"
                        aria-label="Mutagenesis modes"
                    >
                        {TAB_DEFS.map((tab) => {
                            const selected = activeTab === tab.id;
                            return (
                                <button
                                    key={tab.id}
                                    type="button"
                                    role="tab"
                                    aria-selected={selected}
                                    disabled={disabled}
                                    onClick={() => switchTab(tab.id)}
                                    className={`rounded-md border px-2.5 py-1 text-xs font-medium transition-colors disabled:opacity-50 ${
                                        selected
                                            ? 'bg-blue-600 border-blue-500 text-white'
                                            : 'bg-slate-800/80 border-slate-700 text-slate-300 hover:bg-slate-700 hover:text-white'
                                    }`}
                                >
                                    {tab.label}
                                </button>
                            );
                        })}
                    </div>

                    {errorMessage && (
                        <div
                            role="alert"
                            className="rounded-lg border border-red-500/40 bg-red-950/40 px-3 py-2 text-xs text-red-200"
                        >
                            {errorMessage}
                        </div>
                    )}

                    {statusNotice && (
                        <div
                            role="status"
                            className="rounded-lg border border-amber-500/40 bg-amber-950/30 px-3 py-2 text-xs text-amber-200"
                        >
                            {statusNotice}
                        </div>
                    )}

                    {/* Tab Panels */}
                    {activeTab === 'manual' && (
                        <div className="space-y-3 rounded-lg border border-slate-700/70 bg-slate-950/40 p-3">
                            {/* Quick point editor */}
                            <div className="space-y-2">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <span className="text-xs font-semibold text-slate-200">
                                        Quick Point Editor
                                    </span>
                                    <span
                                        className="font-mono text-[11px] text-blue-300"
                                        data-testid="quick-focused-residue"
                                    >
                                        {quickResidueLabel}
                                    </span>
                                </div>

                                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                                    <label className={labelClass}>
                                        Sequence Position (1-based)
                                        <input
                                            type="number"
                                            min={1}
                                            max={Math.max(1, normalizedSequence.length)}
                                            aria-label="Quick point position"
                                            className={inputClass}
                                            value={quickPosInput}
                                            disabled={disabled || sequenceEmpty}
                                            onChange={(e) => setQuickPosInput(e.target.value)}
                                        />
                                    </label>

                                    <label className={labelClass}>
                                        Substitute To
                                        <select
                                            aria-label="Quick point substitution AA"
                                            className={inputClass}
                                            value={quickToAa}
                                            disabled={disabled || sequenceEmpty}
                                            onChange={(e) => setQuickToAa(e.target.value)}
                                        >
                                            <option value="">Select AA…</option>
                                            {STANDARD_AMINO_ACIDS.map((aa) => (
                                                <option key={aa} value={aa} disabled={aa === quickWtAa}>
                                                    {aa}{aa === quickWtAa ? ' (WT)' : ''}
                                                </option>
                                            ))}
                                        </select>
                                    </label>
                                </div>

                                <div className="flex flex-wrap gap-1" aria-label="Amino acid substitution buttons">
                                    {STANDARD_AMINO_ACIDS.map((aa) => {
                                        const isWt = aa === quickWtAa;
                                        const isPicked = aa === quickToAa;
                                        return (
                                            <button
                                                key={aa}
                                                type="button"
                                                data-quick-aa={aa}
                                                aria-pressed={isPicked}
                                                disabled={disabled || sequenceEmpty || isWt}
                                                onClick={() => setQuickToAa(aa)}
                                                className={`w-7 h-6 rounded border font-mono text-[11px] font-semibold transition-colors disabled:opacity-35 disabled:cursor-not-allowed ${
                                                    isPicked
                                                        ? 'bg-blue-600 border-blue-400 text-white'
                                                        : 'bg-slate-800 border-slate-700 text-slate-200 hover:bg-slate-700'
                                                }`}
                                                title={isWt ? `${aa} (wild-type)` : `Substitute to ${aa}`}
                                            >
                                                {aa}
                                            </button>
                                        );
                                    })}
                                </div>

                                <div className="flex flex-wrap gap-2">
                                    <button
                                        type="button"
                                        onClick={handleAppendQuickMutation}
                                        disabled={disabled || sequenceEmpty}
                                        className={secondaryBtnClass}
                                    >
                                        Add Mutation to Spec
                                    </button>
                                    <button
                                        type="button"
                                        onClick={handleAddQuickPointVariant}
                                        disabled={disabled || sequenceEmpty}
                                        className={primaryBtnClass}
                                    >
                                        Stage Point Variant
                                    </button>
                                </div>
                            </div>

                            <div className="border-t border-slate-800 pt-3 space-y-2">
                                <span className="text-xs font-semibold text-slate-200 block">
                                    Multi-Mutation Specification
                                </span>
                                <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                                    <label className={labelClass}>
                                        Mutation Spec
                                        <input
                                            type="text"
                                            aria-label="Manual mutation specification"
                                            className={`${inputClass} font-mono`}
                                            placeholder={
                                                matchingChain
                                                    ? 'e.g. A42V, H:A100AG, del12'
                                                    : 'e.g. A42V, G105D, del12, ins15GG'
                                            }
                                            value={manualSpecInput}
                                            disabled={disabled || sequenceEmpty}
                                            onChange={(e) => setManualSpecInput(e.target.value)}
                                        />
                                    </label>

                                    <label className={labelClass}>
                                        Custom Variant Name (optional)
                                        <input
                                            type="text"
                                            aria-label="Custom variant name"
                                            className={inputClass}
                                            placeholder="Auto-named if blank"
                                            value={customVariantName}
                                            disabled={disabled || sequenceEmpty}
                                            onChange={(e) => setCustomVariantName(e.target.value)}
                                        />
                                    </label>
                                </div>

                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <span className="text-[11px] text-slate-400">
                                        {matchingChain
                                            ? `Author numbering active for Chain ${matchingChain.id} (supports offsets & insertion codes).`
                                            : 'Uses 1-based sequence numbering.'}
                                    </span>
                                    <button
                                        type="button"
                                        onClick={handleAddManualSpecVariant}
                                        disabled={disabled || sequenceEmpty}
                                        className={primaryBtnClass}
                                    >
                                        Add Variant
                                    </button>
                                </div>
                            </div>
                        </div>
                    )}

                    {activeTab === 'ssm' && (
                        <div className="space-y-2.5 rounded-lg border border-slate-700/70 bg-slate-950/40 p-3">
                            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                                <label className={labelClass}>
                                    Target Regions (optional)
                                    <input
                                        type="text"
                                        aria-label="SSM regions"
                                        className={`${inputClass} font-mono`}
                                        placeholder={matchingChain ? 'e.g. 100-101, 100A' : 'e.g. 10-15, 22'}
                                        value={ssmRegionInput}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setSsmRegionInput(e.target.value)}
                                    />
                                </label>
                                <label className={labelClass}>
                                    Allowed AAs (optional)
                                    <input
                                        type="text"
                                        aria-label="SSM allowed amino acids"
                                        className={`${inputClass} font-mono`}
                                        placeholder="e.g. AGVFYW"
                                        value={ssmAllowedAAsInput}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setSsmAllowedAAsInput(e.target.value)}
                                    />
                                </label>
                                <label className={labelClass}>
                                    Blocked AAs (optional)
                                    <input
                                        type="text"
                                        aria-label="SSM blocked amino acids"
                                        className={`${inputClass} font-mono`}
                                        placeholder="e.g. CP"
                                        value={ssmBlockedAAsInput}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setSsmBlockedAAsInput(e.target.value)}
                                    />
                                </label>
                            </div>

                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <span
                                    className="text-xs text-slate-300"
                                    data-testid="ssm-preview-count"
                                >
                                    {ssmTarget.positions.length} target position{ssmTarget.positions.length === 1 ? '' : 's'} ·{' '}
                                    <strong className="text-slate-100">{ssmPreviewCount}</strong> variants preview
                                </span>
                                <div className="flex flex-wrap gap-2">
                                    {ssmRegionInput.trim().length > 0 && ssmTarget.positions.length > 0 && (
                                        <button
                                            type="button"
                                            onClick={() => handleSyncRegionToSelection(ssmTarget.positions)}
                                            disabled={disabled}
                                            className={secondaryBtnClass}
                                        >
                                            Sync Regions to Selection
                                        </button>
                                    )}
                                    <button
                                        type="button"
                                        onClick={handleGenerateSsm}
                                        disabled={disabled || sequenceEmpty}
                                        className={primaryBtnClass}
                                    >
                                        Generate SSM Library
                                    </button>
                                </div>
                            </div>
                        </div>
                    )}

                    {activeTab === 'alanine' && (
                        <div className="space-y-2.5 rounded-lg border border-slate-700/70 bg-slate-950/40 p-3">
                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 items-end">
                                <label className={labelClass}>
                                    Target Regions (optional, blank = full sequence)
                                    <input
                                        type="text"
                                        aria-label="Alanine scan regions"
                                        className={`${inputClass} font-mono`}
                                        placeholder={matchingChain ? 'e.g. 100-105' : 'e.g. 1-20'}
                                        value={alaRegionInput}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setAlaRegionInput(e.target.value)}
                                    />
                                </label>

                                <label className="inline-flex items-center gap-2 text-xs text-slate-200 cursor-pointer pb-1.5">
                                    <input
                                        type="checkbox"
                                        aria-label="Mutate existing Alanine (A) to Glycine (G)"
                                        className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-900 text-blue-500 focus:ring-blue-500"
                                        checked={alaToGly}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setAlaToGly(e.target.checked)}
                                    />
                                    <span>Mutate existing Alanine (A) to Glycine (G)</span>
                                </label>
                            </div>

                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <span
                                    className="text-xs text-slate-300"
                                    data-testid="alanine-preview-count"
                                >
                                    {alaUseFullSequence
                                        ? `Full sequence (${normalizedSequence.length} residues)`
                                        : `${alaTarget.positions.length} target position${alaTarget.positions.length === 1 ? '' : 's'}`}
                                    {' '}· <strong className="text-slate-100">{alaPreviewCount}</strong> variants preview
                                </span>
                                <button
                                    type="button"
                                    onClick={handleGenerateAlanineScan}
                                    disabled={disabled || sequenceEmpty}
                                    className={primaryBtnClass}
                                >
                                    Generate Alanine Scan
                                </button>
                            </div>
                        </div>
                    )}

                    {activeTab === 'random' && (
                        <div className="space-y-2.5 rounded-lg border border-slate-700/70 bg-slate-950/40 p-3">
                            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                                <label className={labelClass}>
                                    Target Regions (optional)
                                    <input
                                        type="text"
                                        aria-label="Random library regions"
                                        className={`${inputClass} font-mono`}
                                        placeholder={matchingChain ? 'e.g. 100-105' : 'e.g. 1-20'}
                                        value={randomRegionInput}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setRandomRegionInput(e.target.value)}
                                    />
                                </label>

                                <label className={labelClass}>
                                    Variant Count
                                    <input
                                        type="number"
                                        min={1}
                                        aria-label="Variant count"
                                        className={inputClass}
                                        value={randomVariantCount}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setRandomVariantCount(e.target.value)}
                                    />
                                </label>

                                <label className={labelClass}>
                                    Strategy
                                    <select
                                        aria-label="Substitution strategy"
                                        className={inputClass}
                                        value={randomStrategy}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setRandomStrategy(e.target.value as SubstitutionStrategy)}
                                    >
                                        <option value="random">Random</option>
                                        <option value="conservative">Conservative</option>
                                        <option value="nonconservative">Non-conservative</option>
                                        <option value="custom">Custom</option>
                                    </select>
                                </label>
                            </div>

                            <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                                <label className={labelClass}>
                                    Min Mutations
                                    <input
                                        type="number"
                                        min={1}
                                        aria-label="Min mutations per variant"
                                        className={inputClass}
                                        value={randomMinMutations}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setRandomMinMutations(e.target.value)}
                                    />
                                </label>

                                <label className={labelClass}>
                                    Max Mutations
                                    <input
                                        type="number"
                                        min={1}
                                        aria-label="Max mutations per variant"
                                        className={inputClass}
                                        value={randomMaxMutations}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setRandomMaxMutations(e.target.value)}
                                    />
                                </label>

                                <label className={labelClass}>
                                    Seed (optional)
                                    <input
                                        type="text"
                                        aria-label="Deterministic seed"
                                        className={`${inputClass} font-mono`}
                                        placeholder="e.g. 42"
                                        value={randomSeedInput}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setRandomSeedInput(e.target.value)}
                                    />
                                </label>
                            </div>

                            <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                                <label className={labelClass}>
                                    Allowed AAs (optional)
                                    <input
                                        type="text"
                                        aria-label="Random library allowed amino acids"
                                        className={`${inputClass} font-mono`}
                                        placeholder="e.g. AGVFYW"
                                        value={randomAllowedAAsInput}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setRandomAllowedAAsInput(e.target.value)}
                                    />
                                </label>

                                <label className={labelClass}>
                                    Blocked AAs (optional)
                                    <input
                                        type="text"
                                        aria-label="Random library blocked amino acids"
                                        className={`${inputClass} font-mono`}
                                        placeholder="e.g. CP"
                                        value={randomBlockedAAsInput}
                                        disabled={disabled || sequenceEmpty}
                                        onChange={(e) => setRandomBlockedAAsInput(e.target.value)}
                                    />
                                </label>
                            </div>

                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <span className="text-xs text-slate-400">
                                    {selectedPositions.size === 0 && randomRegionInput.trim().length === 0
                                        ? `Targeting full sequence (${normalizedSequence.length} residues)`
                                        : `${randomTarget.positions.length} unique target position${randomTarget.positions.length === 1 ? '' : 's'}`}
                                </span>
                                <button
                                    type="button"
                                    onClick={handleGenerateRandomLibrary}
                                    disabled={disabled || sequenceEmpty}
                                    className={primaryBtnClass}
                                >
                                    Generate Random Library
                                </button>
                            </div>
                        </div>
                    )}

                    {/* Staged Variants Preview & Batch Actions */}
                    <div className="space-y-2.5 rounded-lg border border-slate-700/70 bg-slate-950/40 p-3">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex items-center gap-2">
                                <span className="text-xs font-semibold text-slate-200">
                                    Staged Variants
                                </span>
                                <span
                                    className="rounded-full border border-slate-600 bg-slate-800 px-2 py-0.5 text-[11px] font-medium text-slate-200"
                                    data-testid="staged-variants-count"
                                >
                                    {stagedVariants.length}
                                </span>
                            </div>
                            <div className="flex flex-wrap gap-1.5">
                                <button
                                    type="button"
                                    onClick={handleExportCsv}
                                    disabled={disabled || stagedVariants.length === 0}
                                    className={secondaryBtnClass}
                                >
                                    Export CSV
                                </button>
                                <button
                                    type="button"
                                    onClick={handleClearVariants}
                                    disabled={disabled || stagedVariants.length === 0}
                                    className={dangerBtnClass}
                                >
                                    Clear Variants
                                </button>
                            </div>
                        </div>

                        {stagedVariants.length === 0 ? (
                            <div className="rounded border border-slate-800 bg-slate-900/40 px-3 py-2 text-xs text-slate-500">
                                No variants staged yet. Build a manual variant or generate a library above.
                            </div>
                        ) : (
                            <ul
                                className="max-h-56 overflow-y-auto space-y-1.5 pr-1"
                                aria-label="Staged mutagenesis variants"
                            >
                                {stagedVariants.map((variant, idx) => {
                                    const mutationText = variant.mutations.length > 0
                                        ? variant.mutations.map(formatMutationLabel).join(', ')
                                        : 'wild_type';
                                    return (
                                        <li
                                            key={`${variant.name}-${idx}`}
                                            className="flex items-center justify-between gap-2 rounded-md border border-slate-800 bg-slate-900/70 px-2.5 py-1.5 text-xs"
                                        >
                                            <div className="min-w-0 flex-1 space-y-0.5">
                                                <div className="flex flex-wrap items-center gap-2">
                                                    <span className="font-medium text-slate-100 truncate">
                                                        {variant.name}
                                                    </span>
                                                    <span className="font-mono text-[11px] text-blue-300">
                                                        {mutationText}
                                                    </span>
                                                </div>
                                                <div
                                                    className="font-mono text-[11px] text-slate-400 truncate"
                                                    title={variant.sequence}
                                                >
                                                    {variant.sequence}
                                                </div>
                                            </div>
                                            <button
                                                type="button"
                                                aria-label={`Remove variant ${variant.name}`}
                                                disabled={disabled}
                                                onClick={() => handleRemoveVariant(idx)}
                                                className={dangerBtnClass}
                                            >
                                                Remove
                                            </button>
                                        </li>
                                    );
                                })}
                            </ul>
                        )}

                        <div className="flex flex-wrap gap-2 pt-1 border-t border-slate-800">
                            <button
                                type="button"
                                onClick={() => onApplyVariantsToBatch(stagedVariants, 'replace')}
                                disabled={disabled || stagedVariants.length === 0}
                                className={primaryBtnClass}
                            >
                                Replace Sequence Batch ({stagedVariants.length})
                            </button>
                            <button
                                type="button"
                                onClick={() => onApplyVariantsToBatch(stagedVariants, 'append')}
                                disabled={disabled || stagedVariants.length === 0}
                                className={secondaryBtnClass}
                            >
                                Append to Batch ({stagedVariants.length})
                            </button>
                        </div>
                    </div>
                </div>
            )}
        </details>
    );
}
