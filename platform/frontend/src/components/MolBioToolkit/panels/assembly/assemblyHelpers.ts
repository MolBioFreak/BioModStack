import { digestFragmentEnds } from '../../../../lib/digestAssemblyTransfer';
import type { RestrictionDigestFragment } from '../../../../lib/restrictionAnalysis';
import {
    type AssemblyFragmentEnd,
    type AssemblyFragmentInput,
    type AssemblyOperationResponse,
    type DnaWeaverPlanResponse,
    type EndOperationName,
    type SequenceFeature,
} from '../../../../lib/api';
import { buildAssemblyReloadOperationParams } from '../../../../lib/goldenGateAuthority';
import type { SequenceData, SelectionInfo } from '../../types';

export interface AssemblyPanelProps {
    transferredFragments?: AssemblyFragmentInput[] | null;
    sequenceData: SequenceData;
    selection: SelectionInfo | null;
    selectedSequenceId: string | null;
    onLoadProduct: (sequenceData: SequenceData, savedSequenceId?: string | null) => void;
    onLoadSavedWorkup: (savedSequenceId: string) => Promise<void> | void;
}

export type AssemblyMode = 'ligation' | 'gibson' | 'golden_gate';
export type GibsonWorkflow = 'plan' | 'design' | 'validate';

export const savedWorkupsKey = ['molbio-saved-gibson-workups'] as const;
export const goldenGateOptionsKey = ['molbio-golden-gate-options'] as const;

export const END_OPERATIONS: Array<[EndOperationName, string]> = [
    ['fill_in', 'Fill in 5′ overhang'],
    ['remove_3_overhang', 'Remove 3′ overhang'],
    ['remove_5_overhang_nuclease', 'Remove 5′ overhang (nuclease)'],
    ['phosphorylate', 'Phosphorylate 5′'],
    ['dephosphorylate', 'Dephosphorylate 5′'],
];

export function nextFragmentId(): string {
    return `asm_${Math.random().toString(36).slice(2, 9)}`;
}

export function selectionSequence(
    sequenceData: SequenceData,
    selection: SelectionInfo | null,
): { sequence: string; start: number; end: number; wrapsOrigin: boolean } | null {
    if (!selection || selection.start === selection.end) {
        return null;
    }
    const seq = sequenceData.sequence;
    const rawStart = selection.start;
    const rawEnd = selection.end;
    const start = Math.max(0, Math.min(rawStart, seq.length));
    const end = Math.max(0, Math.min(rawEnd, seq.length));

    if (!sequenceData.circular || start < end) {
        return {
            sequence: seq.slice(start, end),
            start: Math.min(start, end),
            end: Math.max(start, end),
            wrapsOrigin: false,
        };
    }

    return {
        sequence: seq.slice(start) + seq.slice(0, end),
        start,
        end,
        wrapsOrigin: true,
    };
}

export function defaultEnds(mode: AssemblyMode): { left_end?: AssemblyFragmentEnd; right_end?: AssemblyFragmentEnd } {
    if (mode === 'gibson') {
        return {};
    }
    if (mode === 'golden_gate') {
        return {
            left_end: { type: 'sticky_5', overhang: '' },
            right_end: { type: 'sticky_5', overhang: '' },
        };
    }
    return {
        left_end: { type: 'blunt', overhang: '' },
        right_end: { type: 'blunt', overhang: '' },
    };
}

export function fragmentFromSequence(
    source: {
        id?: string | null;
        sourceName?: string;
        name: string;
        sequence: string;
        role?: string;
        sourceStart?: number;
        sourceEnd?: number;
        wrapsOrigin?: boolean;
        digestFragment?: RestrictionDigestFragment;
        features?: SequenceFeature[];
    },
    mode: AssemblyMode,
): AssemblyFragmentInput {
    return {
        id: nextFragmentId(),
        name: source.name,
        sequence: source.sequence,
        orientation: 'forward',
        circular: false,
        role: source.role,
        source_sequence_id: source.id || undefined,
        source_name: source.sourceName,
        source_start: source.sourceStart,
        source_end: source.sourceEnd,
        source_wraps_origin: source.wrapsOrigin,
        ...(source.features ? { features: source.features } : {}),
        ...(source.digestFragment ? {
            ...digestFragmentEnds(source.digestFragment),
            metadata: { digest_fragment: source.digestFragment },
        } : defaultEnds(mode)),
    };
}

/** Enzymes that made the fragment ends (digest transfer / cloning proposals); undefined when none are recorded. */
export function observedEnzymes(fragments: AssemblyFragmentInput[]): string[] | undefined {
    const names = new Set<string>();
    for (const fragment of fragments) {
        const ends = (fragment.metadata as { end_enzymes?: { left?: string[]; right?: string[] } } | null | undefined)?.end_enzymes;
        for (const name of [...(ends?.left ?? []), ...(ends?.right ?? [])]) names.add(name);
    }
    return names.size ? [...names] : undefined;
}

