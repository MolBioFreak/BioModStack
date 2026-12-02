import {
    formatAlignmentReadSummary,
    type AlignmentRead,
    type AlignmentReadFilterPreset,
    type AlignmentSession,
} from '../../../lib/ngsAlignmentSession';

interface ReadLocusSectionProps {
    busy: boolean;
    alignmentSession: AlignmentSession | null;
    readFilterPreset: AlignmentReadFilterPreset;
    onReadFilterPresetChange: (value: AlignmentReadFilterPreset) => void;
    readSearch: string;
    onReadSearchChange: (value: string) => void;
    contig: string;
    onContigChange: (value: string) => void;
    start: string;
    onStartChange: (value: string) => void;
    end: string;
    onEndChange: (value: string) => void;
    readId: string;
    onReadIdChange: (value: string) => void;
    selectedRead: AlignmentRead | null;
    onSelectRead: (read: AlignmentRead) => void;
    eligibleReads: AlignmentRead[];
    filteredEligibleReads: AlignmentRead[];
    onLoadLocusReads: () => void;
    onMoveRead: (delta: number) => void;
    onLocateRead: () => void;
    onOpenMappedLocus: () => void;
    onInspectExactRead: () => void;
}

export function ReadLocusSection({
    busy,
    alignmentSession,
    readFilterPreset,
    onReadFilterPresetChange,
    readSearch,
    onReadSearchChange,
    contig,
    onContigChange,
    start,
    onStartChange,
    end,
    onEndChange,
    readId,
    onReadIdChange,
    selectedRead,
    onSelectRead,
    eligibleReads,
    filteredEligibleReads,
    onLoadLocusReads,
    onMoveRead,
    onLocateRead,
    onOpenMappedLocus,
    onInspectExactRead,
}: ReadLocusSectionProps) {
    return (
        <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)]/40 p-2 space-y-2">
            <div className="flex items-center justify-between gap-2">
                <h3 className="text-xs font-semibold">Read and locus</h3>
                <button type="button" onClick={onLoadLocusReads} disabled={busy || !alignmentSession?.ready} className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs disabled:opacity-40">Reads in locus</button>
            </div>
            <div className="grid grid-cols-1 gap-1 sm:grid-cols-[150px_1fr]">
                <select aria-label="Read filter preset" value={readFilterPreset} onChange={(event) => onReadFilterPresetChange(event.target.value as AlignmentReadFilterPreset)} className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs">
                    <option value="all">All eligible reads</option>
                    <option value="clean">Clean reads</option>
                    <option value="substitution_rich">Reference-substitution-rich reads</option>
                    <option value="indels_gaps">Indels and gaps</option>
                    <option value="clipped">Clipped reads</option>
                </select>
                <input aria-label="Search eligible reads" value={readSearch} onChange={(event) => onReadSearchChange(event.target.value)} placeholder="Search loaded reads" className="min-w-0 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs" />
            </div>
            <div className="grid grid-cols-[minmax(0,1fr)_88px_88px] gap-2">
                <label className="flex min-w-0 flex-col gap-0.5 text-[11px] text-[var(--text-secondary)]">Contig
                    <input value={contig} onChange={(event) => onContigChange(event.target.value)} placeholder="Reference contig" className="min-w-0 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" /></label>
                <label className="flex flex-col gap-0.5 text-[11px] text-[var(--text-secondary)]">Start
                    <input value={start} onChange={(event) => onStartChange(event.target.value)} inputMode="numeric" placeholder="Start" className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" /></label>
                <label className="flex flex-col gap-0.5 text-[11px] text-[var(--text-secondary)]">End
                    <input value={end} onChange={(event) => onEndChange(event.target.value)} inputMode="numeric" placeholder="End" className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]" /></label>
            </div>
            <div className="flex flex-wrap gap-1">
                <button type="button" onClick={() => onMoveRead(-1)} disabled={filteredEligibleReads.length === 0} className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs disabled:opacity-40">Previous eligible read</button>
                <button type="button" onClick={() => onMoveRead(1)} disabled={filteredEligibleReads.length === 0} className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs disabled:opacity-40">Next eligible read</button>
                <button type="button" onClick={onLocateRead} disabled={!selectedRead} className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs disabled:opacity-40">Locate read in IGV</button>
                <button type="button" onClick={onOpenMappedLocus} className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs">Show region in IGV</button>
            </div>
            <div role="listbox" aria-label="Eligible reads" className="max-h-48 space-y-1 overflow-y-auto rounded border border-[var(--border-primary)] p-1">
                {filteredEligibleReads.map((read) => (
                    <button key={read.read_id} type="button" role="option" aria-selected={read.read_id === readId.trim()} onClick={() => onSelectRead(read)} className={`block w-full rounded px-2 py-1 text-left text-xs ${read.read_id === readId.trim() ? 'bg-[color-mix(in_srgb,var(--accent-primary)_20%,transparent)] text-[var(--accent-primary)]' : 'hover:bg-[var(--bg-secondary)]'}`}>
                        <span className="block font-medium">{formatAlignmentReadSummary(read)}</span>
                        <span className="block truncate text-[var(--text-muted)]">{read.contig}:{read.start_1based} · {read.strand}</span>
                    </button>
                ))}
                {eligibleReads.length > 0 && filteredEligibleReads.length === 0 && <div className="px-2 py-3 text-center text-xs text-[var(--text-muted)]">No loaded reads match this filter.</div>}
                {eligibleReads.length === 0 && <div className="px-2 py-3 text-center text-xs text-[var(--text-muted)]">Click a read in IGV or load reads in the current locus.</div>}
            </div>
            <details>
                <summary className="cursor-pointer text-xs text-[var(--text-secondary)]">Find a read by ID</summary>
                <div className="mt-1 grid grid-cols-[1fr_auto] gap-1">
                    <input value={readId} onChange={(event) => onReadIdChange(event.target.value)} placeholder="Exact read ID" className="min-w-0 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs font-mono" />
                    <button type="button" onClick={onInspectExactRead} disabled={busy || !alignmentSession?.ready || !readId.trim()} className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs disabled:opacity-40">Resolve</button>
                </div>
            </details>
            {selectedRead && (
                <div className="rounded bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-secondary)]">
                    <code className="text-[var(--text-primary)]">{selectedRead.read_id}</code> · {selectedRead.contig || 'unmapped'}:{selectedRead.start_1based ?? 'n/a'} · {selectedRead.strand} · MAPQ {selectedRead.mapq ?? 'n/a'}
                </div>
            )}
        </section>
    );
}
