import { useEffect, useMemo, useRef, useState } from 'react';
import type { PrimerTmSettings } from '../../../lib/api';
import {
    designMolBioSdm,
    saveMolBioSdm,
    type SdmDesignResponse,
    type SdmEditKind,
    type SdmEditSpec,
    type SdmEditSummary,
    type SdmHostOrganism,
    type SdmSaveResponse,
    type SdmStrategy,
} from '../../../lib/api/molbioSdm';
import type { SdmStudioDraft } from '../studio/StudioSessionContext';
import type { Feature, HighlightedRegion, SelectionInfo, SequenceData } from '../types';
import { useInputOwnership } from './useInputOwnership';

const STANDARD_AA_CHOICES = [
    'A', 'C', 'D', 'E', 'F', 'G', 'H', 'I', 'K', 'L',
    'M', 'N', 'P', 'Q', 'R', 'S', 'T', 'V', 'W', 'Y', '*',
] as const;

const DEGENERATE_CODONS = ['NNK', 'NNS', 'NDT', 'DBK', 'VNK', 'NNN'] as const;

const CODON_TABLE: Record<string, string> = {
    TTT: 'F', TTC: 'F', TTA: 'L', TTG: 'L', CTT: 'L', CTC: 'L', CTA: 'L', CTG: 'L',
    ATT: 'I', ATC: 'I', ATA: 'I', ATG: 'M', GTT: 'V', GTC: 'V', GTA: 'V', GTG: 'V',
    TCT: 'S', TCC: 'S', TCA: 'S', TCG: 'S', CCT: 'P', CCC: 'P', CCA: 'P', CCG: 'P',
    ACT: 'T', ACC: 'T', ACA: 'T', ACG: 'T', GCT: 'A', GCC: 'A', GCA: 'A', GCG: 'A',
    TAT: 'Y', TAC: 'Y', TAA: '*', TAG: '*', CAT: 'H', CAC: 'H', CAA: 'Q', CAG: 'Q',
    AAT: 'N', AAC: 'N', AAA: 'K', AAG: 'K', GAT: 'D', GAC: 'D', GAA: 'E', GAG: 'E',
    TGT: 'C', TGC: 'C', TGA: '*', TGG: 'W', CGT: 'R', CGC: 'R', CGA: 'R', CGG: 'R',
    AGT: 'S', AGC: 'S', AGA: 'R', AGG: 'R', GGT: 'G', GGC: 'G', GGA: 'G', GGG: 'G',
};

const COMPLEMENT: Record<string, string> = { A: 'T', T: 'A', C: 'G', G: 'C' };

function revComp(seq: string): string {
    let out = '';
    for (let i = seq.length - 1; i >= 0; i -= 1) {
        const ch = seq[i].toUpperCase();
        out += COMPLEMENT[ch] ?? ch;
    }
    return out;
}

function errorMessage(error: unknown, fallback: string): string {
    const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
    if (typeof detail === 'string') return detail;
    if (detail && typeof detail === 'object' && 'message' in detail) {
        return String((detail as { message: unknown }).message);
    }
    return error instanceof Error ? error.message : fallback;
}

function formatDg(value: number | null | undefined): string {
    return typeof value === 'number' && Number.isFinite(value) ? `${value.toFixed(1)} kcal/mol` : '—';
}

const SDM_DIFF_FLANK_BP = 18;

interface SdmDiffColumn {
    wt: string;
    mut: string;
    kind: 'match' | 'context' | 'sub' | 'ins' | 'del';
}

interface SdmTranslationPillContext {
    cdsName: string | null;
    residueNum: number | null;
    wtAa: string | null;
    mutAa: string | null;
    wtCodon: string | null;
    mutCodon: string | null;
    impact: string | null;
    prevResidue: { num: number; aa: string; codon: string } | null;
    nextResidue: { num: number; aa: string; codon: string } | null;
}

interface SdmLocalDiffWindow {
    summary: SdmEditSummary;
    wtWindowStart1: number;
    wtWindowEnd1: number;
    leftEllipsis: boolean;
    rightEllipsis: boolean;
    columns: SdmDiffColumn[];
    translation: SdmTranslationPillContext | null;
}

function splitPrimerSegments(fullSequence: string, annealSequence?: string | null): { tail: string; anneal: string } {
    const full = (fullSequence || '').toUpperCase();
    const anneal = (annealSequence || '').toUpperCase();
    if (anneal && anneal.length < full.length && full.endsWith(anneal)) {
        return {
            tail: full.slice(0, full.length - anneal.length),
            anneal,
        };
    }
    return { tail: '', anneal: full };
}

function readCdsCodon(
    wtSeq: string,
    cds: Feature,
    codonIndex1Based: number,
): { num: number; aa: string; codon: string } | null {
    const cdsLen = cds.end - cds.start;
    const maxCodon = Math.floor(cdsLen / 3);
    if (codonIndex1Based < 1 || codonIndex1Based > maxCodon) return null;
    let start0: number;
    let codingCodon: string;
    if (cds.strand === -1) {
        start0 = cds.end - codonIndex1Based * 3;
        if (start0 < 0 || start0 + 3 > wtSeq.length) return null;
        codingCodon = revComp(wtSeq.slice(start0, start0 + 3));
    } else {
        start0 = cds.start + (codonIndex1Based - 1) * 3;
        if (start0 < 0 || start0 + 3 > wtSeq.length) return null;
        codingCodon = wtSeq.slice(start0, start0 + 3);
    }
    if (codingCodon.length !== 3) return null;
    return {
        num: codonIndex1Based,
        aa: CODON_TABLE[codingCodon] ?? 'X',
        codon: codingCodon,
    };
}

function buildTranslationPillContext(
    summary: SdmEditSummary,
    wtSeq: string,
    cdsFeatures: Feature[],
    queuedEdit: SdmEditSpec | undefined,
): SdmTranslationPillContext | null {
    const wtStart0 = Math.max(0, Math.min(wtSeq.length, summary.position_1based - 1));
    const wtEnd0 = summary.kind === 'insertion'
        ? wtStart0
        : Math.max(wtStart0, Math.min(wtSeq.length, summary.end_1based));

    const matchingCds = (summary.cds_feature_name
        ? cdsFeatures.find((f) => f.name === summary.cds_feature_name)
        : undefined)
        ?? (queuedEdit?.feature_name
            ? cdsFeatures.find((f) => f.name === queuedEdit.feature_name)
            : undefined)
        ?? cdsFeatures.find((f) => wtStart0 >= f.start && wtEnd0 <= f.end)
        ?? null;

    const rawMutAa = summary.mut_aa ?? (summary as { mutant_aa?: string | null }).mutant_aa ?? null;
    const rawWtAa = summary.wt_aa ?? null;

    let residueNum: number | null = queuedEdit?.codon_index_1based ?? null;
    if (residueNum == null && matchingCds) {
        if (matchingCds.strand === -1 && matchingCds.end >= wtEnd0 && wtStart0 >= matchingCds.start) {
            residueNum = Math.floor((matchingCds.end - wtEnd0) / 3) + 1;
        } else if (matchingCds.strand !== -1 && wtStart0 >= matchingCds.start && wtEnd0 <= matchingCds.end) {
            residueNum = Math.floor((wtStart0 - matchingCds.start) / 3) + 1;
        }
    }
    if (residueNum == null) {
        const labelMatch = summary.label.match(/^[A-Z*](\d+)/i);
        if (labelMatch) {
            residueNum = Number(labelMatch[1]);
        }
    }

    let wtCodon: string | null = null;
    let mutCodon: string | null = null;
    const wtBases = (summary.wt_bases || '').toUpperCase();
    const mutBases = (summary.mut_bases || '').toUpperCase();
    const isMinus = matchingCds?.strand === -1;

    if (wtBases.length === 3 && mutBases.length === 3) {
        wtCodon = isMinus ? revComp(wtBases) : wtBases;
        mutCodon = isMinus ? revComp(mutBases) : mutBases;
    } else if (
        matchingCds
        && residueNum != null
        && summary.kind === 'substitution'
        && wtBases.length === mutBases.length
        && mutBases.length > 0
        && mutBases.length <= 3
    ) {
        const codonStart0 = isMinus
            ? matchingCds.end - residueNum * 3
            : matchingCds.start + (residueNum - 1) * 3;
        if (codonStart0 >= 0 && codonStart0 + 3 <= wtSeq.length && wtStart0 >= codonStart0 && wtEnd0 <= codonStart0 + 3) {
            const topWt = wtSeq.slice(codonStart0, codonStart0 + 3);
            const relStart = wtStart0 - codonStart0;
            const topMut = `${topWt.slice(0, relStart)}${mutBases}${topWt.slice(relStart + mutBases.length)}`;
            wtCodon = isMinus ? revComp(topWt) : topWt;
            mutCodon = isMinus ? revComp(topMut) : topMut;
        }
    }

    const wtAa = rawWtAa ?? (wtCodon ? (CODON_TABLE[wtCodon] ?? null) : null);
    const mutAa = rawMutAa ?? (mutCodon ? (CODON_TABLE[mutCodon] ?? (summary.kind === 'degenerate_codon' ? 'X' : null)) : null);

    if (!wtAa && !mutAa && !(wtCodon && mutCodon)) {
        return null;
    }

    const prevResidue = matchingCds && residueNum != null ? readCdsCodon(wtSeq, matchingCds, residueNum - 1) : null;
    const nextResidue = matchingCds && residueNum != null ? readCdsCodon(wtSeq, matchingCds, residueNum + 1) : null;

    return {
        cdsName: matchingCds?.name ?? summary.cds_feature_name ?? null,
        residueNum,
        wtAa,
        mutAa,
        wtCodon,
        mutCodon,
        impact: summary.cds_impact ?? null,
        prevResidue,
        nextResidue,
    };
}