export function sealedLabel(sealed: string | undefined): string {
    if (sealed === 'both') return 'joined, sealed';
    if (sealed === 'one_strand') return 'joined, nicked';
    if (sealed === 'none') return 'joined, not sealed';
    return 'joined, ligation chemistry not established';
}

export type SavedWorkupRecord = Record<string, unknown>;

export function asWorkupRecord(value: unknown): SavedWorkupRecord | null {
    return value !== null && typeof value === 'object' && !Array.isArray(value)
        ? value as SavedWorkupRecord
        : null;
}

export function asWorkupRecords(value: unknown): SavedWorkupRecord[] {
    return Array.isArray(value)
        ? value.map(asWorkupRecord).filter((item): item is SavedWorkupRecord => item !== null)
        : [];
}

export function workupText(value: unknown, fallback = '—'): string {
    return typeof value === 'string' || typeof value === 'number' ? String(value) : fallback;
}

export function workupPreparation(fragment: SavedWorkupRecord): string {
    const metadata = asWorkupRecord(fragment.metadata);
    const preparation = fragment.preparation ?? metadata?.preparation;
    const procurement = fragment.procurement ?? metadata?.procurement;
    if (preparation === 'ready_linear') {
        return procurement === 'vendor_purchase' || metadata?.vendor_purchase === 'full_fragment' ? 'Vendor-ready linear' : 'Ready linear';
    }
    return preparation === 'pcr' ? 'PCR' : 'Unspecified preparation';
}

export function downloadDnaWeaverVendorOrder(
    dnaWeaverPlan: DnaWeaverPlanResponse,
    baseName: string,
    format: 'fasta' | 'csv',
): void {
    const safeName = (baseName || 'dnaweaver-order').replace(/[^A-Za-z0-9._-]+/g, '_');
    const content = format === 'fasta'
        ? `${dnaWeaverPlan.ordered_fragments.map((fragment, index) => `>${fragment.name || `fragment_${index + 1}`}|length=${fragment.sequence.length}|sequence_sha256=${fragment.sequence_sha256}|plan_sha256=${dnaWeaverPlan.plan_checksum}\n${fragment.sequence}`).join('\n')}\n`
        : `order,name,length,source_core_start,source_core_end,terminal_overlap_length,sequence_sha256,sequence,plan_checksum\n${dnaWeaverPlan.ordered_fragments.map((fragment, index) => {
            const metadata = fragment.metadata ?? {};
            return [index + 1, fragment.name, fragment.sequence.length, metadata.source_core_start, metadata.source_core_end, metadata.terminal_overlap_length, fragment.sequence_sha256, fragment.sequence, dnaWeaverPlan.plan_checksum]
                .map((value) => `"${String(value ?? '').replace(/"/g, '""')}"`).join(',');
        }).join('\n')}\n`;
    const blob = new Blob([content], { type: format === 'fasta' ? 'text/plain' : 'text/csv' });
    const url = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = url;
    anchor.download = `${safeName}.${format === 'fasta' ? 'fasta' : 'csv'}`;
    anchor.click();
    URL.revokeObjectURL(url);
}

export function buildLoadedProductSequenceData(
    result: AssemblyOperationResponse,
    mode: AssemblyMode,
    saveName: string,
    saveDescription: string,
    fallbackName: string,
): SequenceData {
    const savedSequence = result.saved_sequence;
    const name = result.saved_sequence?.name || saveName.trim() || `${fallbackName} ${mode.replace('_', ' ')}`;
    return {
        name,
        description: savedSequence?.description || saveDescription || `Derived ${mode.replace('_', ' ')} product`,
        sequence: result.product.sequence,
        circular: result.product.circular,
        sequenceType: 'dna',
        features: (savedSequence?.features ?? []).map(f => ({ ...f, strand: f.strand === -1 ? -1 as const : 1 as const })),
        primers: (savedSequence?.primers ?? []).map(p => ({ ...p, sites: p.sites?.map(s => ({ ...s, strand: s.strand === -1 ? -1 as const : 1 as const })), strand: p.strand === -1 ? -1 as const : 1 as const })),
        translations: [],
        analysisTracks: [],
        parentId: savedSequence?.parent_id ?? null,
        operation: savedSequence?.operation ?? result.product.mode,
        operationParams: savedSequence?.operation_params ?? buildAssemblyReloadOperationParams(result.product),
        version: savedSequence?.version ?? 1,
    };
}
