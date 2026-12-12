import type {
    PrimerDesignResponse,
    PrimerTmOptionsResponse,
    PrimerTmResult,
    PrimerTmSettings,
} from '../../../../lib/api';
import type { HighlightedRegion, Primer, SelectionInfo, SequenceData } from '../../types';
import { calculateGcPercent, inferSequenceTypeFromSequence } from '../../utils/nucleotides';
import { buildSelectionPrimer, canonicalizePrimerPlacement, prepareSelectionPrimer, type SelectionSnapshot } from '../../utils/selectionActions';

export type PrimerPanelTab = 'sequence' | 'design' | 'qc' | 'library';

export interface SelectionPrimerDraft {
    snapshot: SelectionSnapshot;
    direction: 'forward' | 'reverse';
    expectedSequence: string;
    templateSequence: string;
    templateCircular: boolean;
    templateType: string;
}

export interface SelectedRegionInfo extends SelectionSnapshot {
    start: number;
    end: number;
}

export interface PrimerPanelProps {
    sequenceData: SequenceData;
    selection: SelectionInfo | null;
    onHighlight: (regions: HighlightedRegion[]) => void;
    onAddPrimer: (primer: Primer) => void;
    onAddPrimers?: (primers: Primer[]) => void;
    onRemovePrimer: (primerId: string) => void;
    tmOptions: PrimerTmOptionsResponse | null;
    tmSettings: PrimerTmSettings;
    onTmSettingsChange: (settings: PrimerTmSettings) => void;
}

export function formatTm(result: PrimerTmResult | null | undefined): string {
    if (!result || result.tm === null || Number.isNaN(result.tm)) {
        return 'n/a';
    }
    return `${result.tm.toFixed(1)}°C`;
}

export function buildDesignedPairPrimers({
    pair,
    sequenceName,
    sequenceLength,
    circular,
    sequenceType,
    tmSettings,
}: {
    pair: NonNullable<PrimerDesignResponse['pairs']>[number];
    sequenceName: string;
    sequenceLength: number;
    circular: boolean;
    sequenceType: 'dna' | 'rna';
    tmSettings: PrimerTmSettings;
}): Primer[] {
    const prefix = sequenceName.replace(/\s+/g, '_');
    const stamp = Date.now().toString(36);
    const forwardPrimer: Primer = {
        id: `primer_${stamp}_f_${pair.rank}`,
        name: `${prefix}_F${pair.rank}`,
        sequence: pair.forward.sequence,
        sequenceType,
        start: pair.forward.start,
        end: pair.forward.end,
        strand: 1,
        tm: pair.forward.tm,
        gc_percent: pair.forward.gc_percent,
        tm_algorithm: tmSettings.algorithm,
        tm_salt_correction: tmSettings.salt_correction,
        tm_settings: tmSettings,
    };
    const reversePrimer: Primer = {
        id: `primer_${stamp}_r_${pair.rank}`,
        name: `${prefix}_R${pair.rank}`,
        sequence: pair.reverse.sequence,
        sequenceType,
        start: pair.reverse.start,
        end: pair.reverse.end,
        strand: -1,
        tm: pair.reverse.tm,
        gc_percent: pair.reverse.gc_percent,
        tm_algorithm: tmSettings.algorithm,
        tm_salt_correction: tmSettings.salt_correction,
        tm_settings: tmSettings,
    };
    return [forwardPrimer, reversePrimer].map(primer => ({
        ...primer,
        ...canonicalizePrimerPlacement(primer, sequenceLength, circular),
    }));
}

export function buildManualOrPinnedPrimer({
    primerName,
    cleanedPrimer,
    sequenceTypeForPrimer,
    binding,
    isReverse,
    usePinnedPlacement,
    selectionPrimerDraft,
    pinnedPrepared,
    effectiveTmResult,
    annealSequence,
    tmSettings,
    sequenceLength,
    circular,
}: {
    primerName: string;
    cleanedPrimer: string;
    sequenceTypeForPrimer: 'dna' | 'rna';
    binding: { start: number; end: number };
    isReverse: boolean;
    usePinnedPlacement: boolean;
    selectionPrimerDraft: SelectionPrimerDraft | null;
    pinnedPrepared: ReturnType<typeof prepareSelectionPrimer> | null;
    effectiveTmResult: PrimerTmResult | null;
    annealSequence: string;
    tmSettings: PrimerTmSettings;
    sequenceLength: number;
    circular: boolean;
}): Primer {
    const rawPrimer: Primer = usePinnedPlacement && selectionPrimerDraft && pinnedPrepared
        ? buildSelectionPrimer({
            id: `primer_${Date.now()}`,
            name: primerName,
            snapshot: selectionPrimerDraft.snapshot,
            prepared: pinnedPrepared,
            tm: effectiveTmResult?.tm ?? undefined,
            gcPercent: effectiveTmResult?.gc_percent ?? calculateGcPercent(annealSequence),
            tmAlgorithm: effectiveTmResult?.algorithm,
            tmSaltCorrection: effectiveTmResult?.salt_correction,
            tmSettings,
        })
        : {
            id: `primer_${Date.now()}`,
            name: primerName,
            sequence: cleanedPrimer,
            sequenceType: sequenceTypeForPrimer,
            start: binding.start,
            end: binding.end,
            strand: isReverse ? -1 : 1,
            tm: effectiveTmResult?.tm ?? undefined,
            gc_percent: effectiveTmResult?.gc_percent ?? calculateGcPercent(annealSequence),
            tm_algorithm: effectiveTmResult?.algorithm,
            tm_salt_correction: effectiveTmResult?.salt_correction,
            tm_settings: tmSettings,
        };
    return { ...rawPrimer, ...canonicalizePrimerPlacement(rawPrimer, sequenceLength, circular) };
}

export function buildLibrarySequencePrimer({
    name,
    sequence,
    sequenceType,
    binding,
    bindingStrand,
    liveTmResult,
    annealSequence,
    tmSettings,
    sequenceLength,
    circular,
}: {
    name: string;
    sequence: string;
    sequenceType?: 'dna' | 'rna';
    binding: { start: number; end: number };
    bindingStrand?: number | null;
    liveTmResult: PrimerTmResult | null;
    annealSequence: string;
    tmSettings: PrimerTmSettings;
    sequenceLength: number;
    circular: boolean;
}): Primer {
    const rawPrimer: Primer = {
        id: `primer_${Date.now()}`,
        name,
        sequence,
        sequenceType: sequenceType || inferSequenceTypeFromSequence(sequence),
        start: binding.start,
        end: binding.end,
        strand: (bindingStrand === -1 ? -1 : 1) as 1 | -1,
        tm: liveTmResult?.tm ?? undefined,
        gc_percent: liveTmResult?.gc_percent ?? calculateGcPercent(annealSequence),
        tm_algorithm: liveTmResult?.algorithm,
        tm_salt_correction: liveTmResult?.salt_correction,
        tm_settings: tmSettings,
    };
    return { ...rawPrimer, ...canonicalizePrimerPlacement(rawPrimer, sequenceLength, circular) };
}