function buildSdmLocalDiffWindows(
    wtSequence: string,
    mutantSequence: string,
    editSummaries: SdmEditSummary[],
    cdsFeatures: Feature[],
    queuedEdits: SdmEditSpec[],
): SdmLocalDiffWindow[] {
    const wtSeq = wtSequence.toUpperCase();
    const mutSeq = mutantSequence.toUpperCase();

    return editSummaries.map((summary) => {
        const isWrappingDeletion = summary.kind === 'deletion' && summary.end_1based < summary.position_1based;
        const wtStart0 = Math.max(0, Math.min(wtSeq.length, summary.position_1based - 1));
        const wtEnd0 = summary.kind === 'insertion'
            ? wtStart0
            : Math.max(0, Math.min(wtSeq.length, summary.end_1based));

        let wtLeft: string;
        let wtCore: string;
        let wtRight: string;
        let mutLeft: string;
        let mutCore: string;
        let mutRight: string;
        let leftStart0: number;
        let rightEnd0: number;

        if (isWrappingDeletion) {
            leftStart0 = Math.max(0, wtStart0 - SDM_DIFF_FLANK_BP);
            rightEnd0 = Math.min(wtSeq.length, wtEnd0 + SDM_DIFF_FLANK_BP);
            wtLeft = wtSeq.slice(leftStart0, wtStart0);
            wtCore = summary.wt_bases ? summary.wt_bases.toUpperCase() : `${wtSeq.slice(wtStart0)}${wtSeq.slice(0, wtEnd0)}`;
            wtRight = wtSeq.slice(wtEnd0, rightEnd0);
            mutLeft = mutSeq.slice(Math.max(0, mutSeq.length - wtLeft.length));
            mutCore = '';
            mutRight = mutSeq.slice(0, Math.min(mutSeq.length, wtRight.length));
        } else {
            const safeWtEnd0 = Math.max(wtStart0, wtEnd0);
            leftStart0 = Math.max(0, wtStart0 - SDM_DIFF_FLANK_BP);
            rightEnd0 = Math.min(wtSeq.length, safeWtEnd0 + SDM_DIFF_FLANK_BP);
            wtLeft = wtSeq.slice(leftStart0, wtStart0);
            wtCore = summary.kind === 'insertion'
                ? ''
                : (summary.wt_bases ? summary.wt_bases.toUpperCase() : wtSeq.slice(wtStart0, safeWtEnd0));
            wtRight = wtSeq.slice(safeWtEnd0, rightEnd0);

            const deltaBefore = editSummaries.reduce((acc, other) => {
                if (other.index === summary.index) return acc;
                if (other.kind === 'deletion' && other.end_1based < other.position_1based) return acc;
                const isBefore = other.position_1based < summary.position_1based
                    || (other.position_1based === summary.position_1based && other.index < summary.index);
                if (!isBefore) return acc;
                const otherWtLen = other.kind === 'insertion' ? 0 : other.wt_bases.length;
                const otherMutLen = other.kind === 'deletion' ? 0 : other.mut_bases.length;
                return acc + (otherMutLen - otherWtLen);
            }, 0);

            mutCore = summary.kind === 'deletion' ? '' : (summary.mut_bases || '').toUpperCase();
            const mutStart0 = Math.max(0, Math.min(mutSeq.length, wtStart0 + deltaBefore));
            const mutEnd0 = Math.max(mutStart0, Math.min(mutSeq.length, mutStart0 + mutCore.length));
            const mutLeftStart0 = Math.max(0, mutStart0 - SDM_DIFF_FLANK_BP);
            const mutRightEnd0 = Math.min(mutSeq.length, mutEnd0 + SDM_DIFF_FLANK_BP);
            mutLeft = mutSeq.slice(mutLeftStart0, mutStart0);
            mutRight = mutSeq.slice(mutEnd0, mutRightEnd0);
            if (!mutCore && summary.kind !== 'deletion') {
                mutCore = mutSeq.slice(mutStart0, mutEnd0);
            }
        }

        const columns: SdmDiffColumn[] = [];

        // Align left flanks anchored at the edit boundary
        const leftLen = Math.max(wtLeft.length, mutLeft.length);
        const wtLeftPadded = wtLeft.padStart(leftLen, ' ');
        const mutLeftPadded = mutLeft.padStart(leftLen, ' ');
        for (let i = 0; i < leftLen; i += 1) {
            const wb = wtLeftPadded[i];
            const mb = mutLeftPadded[i];
            if (wb === ' ' && mb === ' ') continue;
            columns.push({
                wt: wb === ' ' ? '·' : wb,
                mut: mb === ' ' ? '·' : mb,
                kind: wb === mb ? 'match' : wb === ' ' ? 'ins' : mb === ' ' ? 'del' : 'sub',
            });
        }

        // Align edit core
        if (summary.kind === 'insertion') {
            for (let i = 0; i < mutCore.length; i += 1) {
                columns.push({ wt: '-', mut: mutCore[i], kind: 'ins' });
            }
        } else if (summary.kind === 'deletion') {
            for (let i = 0; i < wtCore.length; i += 1) {
                columns.push({ wt: wtCore[i], mut: '-', kind: 'del' });
            }
        } else {
            const coreLen = Math.max(wtCore.length, mutCore.length);
            for (let i = 0; i < coreLen; i += 1) {
                const wb = wtCore[i] ?? '-';
                const mb = mutCore[i] ?? '-';
                const kind: SdmDiffColumn['kind'] = wb === '-'
                    ? 'ins'
                    : mb === '-'
                        ? 'del'
                        : wb !== mb
                            ? 'sub'
                            : 'context';
                columns.push({ wt: wb, mut: mb, kind });
            }
        }

        // Align right flanks anchored at the edit boundary
        const rightLen = Math.max(wtRight.length, mutRight.length);
        for (let i = 0; i < rightLen; i += 1) {
            const wb = wtRight[i] ?? ' ';
            const mb = mutRight[i] ?? ' ';
            if (wb === ' ' && mb === ' ') continue;
            columns.push({
                wt: wb === ' ' ? '·' : wb,
                mut: mb === ' ' ? '·' : mb,
                kind: wb === mb ? 'match' : wb === ' ' ? 'ins' : mb === ' ' ? 'del' : 'sub',
            });
        }

        const translation = buildTranslationPillContext(
            summary,
            wtSeq,
            cdsFeatures,
            queuedEdits[summary.index],
        );

        return {
            summary,
            wtWindowStart1: leftStart0 + 1,
            wtWindowEnd1: rightEnd0,
            leftEllipsis: leftStart0 > 0,
            rightEllipsis: rightEnd0 < wtSeq.length,
            columns,
            translation,
        };
    });
}

export interface MutagenesisPanelProps {
    sequenceData: SequenceData;
    sequenceId: string | null;
    parentRevisionId?: string | null;
    selection?: SelectionInfo | null;
    readOnly?: boolean;
    tmSettings?: PrimerTmSettings | null;
    onHighlight?: (regions: HighlightedRegion[]) => void;
    onLoadProduct?: (sequenceData: SequenceData, savedSequenceId?: string | null) => void;
    initialDraft?: SdmStudioDraft | null;
    onDraftChange?: (draft: SdmStudioDraft) => void;
}

