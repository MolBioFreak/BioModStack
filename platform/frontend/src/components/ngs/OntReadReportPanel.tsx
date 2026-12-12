import { InspectablePlot } from '../InspectablePlot';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../lib/api';
import { describeNgsError, withAlignmentAccessRecovery } from '../../lib/ngsAlignmentSession';
import { OntReadSquigglePanel } from './OntReadSquigglePanel';

export interface OntReadReport {
    schema: 'bms.ngs.read-report.v1';
    report_version?: number;
    source_bam_sha256?: string | null;
    source_artifact: { artifact_id: string | null; kind: string | null; filename: string | null; sha256: string | null; size_bytes: number | null; url: string | null };
    truncated_at_reads: number | null;
    reads: number;
    total_bases: number;
    mean_read_length_bp: number;
    n50_read_length_bp: number;
    longest_read_bp: number;
    mean_qscore: number | null;
    unweighted_mean_qscore?: number | null;
    qscore_method?: string;
    median_qscore: number | null;
    reads_q10_or_better: number;
    reads_q20_or_better: number;
    read_length_histogram: { bin_width_bp: number; bins: Array<{ start_bp: number; end_bp_exclusive: number; read_count: number; base_count: number }> };
    alignment: {
        aligned: boolean; mapped_reads: number; unmapped_reads: number; secondary_records: number; supplementary_records: number;
        references: Array<{ name: string; length: number }>; reads_per_reference: Record<string, number>;
        reference_count?: number; references_with_reads?: number; reference_list_limit?: number;
    };
    move_tagged_reads: number;
    /** Dorado's per-read poly(A) estimate; absent when the run did not ask for it. */
    poly_a?: {
        source: string; reads: number; estimated_reads: number; no_estimate_reads: number; zero_length_reads: number; reads_without_tag: number;
        median_tail_nt: number | null; mean_tail_nt: number | null; longest_tail_nt: number | null;
        histogram: { bin_width_nt: number; bins: Array<{ start_nt: number; end_nt_exclusive: number; read_count: number }> };
    } | null;
    /** Whether the quick squiggle can read this run's own POD5 and basecall BAM. */
    quick_squiggle?: { available: boolean; reason: string | null };
    molecule_type?: 'dna' | 'rna';
    modifications: {
        probability_threshold: number;
        method?: { source: string; population: string; denominator: string; filter: string };
        by_code: Array<{ code: string; called_sites: number; modified_sites: number; reads: number; modified_fraction: number }>;
        by_motif?: Array<{ code: string; motif: string; called_sites: number; modified_sites: number; modified_fraction: number }>;
    };
    programs: Array<{ id: string; program: string; version: string; command: string }>;
    read_groups: Array<{ id: string; basecall_model: string }>;
}

/** Dam (6mA at GATC) and Dcm (5mC at CCWGG) sites below this are read as unmethylated; methylated hosts sit near 100%. */
export const METHYLATED_FRACTION_CUTOFF = 0.05;

export function fetchOntReadReport(jobId: string): Promise<OntReadReport> {
    return withAlignmentAccessRecovery(jobId, async () => {
        const response = await api.get<OntReadReport>(`/api/jobs/${encodeURIComponent(jobId)}/ngs-read-report`);
        if (response.data?.schema !== 'bms.ngs.read-report.v1') throw new Error('Unexpected read report shape.');
        return response.data;
    });
}

const pct = (value: number, digits = 1) => `${(value * 100).toFixed(digits)}%`;
const n = (value: number | null | undefined, suffix = '') => (value == null ? '—' : `${value.toLocaleString()}${suffix}`);

function basecallModel(report: OntReadReport): string {
    const description = report.read_groups[0]?.basecall_model ?? '';
    const model = /basecall_model=(\S+)/.exec(description)?.[1];
    const mods = /modbase_models=(\S+)/.exec(description)?.[1];
    return [model, mods ? `mods: ${mods.split(',').join(', ')}` : ''].filter(Boolean).join(' · ') || '—';
}

