import { useMemo } from 'react';

export interface TypeIisEnzymeMotif {
    name: string;
    motif: string;
    revComp: string;
}

export const TYPE_IIS_LINTER_ENZYMES: readonly TypeIisEnzymeMotif[] = [
    { name: 'BsaI', motif: 'GGTCTC', revComp: 'GAGACC' },
    { name: 'BsmBI', motif: 'CGTCTC', revComp: 'GAGACG' },
    { name: 'BbsI', motif: 'GAAGAC', revComp: 'GTCTTC' },
    { name: 'SapI', motif: 'GCTCTTC', revComp: 'GAAGAGC' },
] as const;

export interface TypeIisSiteHit {
    enzyme: string;
    motif: string;
    count: number;
    positions1Based: number[];
}

export function scanInternalTypeIisSites(sequence: string, circular: boolean): TypeIisSiteHit[] {
    const clean = sequence.toUpperCase().replace(/[^ACGTU]/g, '').replace(/U/g, 'T');
    if (!clean) return [];
    const len = clean.length;

    return TYPE_IIS_LINTER_ENZYMES.map(({ name, motif, revComp }) => {
        const motifLen = motif.length;
        if (len < motifLen) {
            return { enzyme: name, motif, count: 0, positions1Based: [] };
        }
        const searchStr = circular ? clean + clean.slice(0, motifLen - 1) : clean;
        const limit = circular ? len : len - motifLen + 1;
        const positions = new Set<number>();

        for (let i = 0; i < limit; i += 1) {
            const slice = searchStr.slice(i, i + motifLen);
            if (slice === motif || slice === revComp) {
                positions.add(i + 1);
            }
        }

        const sorted = Array.from(positions).sort((a, b) => a - b);
        return {
            enzyme: name,
            motif,
            count: sorted.length,
            positions1Based: sorted,
        };
    });
}

export interface CanvasBioLinterBarProps {
    sequence: string;
    sequenceType: 'dna' | 'rna' | 'protein';
    circular: boolean;
    onOpenCloningStudio: () => void;
}

export function CanvasBioLinterBar({
    sequence,
    sequenceType,
    circular,
    onOpenCloningStudio,
}: CanvasBioLinterBarProps) {
    const hits = useMemo(
        () => (sequenceType === 'dna' && sequence ? scanInternalTypeIisSites(sequence, circular) : []),
        [circular, sequence, sequenceType],
    );

    if (sequenceType !== 'dna' || !sequence) {
        return null;
    }

    const withSites = hits.filter((hit) => hit.count > 0);
    const totalSites = withSites.reduce((sum, hit) => sum + hit.count, 0);

    return (
        <div
            data-canvas-bio-linter="true"
            role="status"
            aria-label="Advisory Type IIS site scan"
            className="flex flex-wrap items-center justify-between gap-2 border-b px-3 py-1.5 text-xs"
            style={{
                backgroundColor: 'var(--bg-secondary, rgba(15, 23, 42, 0.85))',
                borderColor: 'var(--border-primary, #334155)',
                color: 'var(--text-primary, #cbd5e1)',
            }}
        >
            <div className="flex flex-wrap items-center gap-2">
                <span className="font-semibold uppercase tracking-wider text-[10px] text-slate-400">
                    Type IIS Advisory
                </span>
                {totalSites === 0 ? (
                    <span className="inline-flex items-center gap-1 rounded-full border border-emerald-700/60 bg-emerald-950/50 px-2 py-0.5 text-[11px] text-emerald-300">
                        Golden Gate clear (0 internal BsaI / BsmBI / BbsI / SapI sites)
                    </span>
                ) : (
                    <div className="flex flex-wrap items-center gap-1.5">
                        {withSites.map((hit) => (
                            <span
                                key={hit.enzyme}
                                data-linter-enzyme={hit.enzyme}
                                title={`Positions (1-based): ${hit.positions1Based.slice(0, 12).join(', ')}${hit.positions1Based.length > 12 ? '…' : ''}`}
                                className="inline-flex items-center gap-1 rounded-full border border-amber-600/60 bg-amber-950/50 px-2 py-0.5 text-[11px] text-amber-200"
                            >
                                <strong>{hit.enzyme}</strong>
                                <span>{hit.count}×</span>
                            </span>
                        ))}
                        {hits.filter((hit) => hit.count === 0).map((hit) => (
                            <span
                                key={hit.enzyme}
                                data-linter-enzyme={hit.enzyme}
                                className="inline-flex items-center gap-1 rounded-full border border-emerald-800/50 bg-emerald-950/30 px-2 py-0.5 text-[11px] text-emerald-300/80"
                            >
                                {hit.enzyme} 0×
                            </span>
                        ))}
                    </div>
                )}
            </div>

            <button
                type="button"
                onClick={onOpenCloningStudio}
                className="rounded-md border border-indigo-500/60 bg-indigo-950/50 px-2.5 py-1 text-[11px] font-medium text-indigo-200 transition-colors hover:bg-indigo-800/60"
            >
                Open Cloning Studio
            </button>
        </div>
    );
}

export default CanvasBioLinterBar;