export function MutagenesisPanel({
    sequenceData,
    sequenceId,
    parentRevisionId = null,
    selection = null,
    readOnly = false,
    tmSettings = null,
    onHighlight,
    onLoadProduct,
    initialDraft = null,
    onDraftChange,
}: MutagenesisPanelProps) {
    const cdsFeatures = useMemo(
        () => (sequenceData.features ?? []).filter((f) => f.type?.toLowerCase() === 'cds' && f.end > f.start),
        [sequenceData.features],
    );

    const [strategy, setStrategy] = useState<SdmStrategy>(initialDraft?.strategy ?? 'q5');
    const [hostOrganism, setHostOrganism] = useState<SdmHostOrganism>(initialDraft?.hostOrganism ?? 'ecoli');
    const [targetTmC, setTargetTmC] = useState<number>(initialDraft?.targetTmC ?? 60);
    const [edits, setEdits] = useState<SdmEditSpec[]>(initialDraft?.edits ?? []);
    const [mutantName, setMutantName] = useState<string>(initialDraft?.mutantName ?? '');
    const [description, setDescription] = useState<string>(initialDraft?.description ?? '');
    const [savePrimers, setSavePrimers] = useState<boolean>(initialDraft?.savePrimers ?? true);
    const [designResult, setDesignResult] = useState<SdmDesignResponse | null>(initialDraft?.designResult ?? null);

    // Editor form state
    const [editMode, setEditMode] = useState<SdmEditKind>(cdsFeatures.length > 0 ? 'codon_swap' : 'substitution');
    const [selectedCdsName, setSelectedCdsName] = useState<string>(cdsFeatures[0]?.name ?? '');
    const [codonIndex, setCodonIndex] = useState<number>(1);
    const [targetAa, setTargetAa] = useState<string>('H');
    const [degenerateCodon, setDegenerateCodon] = useState<string>('NNK');
    const [pos1Based, setPos1Based] = useState<number>(selection ? Math.max(1, selection.start + 1) : 1);
    const [end1Based, setEnd1Based] = useState<number>(selection ? Math.max(1, selection.start + 1, selection.end) : 1);
    const [replacementBases, setReplacementBases] = useState<string>('');
    const [insertBases, setInsertBases] = useState<string>('');

    const [designLoading, setDesignLoading] = useState(false);
    const [saveLoading, setSaveLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const [saveAck, setSaveAck] = useState<SdmSaveResponse | null>(null);
    const [copiedPrimerKey, setCopiedPrimerKey] = useState<string | null>(null);

    const designAbortRef = useRef<AbortController | null>(null);
    const copyResetTimerRef = useRef<number | null>(null);
    const saveKeyRef = useRef<{ design: SdmDesignResponse; key: string } | null>(null);
    const designOwner = useInputOwnership([
        sequenceId,
        sequenceData.sequence,
        sequenceData.circular,
        strategy,
        hostOrganism,
        targetTmC,
        edits,
    ]);

    useEffect(() => () => designAbortRef.current?.abort(), [designOwner.token]);
    useEffect(() => () => {
        if (copyResetTimerRef.current !== null) {
            window.clearTimeout(copyResetTimerRef.current);
        }
    }, []);

    useEffect(() => {
        if (cdsFeatures.length > 0 && !cdsFeatures.some((f) => f.name === selectedCdsName)) {
            setSelectedCdsName(cdsFeatures[0].name);
        }
    }, [cdsFeatures, selectedCdsName]);

    useEffect(() => {
        if (!selection) return;
        const start1 = Math.max(1, selection.start + 1);
        const end1 = Math.max(start1, selection.end);
        setPos1Based(start1);
        setEnd1Based(end1);
    }, [selection]);

    // Persist draft into StudioSessionContext on changes (ref avoids parent callback identity loops)
    const onDraftChangeRef = useRef(onDraftChange);
    onDraftChangeRef.current = onDraftChange;
    useEffect(() => {
        onDraftChangeRef.current?.({
            strategy,
            hostOrganism,
            targetTmC,
            edits,
            mutantName,
            description,
            savePrimers,
            designResult,
        });
    }, [description, designResult, edits, hostOrganism, mutantName, savePrimers, strategy, targetTmC]);

    // Highlight queued edits on canvas
    useEffect(() => {
        if (!onHighlight) return;
        const regions: HighlightedRegion[] = edits.map((edit, idx) => ({
            start: Math.max(0, edit.position_1based - 1),
            end: Math.min(sequenceData.sequence.length, Math.max(edit.position_1based, edit.end_1based ?? edit.position_1based)),
            color: '#d946ef',
            label: edit.feature_name && edit.codon_index_1based
                ? `${edit.feature_name} #${edit.codon_index_1based}`
                : `SDM #${idx + 1}`,
        }));
        onHighlight(regions);
        return () => onHighlight([]);
    }, [edits, onHighlight, sequenceData.sequence.length]);

    const activeCds = useMemo(
        () => cdsFeatures.find((f) => f.name === selectedCdsName) ?? cdsFeatures[0] ?? null,
        [cdsFeatures, selectedCdsName],
    );

    const activeCdsInfo = useMemo(() => {
        if (!activeCds || !sequenceData.sequence) return null;
        const cdsLen = activeCds.end - activeCds.start;
        const maxCodon = Math.max(1, Math.floor(cdsLen / 3));
        const clampedCodon = Math.max(1, Math.min(maxCodon, codonIndex));
        let start0: number;
        let wtCodon: string;
        if (activeCds.strand === -1) {
            start0 = activeCds.end - clampedCodon * 3;
            wtCodon = revComp(sequenceData.sequence.slice(start0, start0 + 3).toUpperCase());
        } else {
            start0 = activeCds.start + (clampedCodon - 1) * 3;
            wtCodon = sequenceData.sequence.slice(start0, start0 + 3).toUpperCase();
        }
        return {
            maxCodon,
            clampedCodon,
            position1Based: start0 + 1,
            end1Based: start0 + 3,
            wtCodon,
            wtAa: CODON_TABLE[wtCodon] ?? '?',
        };
    }, [activeCds, codonIndex, sequenceData.sequence]);

    const localDiffWindows = useMemo(
        () => (designResult
            ? buildSdmLocalDiffWindows(
                sequenceData.sequence,
                designResult.mutant_sequence,
                designResult.edit_summaries,
                cdsFeatures,
                edits,
            )
            : []),
        [cdsFeatures, designResult, edits, sequenceData.sequence],
    );

    const handleCopyPrimer = (key: string, primerSeq: string) => {
        const clean = primerSeq.trim();
        if (!clean) return;
        try {
            if (typeof navigator !== 'undefined' && navigator.clipboard?.writeText) {
                void navigator.clipboard.writeText(clean).catch(() => undefined);
            }
        } catch {
            // Ignore clipboard errors in constrained environments
        }
        setCopiedPrimerKey(key);
        if (copyResetTimerRef.current !== null) {
            window.clearTimeout(copyResetTimerRef.current);
        }
        copyResetTimerRef.current = window.setTimeout(() => {
            setCopiedPrimerKey((current) => (current === key ? null : current));
        }, 1600);
    };

    if (sequenceData.sequenceType !== 'dna') {
        return (
            <div className="p-4 text-sm text-slate-400">
                Site-directed mutagenesis requires a DNA construct.
            </div>
        );
    }

    const addEditToQueue = () => {
        setError(null);
        let nextEdit: SdmEditSpec | null = null;

        if (editMode === 'codon_swap' || editMode === 'degenerate_codon') {
            if (!activeCds || !activeCdsInfo) {
                setError('Select an annotated CDS feature for codon mutagenesis, or switch to Base Swap.');
                return;
            }
            nextEdit = {
                kind: editMode,
                position_1based: activeCdsInfo.position1Based,
                end_1based: activeCdsInfo.end1Based,
                feature_name: activeCds.name,
                codon_index_1based: activeCdsInfo.clampedCodon,
                target_aa: editMode === 'codon_swap' ? targetAa : null,
                target_codon: editMode === 'degenerate_codon' ? degenerateCodon.toUpperCase().trim() : null,
                replacement_bases: null,
                insert_bases: null,
            };
        } else if (editMode === 'substitution') {
            const clean = replacementBases.toUpperCase().replace(/[^ACGTURYSWKMBDHVN]/g, '');
            if (!clean) {
                setError('Enter replacement bases for the base swap.');
                return;
            }
            nextEdit = {
                kind: 'substitution',
                position_1based: Math.max(1, pos1Based),
                end_1based: Math.max(pos1Based, pos1Based + clean.length - 1),
                feature_name: null,
                codon_index_1based: null,
                target_aa: null,
                target_codon: null,
                replacement_bases: clean,
                insert_bases: null,
            };
        } else if (editMode === 'insertion') {
            const clean = insertBases.toUpperCase().replace(/[^ACGTURYSWKMBDHVN]/g, '');
            if (!clean) {
                setError('Enter bases to insert.');
                return;
            }
            nextEdit = {
                kind: 'insertion',
                position_1based: Math.max(1, pos1Based),
                end_1based: Math.max(1, pos1Based),
                feature_name: null,
                codon_index_1based: null,
                target_aa: null,
                target_codon: null,
                replacement_bases: null,
                insert_bases: clean,
            };
        } else {
            const start = Math.max(1, pos1Based);
            const end = Math.max(start, end1Based);
            nextEdit = {
                kind: 'deletion',
                position_1based: start,
                end_1based: end,
                feature_name: null,
                codon_index_1based: null,
                target_aa: null,
                target_codon: null,
                replacement_bases: null,
                insert_bases: null,
            };
        }

        setEdits((current) => [...current, nextEdit!]);
        setDesignResult(null);
        setSaveAck(null);
    };

    const removeEdit = (index: number) => {
        setEdits((current) => current.filter((_, i) => i !== index));
        setDesignResult(null);
        setSaveAck(null);
    };

    const selectCodonAlternative = (editIndex: number, codon: string) => {
        setEdits((current) => current.map((edit, idx) => (
            idx === editIndex ? { ...edit, target_codon: codon } : edit
        )));
    };

    const buildRequestPayload = () => ({
        sequence_id: sequenceId,
        sequence: sequenceData.sequence,
        name: sequenceData.name,
        is_circular: sequenceData.circular,
        features: (sequenceData.features ?? []).map((f) => ({ ...f })),
        strategy,
        host_organism: hostOrganism,
        edits,
        target_tm_c: targetTmC,
        tm_settings: tmSettings,
    });

    const runDesign = async () => {
        if (edits.length === 0) {
            setError('Queue at least one mutation edit before designing primers.');
            return;
        }
        designAbortRef.current?.abort();
        const controller = new AbortController();
        designAbortRef.current = controller;
        setDesignLoading(true);
        setError(null);
        setSaveAck(null);
        try {
            const data = await designMolBioSdm(buildRequestPayload(), controller.signal);
            if (!controller.signal.aborted && designOwner.isCurrent()) {
                setDesignResult(data);
                setMutantName((current) => current.trim() ? current : data.mutant_name);
            }
        } catch (err) {
            if (!controller.signal.aborted && designOwner.isCurrent()) {
                setError(errorMessage(err, 'Site-directed mutagenesis design failed.'));
            }
        } finally {
            if (!controller.signal.aborted && designOwner.isCurrent()) {
                setDesignLoading(false);
            }
        }
    };

    const handleDownloadIdtCsv = () => {
        if (!designResult?.idt_csv) return;
        const blob = new Blob([designResult.idt_csv], { type: 'text/csv;charset=utf-8' });
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        anchor.href = url;
        anchor.download = `${(mutantName || designResult.mutant_name || 'sdm_primers').replace(/[^A-Za-z0-9._-]+/g, '_')}_idt.csv`;
        anchor.click();
        URL.revokeObjectURL(url);
    };

    const handleSaveMutant = async () => {
        if (!designResult || readOnly) return;
        if (saveKeyRef.current?.design !== designResult) {
            saveKeyRef.current = {
                design: designResult,
                key: typeof crypto !== 'undefined' && 'randomUUID' in crypto
                    ? crypto.randomUUID()
                    : `sdm-${Date.now()}-${Math.random().toString(36).slice(2)}`,
            };
        }
        setSaveLoading(true);
        setError(null);
        try {
            const saved = await saveMolBioSdm({
                ...buildRequestPayload(),
                mutant_name: mutantName.trim() || designResult.mutant_name,
                description: description.trim() || null,
                save_primers: savePrimers,
                idempotency_key: saveKeyRef.current.key,
                parent_revision_id: parentRevisionId,
            });
            setSaveAck(saved);
            if (onLoadProduct) {
                onLoadProduct({
                    name: saved.mutant_name,
                    description: description.trim() || `Site-directed mutagenesis (${strategy.toUpperCase()})`,
                    sequence: saved.design.mutant_sequence,
                    circular: saved.design.is_circular,
                    sequenceType: 'dna',
                    features: (saved.design.remapped_features as unknown as Feature[]) ?? [],
                    primers: [],
                    translations: [],
                    analysisTracks: [],
                    parentId: sequenceId,
                    operation: 'sdm',
                    version: 1,
                }, saved.sequence_id);
            }
        } catch (err) {
            setError(errorMessage(err, 'Failed to save mutant construct.'));
        } finally {
            setSaveLoading(false);
        }
    };

    return (
        <div data-sdm-panel="true" className="@container space-y-4 text-sm">
            <div className="grid gap-4 @4xl:grid-cols-[minmax(320px,420px)_minmax(0,1fr)]">
                {/* Left column: strategy + edit builder + queue */}
                <div className="space-y-4">
                    <section className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/60 p-3">
                        <div className="flex items-center justify-between gap-2">
                            <h4 className="font-semibold text-slate-100">Mutagenesis Strategy</h4>
                            <span className="text-[11px] text-slate-400">{sequenceData.sequence.length.toLocaleString()} bp</span>
                        </div>

                        <div role="group" aria-label="SDM strategy" className="grid grid-cols-2 gap-1.5 text-xs">
                            <button
                                type="button"
                                aria-pressed={strategy === 'q5'}
                                onClick={() => setStrategy('q5')}
                                className={`rounded-lg border px-2.5 py-2 text-left transition-colors ${
                                    strategy === 'q5'
                                        ? 'border-fuchsia-500 bg-fuchsia-950/60 text-fuchsia-100'
                                        : 'border-slate-700 bg-slate-800/70 text-slate-300 hover:border-slate-500'
                                }`}
                            >
                                <div className="font-semibold">NEB Q5 Back-to-Back</div>
                                <div className="text-[11px] opacity-75">Exponential KLD (recommended)</div>
                            </button>
                            <button
                                type="button"
                                aria-pressed={strategy === 'quikchange'}
                                onClick={() => setStrategy('quikchange')}
                                className={`rounded-lg border px-2.5 py-2 text-left transition-colors ${
                                    strategy === 'quikchange'
                                        ? 'border-fuchsia-500 bg-fuchsia-950/60 text-fuchsia-100'
                                        : 'border-slate-700 bg-slate-800/70 text-slate-300 hover:border-slate-500'
                                }`}
                            >
                                <div className="font-semibold">QuikChange Overlapping</div>
                                <div className="text-[11px] opacity-75">Complementary DpnI pair</div>
                            </button>
                        </div>

                        <div className="grid grid-cols-2 gap-2 text-xs">
                            <label className="space-y-1">
                                <span className="text-[11px] uppercase tracking-wider text-slate-400">Host Organism</span>
                                <select
                                    aria-label="Host organism"
                                    value={hostOrganism}
                                    onChange={(e) => setHostOrganism(e.target.value as SdmHostOrganism)}
                                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                >
                                    <option value="ecoli">E. coli</option>
                                    <option value="human">Human</option>
                                    <option value="yeast">Yeast</option>
                                </select>
                            </label>
                            <label className="space-y-1">
                                <span className="text-[11px] uppercase tracking-wider text-slate-400">Target Tm (°C)</span>
                                <input
                                    aria-label="Target Tm (°C)"
                                    type="number"
                                    min={50}
                                    max={75}
                                    step={0.5}
                                    value={targetTmC}
                                    onChange={(e) => setTargetTmC(Number(e.target.value))}
                                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                />
                            </label>
                        </div>
                    </section>

                    <section className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/60 p-3 text-xs">
                        <h4 className="font-semibold text-slate-100">Add Mutation Edit</h4>

                        <div role="group" aria-label="Edit mode" className="flex flex-wrap gap-1">
                            {([
                                ['codon_swap', 'Codon / AA Swap'],
                                ['degenerate_codon', 'Degenerate (NNK)'],
                                ['substitution', 'Base Swap'],
                                ['insertion', 'Insertion'],
                                ['deletion', 'Deletion'],
                            ] as const).map(([mode, label]) => (
                                <button
                                    key={mode}
                                    type="button"
                                    aria-pressed={editMode === mode}
                                    onClick={() => setEditMode(mode)}
                                    className={`rounded-md px-2.5 py-1 transition-colors ${
                                        editMode === mode
                                            ? 'bg-cyan-600 text-white'
                                            : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                                    }`}
                                >
                                    {label}
                                </button>
                            ))}
                        </div>

                        {(editMode === 'codon_swap' || editMode === 'degenerate_codon') && (
                            cdsFeatures.length === 0 ? (
                                <p className="rounded border border-amber-700/60 bg-amber-950/30 p-2 text-amber-200">
                                    No annotated CDS features found on this construct. Annotate a CDS or use Base Swap.
                                </p>
                            ) : (
                                <div className="space-y-2">
                                    <label className="block space-y-1">
                                        <span className="text-slate-400">CDS Feature</span>
                                        <select
                                            aria-label="CDS feature"
                                            value={activeCds?.name ?? ''}
                                            onChange={(e) => setSelectedCdsName(e.target.value)}
                                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                        >
                                            {cdsFeatures.map((f) => (
                                                <option key={`${f.name}-${f.start}`} value={f.name}>
                                                    {f.name} ({f.start + 1}–{f.end}, {f.strand === -1 ? '−' : '+'})
                                                </option>
                                            ))}
                                        </select>
                                    </label>
                                    <div className="grid grid-cols-2 gap-2">
                                        <label className="space-y-1">
                                            <span className="text-slate-400">Residue # (1-based)</span>
                                            <input
                                                aria-label="Codon index"
                                                type="number"
                                                min={1}
                                                max={activeCdsInfo?.maxCodon ?? 1}
                                                value={codonIndex}
                                                onChange={(e) => setCodonIndex(Math.max(1, Number(e.target.value)))}
                                                className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                            />
                                        </label>
                                        {editMode === 'codon_swap' ? (
                                            <label className="space-y-1">
                                                <span className="text-slate-400">Target Amino Acid</span>
                                                <select
                                                    aria-label="Target amino acid"
                                                    value={targetAa}
                                                    onChange={(e) => setTargetAa(e.target.value)}
                                                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                                >
                                                    {STANDARD_AA_CHOICES.map((aa) => (
                                                        <option key={aa} value={aa}>
                                                            {aa === '*' ? '* (Stop)' : aa}
                                                        </option>
                                                    ))}
                                                </select>
                                            </label>
                                        ) : (
                                            <label className="space-y-1">
                                                <span className="text-slate-400">Degenerate Codon</span>
                                                <select
                                                    aria-label="Degenerate codon"
                                                    value={degenerateCodon}
                                                    onChange={(e) => setDegenerateCodon(e.target.value)}
                                                    className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 font-mono text-slate-100"
                                                >
                                                    {DEGENERATE_CODONS.map((code) => (
                                                        <option key={code} value={code}>{code}</option>
                                                    ))}
                                                </select>
                                            </label>
                                        )}
                                    </div>
                                    {activeCdsInfo && (
                                        <div className="rounded bg-slate-950/60 px-2.5 py-1.5 font-mono text-[11px] text-slate-300">
                                            WT: <strong>{activeCdsInfo.wtAa}{activeCdsInfo.clampedCodon}</strong> ({activeCdsInfo.wtCodon}) @ bp {activeCdsInfo.position1Based}–{activeCdsInfo.end1Based}
                                        </div>
                                    )}
                                </div>
                            )
                        )}

                        {editMode === 'substitution' && (
                            <div className="grid grid-cols-2 gap-2">
                                <label className="space-y-1">
                                    <span className="text-slate-400">Start position (1-based)</span>
                                    <input
                                        aria-label="Edit start position"
                                        type="number"
                                        min={1}
                                        max={sequenceData.sequence.length}
                                        value={pos1Based}
                                        onChange={(e) => setPos1Based(Number(e.target.value))}
                                        className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                    />
                                </label>
                                <label className="space-y-1">
                                    <span className="text-slate-400">Replacement bases</span>
                                    <input
                                        aria-label="Replacement bases"
                                        type="text"
                                        value={replacementBases}
                                        onChange={(e) => setReplacementBases(e.target.value.toUpperCase())}
                                        placeholder="e.g. CAC"
                                        className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 font-mono text-slate-100"
                                    />
                                </label>
                            </div>
                        )}

                        {editMode === 'insertion' && (
                            <div className="grid grid-cols-2 gap-2">
                                <label className="space-y-1">
                                    <span className="text-slate-400">Insert before bp (1-based)</span>
                                    <input
                                        aria-label="Insertion position"
                                        type="number"
                                        min={1}
                                        max={sequenceData.sequence.length + 1}
                                        value={pos1Based}
                                        onChange={(e) => setPos1Based(Number(e.target.value))}
                                        className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                    />
                                </label>
                                <label className="space-y-1">
                                    <span className="text-slate-400">Bases to insert</span>
                                    <input
                                        aria-label="Bases to insert"
                                        type="text"
                                        value={insertBases}
                                        onChange={(e) => setInsertBases(e.target.value.toUpperCase())}
                                        placeholder="e.g. GGCAGC"
                                        className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 font-mono text-slate-100"
                                    />
                                </label>
                            </div>
                        )}

                        {editMode === 'deletion' && (
                            <div className="grid grid-cols-2 gap-2">
                                <label className="space-y-1">
                                    <span className="text-slate-400">Start bp (1-based)</span>
                                    <input
                                        aria-label="Deletion start position"
                                        type="number"
                                        min={1}
                                        max={sequenceData.sequence.length}
                                        value={pos1Based}
                                        onChange={(e) => setPos1Based(Number(e.target.value))}
                                        className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                    />
                                </label>
                                <label className="space-y-1">
                                    <span className="text-slate-400">End bp (1-based, inclusive)</span>
                                    <input
                                        aria-label="Deletion end position"
                                        type="number"
                                        min={pos1Based}
                                        max={sequenceData.sequence.length}
                                        value={end1Based}
                                        onChange={(e) => setEnd1Based(Number(e.target.value))}
                                        className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                    />
                                </label>
                            </div>
                        )}

                        <button
                            type="button"
                            onClick={addEditToQueue}
                            className="w-full rounded-lg border border-cyan-600 bg-cyan-950/50 px-3 py-2 font-medium text-cyan-100 transition-colors hover:bg-cyan-900/60"
                        >
                            Add Edit to Queue
                        </button>
                    </section>

                    {/* Edit queue */}
                    <section className="space-y-2 rounded-xl border border-slate-700 bg-slate-900/60 p-3 text-xs">
                        <div className="flex items-center justify-between">
                            <h4 className="font-semibold text-slate-100">Queued Edits ({edits.length})</h4>
                            {edits.length > 0 && (
                                <button
                                    type="button"
                                    onClick={() => { setEdits([]); setDesignResult(null); setSaveAck(null); }}
                                    className="text-slate-400 hover:text-slate-200"
                                >
                                    Clear all
                                </button>
                            )}
                        </div>
                        {edits.length === 0 ? (
                            <p className="text-slate-500">No edits queued yet. Add one or more sites above.</p>
                        ) : (
                            <ul className="space-y-1.5">
                                {edits.map((edit, idx) => (
                                    <li
                                        key={`${edit.kind}-${edit.position_1based}-${idx}`}
                                        className="flex items-center justify-between gap-2 rounded border border-slate-700 bg-slate-950/60 px-2.5 py-1.5"
                                    >
                                        <span className="min-w-0 truncate font-mono text-slate-200">
                                            {edit.kind === 'codon_swap'
                                                ? `${edit.feature_name ?? 'CDS'} #${edit.codon_index_1based} → ${edit.target_aa}${edit.target_codon ? ` (${edit.target_codon})` : ''}`
                                                : edit.kind === 'degenerate_codon'
                                                    ? `${edit.feature_name ?? 'CDS'} #${edit.codon_index_1based} → ${edit.target_codon}`
                                                    : edit.kind === 'substitution'
                                                        ? `bp ${edit.position_1based} → ${edit.replacement_bases}`
                                                        : edit.kind === 'insertion'
                                                            ? `ins @ bp ${edit.position_1based}: +${edit.insert_bases}`
                                                            : `del bp ${edit.position_1based}–${edit.end_1based}`}
                                        </span>
                                        <button
                                            type="button"
                                            onClick={() => removeEdit(idx)}
                                            className="shrink-0 text-red-300 hover:text-red-200"
                                            aria-label={`Remove edit ${idx + 1}`}
                                        >
                                            Remove
                                        </button>
                                    </li>
                                ))}
                            </ul>
                        )}

                        <button
                            type="button"
                            disabled={designLoading || edits.length === 0}
                            onClick={() => void runDesign()}
                            className="w-full rounded-lg bg-fuchsia-600 px-3 py-2 text-sm font-medium text-white transition-colors hover:bg-fuchsia-500 disabled:opacity-50"
                        >
                            {designLoading ? 'Designing Mutagenesis Primers…' : 'Design Mutagenesis Primers'}
                        </button>
                    </section>

                    {error && (
                        <div role="alert" className="rounded-lg border border-red-800 bg-red-950/50 px-3 py-2 text-xs text-red-200">
                            {error}
                        </div>
                    )}
                </div>

                {/* Right column: results, codon alternatives, primers, REBASE diff, protocol, explicit save */}
                <div className="space-y-4">
                    {!designResult ? (
                        <div className="flex h-full min-h-[240px] items-center justify-center rounded-xl border border-dashed border-slate-700 bg-slate-900/30 p-6 text-center text-xs text-slate-400">
                            <p className="max-w-md leading-relaxed">
                                Queue one or more mutations and click <strong className="text-slate-200">Design Mutagenesis Primers</strong> to compute Q5 or QuikChange primers, REBASE restriction diffs, and bench protocols.
                            </p>
                        </div>
                    ) : (
                        <>
                            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-slate-700 bg-slate-900/60 p-3">
                                <div>
                                    <div className="font-semibold text-slate-100">{designResult.mutant_name}</div>
                                    <div className="text-xs text-slate-400">
                                        {designResult.mutant_length.toLocaleString()} bp · {designResult.is_circular ? 'circular' : 'linear'} · {designResult.strategy.toUpperCase()} · {designResult.host_organism}
                                    </div>
                                </div>
                                <button
                                    type="button"
                                    onClick={handleDownloadIdtCsv}
                                    disabled={!designResult.idt_csv}
                                    className="rounded-lg border border-slate-600 bg-slate-800 px-3 py-1.5 text-xs font-medium text-slate-100 transition-colors hover:bg-slate-700 disabled:opacity-40"
                                >
                                    Download IDT CSV
                                </button>
                            </div>

                            {designResult.advisories.length > 0 && (
                                <div className="space-y-1 rounded-lg border border-amber-700/60 bg-amber-950/30 p-3 text-xs text-amber-200">
                                    {designResult.advisories.map((note, idx) => (
                                        <div key={idx}>{note}</div>
                                    ))}
                                </div>
                            )}

                            {/* Edit summaries & ranked host codon alternatives */}
                            {designResult.edit_summaries.length > 0 && (
                                <section className="space-y-2 rounded-xl border border-slate-700 bg-slate-900/60 p-3 text-xs">
                                    <h5 className="font-semibold text-slate-200">Mutation Summary &amp; Codon Options</h5>
                                    {designResult.edit_summaries.map((summary) => (
                                        <div key={summary.index} className="space-y-1.5 rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                                            <div className="flex flex-wrap items-center justify-between gap-2">
                                                <strong className="text-slate-100">{summary.label}</strong>
                                                <span className="font-mono text-slate-400">
                                                    bp {summary.position_1based}–{summary.end_1based} · {summary.wt_bases} → {summary.mut_bases} ({summary.mismatches} mm)
                                                </span>
                                            </div>
                                            {summary.codon_alternatives.length > 0 && (
                                                <div className="flex flex-wrap gap-1.5 pt-1">
                                                    {summary.codon_alternatives.map((alt) => (
                                                        <button
                                                            key={alt.codon}
                                                            type="button"
                                                            onClick={() => selectCodonAlternative(summary.index, alt.codon)}
                                                            className="rounded border border-slate-700 bg-slate-900 px-2 py-1 font-mono text-[11px] text-slate-200 hover:border-cyan-500"
                                                            title={`Frequency ${(alt.host_freq * 100).toFixed(0)}%, ${alt.mismatches} mismatches`}
                                                        >
                                                            {alt.codon} ({(alt.host_freq * 100).toFixed(0)}%)
                                                            {alt.created_sites.length > 0 && (
                                                                <span className="ml-1 text-emerald-300">+{alt.created_sites[0]}</span>
                                                            )}
                                                        </button>
                                                    ))}
                                                </div>
                                            )}
                                        </div>
                                    ))}
                                </section>
                            )}

                            {/* Local Sequence & Translation Diff Ribbon */}
                            {localDiffWindows.length > 0 && (
                                <section
                                    data-sdm-diff-ribbon="true"
                                    className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/70 p-3 text-xs"
                                >
                                    <div className="flex flex-wrap items-center justify-between gap-2">
                                        <h5 className="font-semibold text-slate-100">Local Sequence &amp; Translation Diff</h5>
                                        <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-medium">
                                            <span className="rounded border border-amber-500/40 bg-amber-500/15 px-1.5 py-0.5 text-amber-200">
                                                Swap
                                            </span>
                                            <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-emerald-200">
                                                Insert
                                            </span>
                                            <span className="rounded border border-rose-500/40 bg-rose-500/15 px-1.5 py-0.5 text-rose-200">
                                                Delete
                                            </span>
                                        </div>
                                    </div>

                                    <div className="space-y-2.5">
                                        {localDiffWindows.map((win) => (
                                            <div
                                                key={`diff-${win.summary.index}`}
                                                data-sdm-diff-edit={win.summary.index}
                                                className="space-y-2 rounded-lg border border-slate-800 bg-slate-950/80 p-2.5"
                                            >
                                                <div className="flex flex-wrap items-center justify-between gap-2">
                                                    <div className="flex flex-wrap items-center gap-1.5">
                                                        <strong className="text-slate-100">{win.summary.label}</strong>
                                                        <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] text-slate-400">
                                                            ±{SDM_DIFF_FLANK_BP} bp · WT {win.wtWindowStart1}..{win.wtWindowEnd1}
                                                        </span>
                                                    </div>
                                                    {win.summary.cds_impact && (
                                                        <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                                                            win.summary.cds_impact === 'nonsense' || win.summary.cds_impact === 'frameshift'
                                                                ? 'border border-rose-500/40 bg-rose-950/50 text-rose-200'
                                                                : win.summary.cds_impact === 'synonymous' || win.summary.cds_impact === 'in_frame_insertion'
                                                                    ? 'border border-emerald-500/40 bg-emerald-950/50 text-emerald-200'
                                                                    : 'border border-amber-500/40 bg-amber-950/40 text-amber-200'
                                                        }`}>
                                                            {win.summary.cds_impact.replace(/_/g, ' ')}
                                                        </span>
                                                    )}
                                                </div>

                                                <div className="overflow-x-auto rounded-lg border border-slate-800/90 bg-slate-950 px-2.5 py-2 font-mono text-[11px] leading-5">
                                                    <div className="inline-flex min-w-max flex-col gap-0.5">
                                                        {/* Wild-Type row */}
                                                        <div className="flex items-center gap-2">
                                                            <span className="w-8 shrink-0 text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                                                                WT
                                                            </span>
                                                            <div className="flex items-center whitespace-pre">
                                                                {win.leftEllipsis && <span className="mr-0.5 text-slate-600">…</span>}
                                                                {win.columns.map((col, colIdx) => (
                                                                    <span
                                                                        key={`wt-${colIdx}`}
                                                                        className={`inline-block w-[1.25ch] rounded-[2px] text-center ${
                                                                            col.kind === 'del'
                                                                                ? 'bg-rose-500/25 font-bold text-rose-200 line-through ring-1 ring-inset ring-rose-400/60'
                                                                                : col.kind === 'sub'
                                                                                    ? 'bg-amber-500/15 font-semibold text-amber-200 underline decoration-amber-400/80'
                                                                                    : col.kind === 'ins'
                                                                                        ? 'text-slate-600'
                                                                                        : col.kind === 'context'
                                                                                            ? 'bg-slate-800/80 text-slate-200'
                                                                                            : 'text-slate-400'
                                                                        }`}
                                                                    >
                                                                        {col.wt}
                                                                    </span>
                                                                ))}
                                                                {win.rightEllipsis && <span className="ml-0.5 text-slate-600">…</span>}
                                                            </div>
                                                        </div>

                                                        {/* Diff midline */}
                                                        <div className="flex items-center gap-2" aria-hidden="true">
                                                            <span className="w-8 shrink-0 text-[10px] text-slate-700" />
                                                            <div className="flex items-center whitespace-pre text-[10px] leading-3">
                                                                {win.leftEllipsis && <span className="mr-0.5 text-transparent">…</span>}
                                                                {win.columns.map((col, colIdx) => (
                                                                    <span
                                                                        key={`mid-${colIdx}`}
                                                                        className={`inline-block w-[1.25ch] text-center ${
                                                                            col.kind === 'sub'
                                                                                ? 'font-bold text-amber-400'
                                                                                : col.kind === 'ins'
                                                                                    ? 'font-bold text-emerald-400'
                                                                                    : col.kind === 'del'
                                                                                        ? 'font-bold text-rose-400'
                                                                                        : 'text-slate-700'
                                                                        }`}
                                                                    >
                                                                        {col.kind === 'sub'
                                                                            ? '•'
                                                                            : col.kind === 'ins'
                                                                                ? '+'
                                                                                : col.kind === 'del'
                                                                                    ? '−'
                                                                                    : '|'}
                                                                    </span>
                                                                ))}
                                                            </div>
                                                        </div>

                                                        {/* Mutant row */}
                                                        <div className="flex items-center gap-2">
                                                            <span className="w-8 shrink-0 text-[10px] font-semibold uppercase tracking-wider text-cyan-400">
                                                                MUT
                                                            </span>
                                                            <div className="flex items-center whitespace-pre">
                                                                {win.leftEllipsis && <span className="mr-0.5 text-slate-600">…</span>}
                                                                {win.columns.map((col, colIdx) => (
                                                                    <span
                                                                        key={`mut-${colIdx}`}
                                                                        className={`inline-block w-[1.25ch] rounded-[2px] text-center ${
                                                                            col.kind === 'ins'
                                                                                ? 'bg-emerald-500/25 font-bold text-emerald-200 ring-1 ring-inset ring-emerald-400/60'
                                                                                : col.kind === 'sub'
                                                                                    ? 'bg-amber-500/25 font-bold text-amber-200 ring-1 ring-inset ring-amber-400/60'
                                                                                    : col.kind === 'del'
                                                                                        ? 'bg-rose-500/10 font-bold text-rose-400/80'
                                                                                        : col.kind === 'context'
                                                                                            ? 'bg-amber-500/10 text-amber-100'
                                                                                            : 'text-slate-200'
                                                                        }`}
                                                                    >
                                                                        {col.mut}
                                                                    </span>
                                                                ))}
                                                                {win.rightEllipsis && <span className="ml-0.5 text-slate-600">…</span>}
                                                            </div>
                                                        </div>
                                                    </div>
                                                </div>

                                                {/* Local WT vs Mutant Amino Acid Triplet Pills */}
                                                {win.translation && (
                                                    <div
                                                        data-sdm-translation-pills="true"
                                                        className="flex flex-wrap items-center gap-1.5 pt-0.5 text-[11px]"
                                                    >
                                                        {win.translation.cdsName && (
                                                            <span className="text-[10px] font-medium uppercase tracking-wider text-slate-500">
                                                                {win.translation.cdsName}:
                                                            </span>
                                                        )}
                                                        {win.translation.prevResidue && (
                                                            <span className="rounded-full border border-slate-800 bg-slate-900/90 px-2 py-0.5 font-mono text-[10px] text-slate-400">
                                                                {win.translation.prevResidue.aa}{win.translation.prevResidue.num} ({win.translation.prevResidue.codon})
                                                            </span>
                                                        )}
                                                        <span className={`inline-flex items-center gap-1 rounded-full border px-2.5 py-0.5 font-mono text-[11px] font-semibold ${
                                                            win.translation.mutAa === '*'
                                                                ? 'border-rose-500/50 bg-rose-950/50 text-rose-200'
                                                                : win.translation.wtAa && win.translation.wtAa === win.translation.mutAa
                                                                    ? 'border-emerald-500/50 bg-emerald-950/40 text-emerald-200'
                                                                    : 'border-amber-500/50 bg-amber-950/40 text-amber-200'
                                                        }`}>
                                                            <span>
                                                                {win.translation.wtAa ?? '?'}
                                                                {win.translation.residueNum ?? ''}
                                                                {win.translation.wtCodon ? ` (${win.translation.wtCodon})` : ''}
                                                            </span>
                                                            <span className="opacity-75">→</span>
                                                            <span>
                                                                {win.translation.mutAa ?? '?'}
                                                                {win.translation.residueNum ?? ''}
                                                                {win.translation.mutCodon ? ` (${win.translation.mutCodon})` : ''}
                                                            </span>
                                                        </span>
                                                        {win.translation.nextResidue && (
                                                            <span className="rounded-full border border-slate-800 bg-slate-900/90 px-2 py-0.5 font-mono text-[10px] text-slate-400">
                                                                {win.translation.nextResidue.aa}{win.translation.nextResidue.num} ({win.translation.nextResidue.codon})
                                                            </span>
                                                        )}
                                                    </div>
                                                )}
                                            </div>
                                        ))}
                                    </div>
                                </section>
                            )}

                            {/* Primer pair cards */}
                            <section className="space-y-2 rounded-xl border border-slate-700 bg-slate-900/60 p-3 text-xs">
                                <h5 className="font-semibold text-slate-200">Designed Primer Pairs ({designResult.primers.length})</h5>
                                <div className="grid gap-3 @2xl:grid-cols-2">
                                    {designResult.primers.map((pair, idx) => {
                                        const fwdSeg = splitPrimerSegments(pair.forward_sequence, pair.forward_anneal_sequence);
                                        const revSeg = splitPrimerSegments(pair.reverse_sequence, pair.reverse_anneal_sequence);
                                        const fwdCopyKey = `${idx}-fwd`;
                                        const revCopyKey = `${idx}-rev`;
                                        return (
                                            <article key={`${pair.site_label}-${idx}`} data-sdm-primer-pair={pair.site_label} className="space-y-2.5 rounded-lg border border-slate-800 bg-slate-950/70 p-3">
                                                <div className="flex flex-wrap items-center justify-between gap-2">
                                                    <strong className="text-slate-100">{pair.site_label}</strong>
                                                    <span className="rounded bg-fuchsia-950/60 px-2 py-0.5 font-mono text-[11px] text-fuchsia-200">
                                                        {pair.strategy === 'q5'
                                                            ? `Ta ${pair.recommended_ta_c != null ? `${pair.recommended_ta_c.toFixed(1)}°C` : '—'}`
                                                            : `QC Tm ${pair.quikchange_tm_c != null ? `${pair.quikchange_tm_c.toFixed(1)}°C` : '—'}`}
                                                    </span>
                                                </div>
                                                <div className="space-y-1">
                                                    <div className="flex flex-wrap items-center justify-between gap-1.5 text-[11px] text-slate-400">
                                                        <span className="font-medium text-slate-200">{pair.forward_name} ({pair.forward_length} nt)</span>
                                                        <div className="flex items-center gap-2">
                                                            <span>Tm {pair.forward_tm_nn.toFixed(1)}°C · GC {pair.forward_gc_pct.toFixed(1)}%</span>
                                                            <button
                                                                type="button"
                                                                onClick={() => handleCopyPrimer(fwdCopyKey, pair.forward_sequence)}
                                                                aria-label={`Copy forward primer ${pair.forward_name}`}
                                                                className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] font-medium text-slate-300 transition-colors hover:border-cyan-500/60 hover:text-cyan-200"
                                                            >
                                                                {copiedPrimerKey === fwdCopyKey ? 'Copied Fwd' : 'Copy Fwd'}
                                                            </button>
                                                        </div>
                                                    </div>
                                                    <code className="block break-all rounded-md border border-slate-800/90 bg-slate-900/95 px-2.5 py-1.5 font-mono text-[11px] tracking-[0.03em] text-cyan-300">
                                                        <span className="select-none text-slate-500">5&prime;-</span>
                                                        {fwdSeg.tail && (
                                                            <span className="rounded bg-amber-500/20 px-0.5 font-bold text-amber-200">
                                                                {fwdSeg.tail}
                                                            </span>
                                                        )}
                                                        <span className="text-cyan-200">{fwdSeg.anneal}</span>
                                                        <span className="select-none text-slate-500">-3&prime;</span>
                                                    </code>
                                                </div>
                                                <div className="space-y-1">
                                                    <div className="flex flex-wrap items-center justify-between gap-1.5 text-[11px] text-slate-400">
                                                        <span className="font-medium text-slate-200">{pair.reverse_name} ({pair.reverse_length} nt)</span>
                                                        <div className="flex items-center gap-2">
                                                            <span>Tm {pair.reverse_tm_nn.toFixed(1)}°C · GC {pair.reverse_gc_pct.toFixed(1)}%</span>
                                                            <button
                                                                type="button"
                                                                onClick={() => handleCopyPrimer(revCopyKey, pair.reverse_sequence)}
                                                                aria-label={`Copy reverse primer ${pair.reverse_name}`}
                                                                className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-[10px] font-medium text-slate-300 transition-colors hover:border-emerald-500/60 hover:text-emerald-200"
                                                            >
                                                                {copiedPrimerKey === revCopyKey ? 'Copied Rev' : 'Copy Rev'}
                                                            </button>
                                                        </div>
                                                    </div>
                                                    <code className="block break-all rounded-md border border-slate-800/90 bg-slate-900/95 px-2.5 py-1.5 font-mono text-[11px] tracking-[0.03em] text-emerald-300">
                                                        <span className="select-none text-slate-500">5&prime;-</span>
                                                        {revSeg.tail && (
                                                            <span className="rounded bg-amber-500/20 px-0.5 font-bold text-amber-200">
                                                                {revSeg.tail}
                                                            </span>
                                                        )}
                                                        <span className="text-emerald-200">{revSeg.anneal}</span>
                                                        <span className="select-none text-slate-500">-3&prime;</span>
                                                    </code>
                                                </div>
                                                <div className="flex flex-wrap gap-1.5 pt-1 text-[11px]">
                                                    <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-slate-300">
                                                        Hairpin F/R: {formatDg(pair.forward_hairpin_dg)} / {formatDg(pair.reverse_hairpin_dg)}
                                                    </span>
                                                    <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-slate-300">
                                                        Heterodimer: {formatDg(pair.heterodimer_dg)}
                                                    </span>
                                                    <span className="rounded border border-slate-700 bg-slate-900 px-1.5 py-0.5 text-slate-300">
                                                        Off-target F/R: {pair.off_target_sites.forward}/{pair.off_target_sites.reverse}
                                                    </span>
                                                </div>
                                                {pair.warnings.length > 0 && (
                                                    <div className="space-y-0.5 text-[11px] text-amber-300">
                                                        {pair.warnings.map((w, wi) => <div key={wi}>Advisory: {w}</div>)}
                                                    </div>
                                                )}
                                            </article>
                                        );
                                    })}
                                </div>
                            </section>

                            {/* REBASE differential restriction diff */}
                            <section data-sdm-rebase-diff="true" className="space-y-2 rounded-xl border border-slate-700 bg-slate-900/60 p-3 text-xs">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <h5 className="font-semibold text-slate-200">REBASE Restriction Diff</h5>
                                    <span className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                                        designResult.restriction_diff.type_iis_created.length === 0
                                            ? 'border border-emerald-700/60 bg-emerald-950/50 text-emerald-300'
                                            : 'border border-amber-700/60 bg-amber-950/50 text-amber-200'
                                    }`}>
                                        {designResult.restriction_diff.type_iis_created.length === 0
                                            ? 'Type IIS safe'
                                            : `${designResult.restriction_diff.type_iis_created.length} Type IIS site(s) created`}
                                    </span>
                                </div>
                                <div className="grid gap-2 @xl:grid-cols-2">
                                    <div className="rounded border border-slate-800 bg-slate-950/60 p-2">
                                        <div className="mb-1 text-[11px] font-medium text-emerald-300">
                                            + Created ({designResult.restriction_diff.sites_created.length})
                                        </div>
                                        {designResult.restriction_diff.sites_created.length === 0 ? (
                                            <span className="text-slate-500">None</span>
                                        ) : (
                                            <div className="flex flex-wrap gap-1">
                                                {designResult.restriction_diff.sites_created.map((site) => (
                                                    <span key={`c-${site.enzyme_id}`} className="rounded bg-emerald-950/60 px-1.5 py-0.5 font-mono text-emerald-200">
                                                        +{site.enzyme_id} ({site.motif})
                                                    </span>
                                                ))}
                                            </div>
                                        )}
                                    </div>
                                    <div className="rounded border border-slate-800 bg-slate-950/60 p-2">
                                        <div className="mb-1 text-[11px] font-medium text-rose-300">
                                            − Destroyed ({designResult.restriction_diff.sites_destroyed.length})
                                        </div>
                                        {designResult.restriction_diff.sites_destroyed.length === 0 ? (
                                            <span className="text-slate-500">None</span>
                                        ) : (
                                            <div className="flex flex-wrap gap-1">
                                                {designResult.restriction_diff.sites_destroyed.map((site) => (
                                                    <span key={`d-${site.enzyme_id}`} className="rounded bg-rose-950/60 px-1.5 py-0.5 font-mono text-rose-200">
                                                        −{site.enzyme_id} ({site.motif})
                                                    </span>
                                                ))}
                                            </div>
                                        )}
                                    </div>
                                </div>
                            </section>

                            {/* Bench protocol summary */}
                            <section className="space-y-2 rounded-xl border border-slate-700 bg-slate-900/60 p-3 text-xs">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <h5 className="font-semibold text-slate-200">Bench Protocol: {designResult.protocol_summary.kit}</h5>
                                    <span className="font-mono text-slate-400">
                                        {designResult.protocol_summary.annealing_temp_c != null ? `Ta ${designResult.protocol_summary.annealing_temp_c.toFixed(1)}°C · ` : ''}
                                        Ext {designResult.protocol_summary.extension_time_s}s
                                    </span>
                                </div>
                                <ol className="list-decimal space-y-1 pl-4 text-slate-300">
                                    {designResult.protocol_summary.steps.map((step, i) => (
                                        <li key={i}>{step}</li>
                                    ))}
                                </ol>
                            </section>

                            {/* Explicit Save Mutant Construct */}
                            <section className="space-y-3 rounded-xl border border-emerald-800/60 bg-emerald-950/20 p-3 text-xs">
                                <h5 className="font-semibold text-emerald-200">Save Mutant Construct</h5>
                                <div className="grid gap-2 @xl:grid-cols-2">
                                    <label className="space-y-1">
                                        <span className="text-slate-400">Mutant Construct Name</span>
                                        <input
                                            aria-label="Mutant construct name"
                                            type="text"
                                            value={mutantName}
                                            onChange={(e) => setMutantName(e.target.value)}
                                            placeholder={designResult.mutant_name}
                                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                        />
                                    </label>
                                    <label className="space-y-1">
                                        <span className="text-slate-400">Description (optional)</span>
                                        <input
                                            aria-label="Mutant description"
                                            type="text"
                                            value={description}
                                            onChange={(e) => setDescription(e.target.value)}
                                            placeholder="e.g. Q5 SDM construct"
                                            className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-slate-100"
                                        />
                                    </label>
                                </div>
                                <label className="flex items-center gap-2 text-slate-300">
                                    <input
                                        type="checkbox"
                                        checked={savePrimers}
                                        onChange={(e) => setSavePrimers(e.target.checked)}
                                    />
                                    Save designed mutagenesis primers to Primer Library
                                </label>
                                <button
                                    type="button"
                                    disabled={readOnly || saveLoading}
                                    onClick={() => void handleSaveMutant()}
                                    className="w-full rounded-lg bg-emerald-600 px-3 py-2 text-sm font-medium text-white transition-colors hover:bg-emerald-500 disabled:opacity-50"
                                >
                                    {saveLoading ? 'Saving Mutant Construct…' : 'Save Mutant Construct'}
                                </button>
                                {saveAck && (
                                    <div role="status" className="rounded border border-emerald-700/60 bg-emerald-950/50 px-3 py-2 text-emerald-200">
                                        Saved <strong>{saveAck.mutant_name}</strong> ({saveAck.saved_primer_ids.length} primers saved).
                                    </div>
                                )}
                            </section>
                        </>
                    )}
                </div>
            </div>
        </div>
    );
}

export default MutagenesisPanel;