/** Report for basecalled/analysed reads when no plasmid verification package exists. */
export function OntReadReportPanel({ jobId, onOpenSignal }: { jobId: string; onOpenSignal?: () => void }) {
    const query = useQuery({ queryKey: ['ngs-read-report', jobId], queryFn: () => fetchOntReadReport(jobId), retry: false, staleTime: 60_000 });
    if (query.isLoading) return <p className="text-sm text-[var(--text-secondary)]">Reading the run's BAM…</p>;
    if (query.isError) return <p role="alert" className="text-sm text-[var(--warning)]">Read report unavailable: {describeNgsError(query.error, 'the reads BAM could not be summarised.')}</p>;
    const report = query.data!;
    const align = report.alignment;
    const bins = report.read_length_histogram.bins;
    // Past the read cap every figure covers only the first reads in file order.
    const capped = Boolean(report.truncated_at_reads);
    // The quick viewer is offered only when it can read its own POD5; otherwise the workbench is the way in.
    const quickSquiggle = report.move_tagged_reads > 0 && report.quick_squiggle?.available === true;
    const listedReferences = Object.keys(align.reads_per_reference).length;
    const referencesWithReads = align.references_with_reads ?? listedReferences;
    const cards: Array<[string, string, string]> = [
        ['Reads', n(report.reads), report.truncated_at_reads ? `first ${n(report.truncated_at_reads)} primary reads in file order` : 'primary records'],
        ['Yield', n(report.total_bases, ' bp'), 'sum of read lengths'],
        ['Read N50', n(report.n50_read_length_bp, ' bp'), `mean ${n(Math.round(report.mean_read_length_bp))} · max ${n(report.longest_read_bp)}`],
        ['Mean Q', report.mean_qscore == null ? '—' : report.mean_qscore.toFixed(1), `median ${report.median_qscore?.toFixed(1) ?? '—'}`],
        ['≥Q10 / ≥Q20', report.reads ? `${pct(report.reads_q10_or_better / report.reads, 0)} / ${pct(report.reads_q20_or_better / report.reads, 0)}` : '—', 'share of reads'],
        ['Mapped', align.aligned ? `${n(align.mapped_reads)} / ${n(report.reads)}` : 'not aligned', align.aligned ? `${align.reference_count ?? align.references.length} reference contig(s)` : 'no reference supplied'],
        ['Move tables', n(report.move_tagged_reads), !report.move_tagged_reads ? 'enable "emit moves" for squiggles'
            : quickSquiggle ? 'squiggles below' : onOpenSignal ? 'open in the signal workbench' : 'no raw signal on this run'],
    ];
    return (
        <div className="space-y-3" data-testid="ont-read-report">
            <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                <div className="flex flex-wrap items-start justify-between gap-2">
                    <div>
                        <h4 className="text-sm font-semibold text-[var(--text-primary)]">Read report</h4>
                        <p className="text-xs text-[var(--text-secondary)]">From <span className="font-mono">{report.source_artifact.filename ?? 'reads BAM'}</span> · {basecallModel(report)}</p>
                    </div>
                    <div className="flex gap-2">
                        {report.source_artifact.url && <a href={report.source_artifact.url} download className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs">Download BAM</a>}
                        {onOpenSignal && report.move_tagged_reads > 0 && <button type="button" onClick={onOpenSignal} className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs">Open squiggles</button>}
                    </div>
                </div>
                <div className="mt-2 grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-7" aria-label="Read summary">
                    {cards.map(([label, value, detail]) => (
                        <div key={label} className="rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-3 py-2">
                            <div className="text-[11px] text-[var(--text-secondary)]">{label}{capped ? ' (capped)' : ''}</div>
                            <div className="font-mono text-sm text-[var(--text-primary)]">{value}</div>
                            <div className="mt-1 text-[9px] leading-tight text-[var(--text-secondary)]">{detail}</div>
                        </div>
                    ))}
                </div>
            </section>

            {report.modifications.by_code.length > 0 && (
                <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3" aria-label="Modification calls">
                    <h4 className="text-sm font-semibold text-[var(--text-primary)]">Modification calls</h4>
                    <p className="mt-1 text-xs text-[var(--text-secondary)]" data-testid="modification-method">
                        Counted per read from the {report.modifications.method?.source ?? 'read MM/ML tags'}: a base counts as modified at P(modified) ≥ {report.modifications.probability_threshold}.
                        {' '}Population: {report.modifications.method?.population ?? 'primary reads'}. Denominator: {report.modifications.method?.denominator ?? 'called bases'}. Filter: {report.modifications.method?.filter ?? 'none'}.
                        {' '}These are read-site tallies, not modkit's per-reference-position estimates.
                    </p>
                    {(report.modifications.by_motif ?? []).length > 0 && (
                        <>
                            <p className="mt-1 text-xs text-[var(--text-secondary)]">Host methylation, scored at its motif (P(modified) ≥ {report.modifications.probability_threshold}). Below {pct(METHYLATED_FRACTION_CUTOFF, 0)} the template is read as unmethylated.</p>
                            <table className="mt-2 w-full text-xs" aria-label="Methylation by motif">
                                <thead><tr className="border-b border-[var(--border-primary)] text-left text-[var(--text-secondary)]">
                                    <th className="px-2 py-1">Methylase</th><th className="px-2 py-1">Sites called</th><th className="px-2 py-1">Modified</th><th className="px-2 py-1">Call</th>
                                </tr></thead>
                                <tbody>
                                    {report.modifications.by_motif!.map(row => {
                                        const methylase = row.motif === 'GATC' ? 'Dam' : row.motif === 'CCWGG' ? 'Dcm' : row.motif;
                                        const few = row.called_sites < 20;
                                        return (
                                            <tr key={`${row.code}@${row.motif}`} className="border-b border-[var(--border-primary)]/40" data-motif-code={`${row.code}@${row.motif}`}>
                                                <td className="px-2 py-1">{methylase} <span className="font-mono text-[var(--text-secondary)]">{row.code} at {row.motif}</span></td>
                                                <td className="px-2 py-1 font-mono">{n(row.called_sites)}</td>
                                                <td className="px-2 py-1 font-mono">{pct(row.modified_fraction, 1)}</td>
                                                <td className="px-2 py-1">{few ? 'too few sites' : row.modified_fraction >= METHYLATED_FRACTION_CUTOFF ? 'methylated' : 'not methylated'}</td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </>
                    )}
                    <p className="mt-3 text-xs text-[var(--text-secondary)]">All called sites, any context. Whole-read fractions are diluted by unmotivated bases and are not a methylation call.</p>
                    <table className="mt-1 w-full text-xs">
                        <thead><tr className="border-b border-[var(--border-primary)] text-left text-[var(--text-secondary)]">
                            <th className="px-2 py-1">Modification</th><th className="px-2 py-1">Called sites</th><th className="px-2 py-1">Modified</th><th className="px-2 py-1">Fraction</th><th className="px-2 py-1">Reads</th>
                        </tr></thead>
                        <tbody>
                            {report.modifications.by_code.map(row => (
                                <tr key={row.code} className="border-b border-[var(--border-primary)]/40" data-mod-code={row.code}>
                                    <td className="px-2 py-1 font-mono">{row.code}</td>
                                    <td className="px-2 py-1 font-mono">{n(row.called_sites)}</td>
                                    <td className="px-2 py-1 font-mono">{n(row.modified_sites)}</td>
                                    <td className="px-2 py-1 font-mono">{pct(row.modified_fraction, 2)}</td>
                                    <td className="px-2 py-1 font-mono">{n(row.reads)}</td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </section>
            )}

            {report.poly_a && (
                <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3" aria-label="Poly(A) tail length" data-testid="poly-a-result">
                    <div className="flex flex-wrap items-start justify-between gap-2">
                        <div>
                            <h4 className="text-sm font-semibold text-[var(--text-primary)]">Poly(A) tail length{capped ? ' (capped)' : ''}</h4>
                            <p className="text-xs text-[var(--text-secondary)]">One value per read, from Dorado.</p>
                        </div>
                        <a href={`/api/jobs/${encodeURIComponent(jobId)}/ngs-read-report?poly_a_tsv=true`} download="poly_a_tail_lengths.tsv" className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs">Per-read values (TSV)</a>
                    </div>
                    <div className="mt-2 grid grid-cols-1 gap-2 md:grid-cols-3">
                        {([
                            ['Reads with an estimate', n(report.poly_a.estimated_reads), `of ${n(report.poly_a.reads)} reads`],
                            ['No estimate', n(report.poly_a.no_estimate_reads), report.poly_a.reads_without_tag ? `counted apart from zero · ${n(report.poly_a.reads_without_tag)} reads carry no value` : 'counted apart from zero'],
                            ['Median tail', report.poly_a.median_tail_nt == null ? '—' : n(report.poly_a.median_tail_nt), report.poly_a.mean_tail_nt == null ? 'nt' : `nt · mean ${report.poly_a.mean_tail_nt} · longest ${n(report.poly_a.longest_tail_nt)}`],
                        ] as Array<[string, string, string]>).map(([label, value, detail]) => (
                            <div key={label} className="rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-3 py-2">
                                <div className="text-[11px] text-[var(--text-secondary)]">{label}</div>
                                <div className="font-mono text-sm text-[var(--text-primary)]">{value}</div>
                                <div className="mt-1 text-[9px] leading-tight text-[var(--text-secondary)]">{detail}</div>
                            </div>
                        ))}
                    </div>
                    {report.poly_a.histogram.bins.length > 0 && (
                        <InspectablePlot
                            figureLabel="Poly(A) tail length distribution"
                            data={[{ type: 'bar', name: 'Reads', x: report.poly_a.histogram.bins.map(bin => (bin.start_nt + bin.end_nt_exclusive) / 2), y: report.poly_a.histogram.bins.map(bin => bin.read_count), width: report.poly_a.histogram.bin_width_nt, marker: { color: '#55a7ff' } }]}
                            layout={{
                                xaxis: { title: { text: 'Tail length (nt)' } }, yaxis: { title: { text: 'Reads' } },
                                margin: { l: 62, r: 20, t: 16, b: 56 }, height: 260, showlegend: false,
                                paper_bgcolor: 'rgba(0,0,0,0)', plot_bgcolor: 'rgba(0,0,0,0)', font: { color: '#b8c4d8' },
                            }}
                            config={{ responsive: true, displaylogo: false }}
                            useResizeHandler
                            style={{ width: '100%', height: '260px' }}
                        />
                    )}
                </section>
            )}
            <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                <h4 className="text-sm font-semibold text-[var(--text-primary)]">Read-length distribution</h4>
                <InspectablePlot
                    figureLabel="Read-length distribution"
                    data={[
                        { type: 'bar', name: 'Reads', x: bins.map(bin => (bin.start_bp + bin.end_bp_exclusive) / 2), y: bins.map(bin => bin.read_count), marker: { color: '#55a7ff' } },
                        { type: 'scatter', mode: 'lines', name: 'Bases', yaxis: 'y2', x: bins.map(bin => (bin.start_bp + bin.end_bp_exclusive) / 2), y: bins.map(bin => bin.base_count), line: { color: '#fbbf24' } },
                    ]}
                    layout={{
                        title: { text: 'Reads and bases by read length' },
                        xaxis: { title: { text: 'Read length (bp)' } },
                        yaxis: { title: { text: 'Reads' } },
                        yaxis2: { title: { text: 'Bases' }, overlaying: 'y', side: 'right' },
                        margin: { l: 62, r: 62, t: 44, b: 56 }, height: 300, showlegend: false,
                        paper_bgcolor: 'rgba(0,0,0,0)', plot_bgcolor: 'rgba(0,0,0,0)', font: { color: '#b8c4d8' },
                    }}
                    config={{ responsive: true, displaylogo: false }}
                    useResizeHandler
                    style={{ width: '100%', height: '300px' }}
                />
            </section>

            {align.aligned && Object.keys(align.reads_per_reference).length > 0 && (
                <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs">
                    <h4 className="text-sm font-semibold text-[var(--text-primary)]">Reads per reference{referencesWithReads > listedReferences ? ` (capped: top ${listedReferences} of ${referencesWithReads})` : ''}</h4>
                    <ul className="mt-1 space-y-0.5 font-mono">
                        {Object.entries(align.reads_per_reference).map(([name, count]) => <li key={name}>{name}: {count.toLocaleString()}</li>)}
                    </ul>
                </section>
            )}

            {quickSquiggle && <OntReadSquigglePanel jobId={jobId} />}
            {report.move_tagged_reads > 0 && !quickSquiggle && (
                <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs" data-testid="quick-squiggle-unavailable">
                    <h4 className="text-sm font-semibold text-[var(--text-primary)]">Squiggle</h4>
                    <p className="mt-1 text-[var(--text-secondary)]">
                        These reads carry move tables. {report.quick_squiggle?.reason ?? 'The quick squiggle needs this run\'s own POD5.'}
                        {onOpenSignal ? ' The signal workbench has the raw signal bound to this result.' : ''}
                    </p>
                    {onOpenSignal && <button type="button" onClick={onOpenSignal} className="mt-2 rounded border border-[var(--border-primary)] px-2 py-1 text-xs">Open the signal workbench</button>}
                </section>
            )}

            <details className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs">
                <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">Programs and read groups</summary>
                <div className="mt-2 space-y-1 break-all font-mono text-[10px] text-[var(--text-secondary)]">
                    {report.programs.map(program => <div key={program.id}>{program.program} {program.version}: {program.command}</div>)}
                    {report.read_groups.map(group => <div key={group.id}>RG {group.id}: {group.basecall_model}</div>)}
                </div>
            </details>
        </div>
    );
}
