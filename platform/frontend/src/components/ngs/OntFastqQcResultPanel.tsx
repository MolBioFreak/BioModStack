import { InspectablePlot } from '../InspectablePlot';
import { Fragment, useEffect, useRef, useState } from 'react';
import { api } from '../../lib/api';
import {
    stageAlignmentsFastaHandoff,
    stageMolBioAlignmentHandoff,
    type SaveNgsConsensusResponse,
} from '../../lib/ngsResultRouting';
import { fetchOntFastqQcResult, type OntResultCollection } from '../../lib/ontFastqQcResult';

import type { OntSiteReview, OntSiteReviewSite } from '../../lib/ontFastqQcResult';
import { PileupChromatogram } from './PileupChromatogram';
import type {
    OntFastqQcCheck,
    OntFastqQcJsonValue,
    OntFastqQcResult,
} from '../../lib/ontFastqQcResult';

interface OntFastqQcResultPanelProps {
    result: OntFastqQcResult | null;
    loading: boolean;
    error: string | null;
    projectId?: string | null;
    onOpenViewer?: (locus?: string) => void;
    onRecoverAccess?: () => void;
    recoveryPending?: boolean;
}

function metric(result: OntFastqQcResult, key: string): string | number | boolean | null {
    return result.alignment[key] ?? result.summary[key] ?? null;
}

function display(value: string | number | boolean | null, suffix = ''): string {
    if (value === null) return '—';
    if (typeof value === 'number') return `${value.toLocaleString()}${suffix}`;
    return `${String(value)}${suffix}`;
}

function displayJsonValue(value: OntFastqQcJsonValue): string {
    if (value === null) return '—';
    if (typeof value === 'number') return value.toLocaleString(undefined, { maximumFractionDigits: 6 });
    if (typeof value === 'string' || typeof value === 'boolean') return String(value);
    if (Array.isArray(value)) return value.map(displayJsonValue).join(' · ');
    return Object.entries(value)
        .map(([key, nested]) => `${metricLabel(key)}: ${displayJsonValue(nested)}`)
        .join(' · ');
}

function metricLabel(key: string): string {
    return key.replaceAll('_', ' ').replace(/^./, (value) => value.toUpperCase());
}

const CHECKS: Array<{
    key: keyof OntFastqQcResult['verification']['checks'];
    label: string;
    limitation?: string;
}> = [
    {
        key: 'expected_reference_screen',
        label: 'Expected-reference screen',
        limitation: 'Does not establish organism identity or taxonomic contamination exclusion.',
    },
    { key: 'coverage', label: 'Coverage' },
    { key: 'read_support', label: 'Read support' },
    { key: 'sequence_identity', label: 'Sequence identity' },
    { key: 'topology', label: 'Topology' },
];

const LIBRARY_PREP_NOTE: Record<string, string> = {
    rapid: 'Rapid prep cuts every molecule, so few reads span both ends. Not reported as damage.',
    ligation: 'Ligation prep keeps molecules whole, so this is the full-length share of the library.',
    unknown: 'The library prep is not named for these reads, so the share spanning both ends is not interpreted.',
};
/** Where reads start and stop on a linear construct. Shown only for a linear reference. */
function LinearReadEnds({ check }: { check: OntFastqQcCheck }) {
    const raw = check.metrics.linear_ends;
    if (check.metrics.expected_topology !== 'linear' || !raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
    const number = (key: string) => (typeof raw[key] === 'number' ? (raw[key] as number) : null);
    const prep = typeof raw.library_prep === 'string' && raw.library_prep in LIBRARY_PREP_NOTE ? raw.library_prep : 'unknown';
    const spanning = number('reads_spanning_both_ends');
    const fraction = number('spanning_fraction');
    const aligned = number('aligned_reads');
    const histogram = raw.read_end_histogram;
    const table = histogram && typeof histogram === 'object' && !Array.isArray(histogram) ? histogram : null;
    const width = table && typeof table.bin_width_bp === 'number' ? table.bin_width_bp : 1;
    const bins = table && Array.isArray(table.bins) ? (table.bins as unknown as Array<Record<string, number>>) : [];
    const shown = (value: number | null, suffix = '') => (value === null ? '—' : `${value.toLocaleString()}${suffix}`);
    const tiles: Array<[string, string, string]> = [
        ['Library prep', prep.replace(/^./, (letter) => letter.toUpperCase()), prep === 'unknown' ? 'not named in the input' : 'from the raw data'],
        ['Reads spanning both ends', `${shown(spanning)}${fraction === null ? '' : ` · ${percent(fraction)}`}`, `of ${shown(aligned)} aligned reads`],
        ['Depth at the ends', `${shown(number('mean_depth_first_window'), '×')} / ${shown(number('mean_depth_last_window'), '×')}`, `first and last ${shown(number('end_window_bp'))} bp`],
    ];
    return (
        <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3" aria-label="Read ends on a linear construct" data-testid="linear-read-ends">
            <h4 className="text-sm font-semibold text-[var(--text-primary)]">Read ends on a linear construct</h4>
            <p className="text-xs text-[var(--text-secondary)]">Where reads start and stop along the construct.</p>
            <div className="mt-2 grid grid-cols-1 gap-2 md:grid-cols-3">
                {tiles.map(([label, value, detail]) => (
                    <div key={label} className="rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-3 py-2">
                        <div className="text-[11px] text-[var(--text-secondary)]">{label}</div>
                        <div className="font-mono text-sm text-[var(--text-primary)]">{value}</div>
                        <div className="mt-1 text-[9px] leading-tight text-[var(--text-secondary)]">{detail}</div>
                    </div>
                ))}
            </div>
            {bins.length > 0 && (
                <InspectablePlot
                    figureLabel="Read ends on a linear construct"
                    data={[{ type: 'bar', name: 'Read ends', x: bins.map((bin) => bin.start_bp + width / 2), y: bins.map((bin) => bin.read_starts + bin.read_ends), width, marker: { color: '#55a7ff' } }]}
                    layout={{
                        xaxis: { title: { text: 'Position on construct (bp)' } }, yaxis: { title: { text: 'Read ends' } },
                        margin: { l: 62, r: 20, t: 16, b: 56 }, height: 260, showlegend: false,
                        paper_bgcolor: 'rgba(0,0,0,0)', plot_bgcolor: 'rgba(0,0,0,0)', font: { color: '#b8c4d8' },
                    }}
                    config={{ responsive: true, displaylogo: false }}
                    useResizeHandler
                    style={{ width: '100%', height: '260px' }}
                />
            )}
            <p className="mt-2 text-[11px] text-[var(--text-secondary)]">{LIBRARY_PREP_NOTE[prep]}</p>
        </section>
    );
}
function CheckCard({
    label,
    limitation,
    check,
}: {
    label: string;
    limitation?: string;
    check: OntFastqQcCheck;
}) {
    const statusClass = check.status === 'pass'
        ? 'text-[var(--success)] border-[color-mix(in_srgb,var(--success)_35%,transparent)]'
        : check.status === 'fail'
            ? 'text-[var(--error)] border-[color-mix(in_srgb,var(--error)_35%,transparent)]'
            : check.status === 'review'
                ? 'text-[var(--warning)] border-[color-mix(in_srgb,var(--warning)_35%,transparent)]'
                : 'text-[var(--text-secondary)] border-[var(--border-primary)]';
    // Read-end measurements have their own block below.
    const checkMetrics = Object.entries(check.metrics).filter(([key]) => key !== 'linear_ends');
    return (
        <div className={`rounded border bg-[var(--bg-tertiary)] p-3 ${statusClass}`}>
            <div className="flex items-center justify-between gap-2">
                <h5 className="text-sm font-semibold">{label}</h5>
                <span className="rounded border border-current/40 px-2 py-0.5 text-[10px] font-semibold uppercase">{check.status}</span>
            </div>
            <p className="mt-1 text-[11px] text-[var(--text-secondary)]">Purpose: {check.purpose}</p>
            {limitation && <p className="mt-1 text-[10px] text-[var(--warning)]">{limitation}</p>}
            {checkMetrics.length > 0 && (
                <dl className="mt-2 grid grid-cols-1 gap-1 text-[11px]">
                    {checkMetrics.map(([key, value]) => (
                        <div key={key} className="flex justify-between gap-3">
                            <dt className="text-[var(--text-secondary)]">
                                {label === 'Topology' && key === 'state' ? 'Topology state'
                                    : label === 'Topology' && key === 'origin_spanning_reads' && check.metrics.expected_topology === 'linear' ? 'End-to-end junction reads'
                                        : metricLabel(key)}
                            </dt>
                            <dd className="text-right font-mono text-[var(--text-primary)]">
                                {displayJsonValue(value)}
                                {check.units[key] && !['categorical', 'boolean', 'evidence'].includes(check.units[key])
                                    ? ` ${check.units[key]}`
                                    : ''}
                            </dd>
                        </div>
                    ))}
                </dl>
            )}
            {check.reason_codes.length > 0 && (
                <div className="mt-2 text-[10px] font-mono">{check.reason_codes.join(' · ')}</div>
            )}
        </div>
    );
}

function variantLocus(result: OntFastqQcResult, position: number, end: number): string | null {
    const reference = result.verification.summary.reference_name;
    const length = result.verification.summary.reference_length;
    if (typeof reference !== 'string' || !reference || typeof length !== 'number' || !Number.isInteger(length) || length < 1) {
        return null;
    }
    const start = Math.max(1, position - 100);
    const boundedEnd = Math.min(length, Math.max(end, position) + 100);
    return `${reference}:${start}-${boundedEnd}`;
}

function affectedVariantInterval(variant: OntFastqQcResult['verification']['variants'][number]): string {
    if (variant.kind === 'DEL') {
        return variant.affected_start_1based === variant.affected_end_1based
            ? `Deleted reference base ${variant.affected_start_1based}`
            : `Deleted reference bases ${variant.affected_start_1based}-${variant.affected_end_1based}`;
    }
    if (variant.affected_interval_kind === 'between_bases') {
        return `Between bases after ${variant.affected_start_1based}`;
    }
    return `${variant.affected_start_1based}-${variant.affected_end_1based}`;
}

const CONTEXT_LABEL: Record<string, string> = { dam_gatc: 'Dam GATC', dcm_ccwgg: 'Dcm CCWGG' };
const contextLabel = (context: string) => CONTEXT_LABEL[context] ?? context.replace(/^homopolymer_([ACGTN])(\d+)$/, '$1×$2 homopolymer');
const percent = (value: number, digits = 1) => `${(value * 100).toFixed(digits)}%`;

/** Plasmidsaurus-style sample card: identity, length and population at a glance. */
function SampleSummary({ result }: { result: OntFastqQcResult }) {
    const reads = Number(result.summary.reads_considered) || 0;
    const dimer = Number(result.summary.dimer_like_reads) || 0;
    const trimer = Number(result.summary.trimer_plus_reads) || 0;
    // Everything under 1.5x the expected size, short fragments included, so it is not called monomer.
    const belowDimer = Math.max(0, reads - dimer - trimer);
    const identity = result.verification.summary.sequence_identity_fraction;
    const rows: Array<[string, string]> = [
        ['Reference', `${result.verification.summary.reference_name} · ${Number(result.verification.summary.reference_length).toLocaleString()} bp · ${result.verification.summary.reference_topology}`],
        ['Consensus', `${display(result.summary.consensus_length as number, ' bp')} · ${result.summary.consensus_status}`],
        ['Consensus identity', typeof identity === 'number' ? percent(identity, 4) : '—'],
        ['Variants vs expected', `${result.verification.summary.variant_count}${result.verification.summary.variant_analysis_status === 'not_assessed' ? ' (not assessed)' : ''}`],
        ['Mean depth', display(result.summary.mean_coverage_depth as number, '×')],
        ['Read N50', display(result.summary.n50_read_length_bp as number, ' bp')],
    ];
    // The standalone IGV page is an optional export; say so when this run could not make it.
    const igvExport = result.summary.igv_report_status;
    if (typeof igvExport === 'string' && igvExport.startsWith('unavailable')) {
        rows.push(['Standalone IGV page', 'not made for this run; the built-in IGV view is unaffected']);
    }
    return (
        <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3" aria-label="Sample summary">
            <h4 className="text-sm font-semibold text-[var(--text-primary)]">Sample summary</h4>
            <div className="mt-2 grid grid-cols-1 gap-3 md:grid-cols-2">
                <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
                    {rows.map(([label, value]) => <Fragment key={label}><dt className="text-[var(--text-secondary)]">{label}</dt><dd className="font-mono text-[var(--text-primary)]">{value}</dd></Fragment>)}
                </dl>
                <div className="text-xs">
                    <div className="mb-1 text-[var(--text-secondary)]">Population by read length (reads)</div>
                    {reads > 0 ? (
                        <>
                            <div className="flex h-3 w-full overflow-hidden rounded" role="img" aria-label="Read fractions below 1.5x, dimer and trimer-plus">
                                <div style={{ width: `${(belowDimer / reads) * 100}%`, background: '#63d39b' }} />
                                <div style={{ width: `${(dimer / reads) * 100}%`, background: '#f59e0b' }} />
                                <div style={{ width: `${(trimer / reads) * 100}%`, background: '#ef4444' }} />
                            </div>
                            <div className="mt-1 grid grid-cols-3 gap-2 font-mono">
                                <span>Below 1.5x expected size {percent(belowDimer / reads)}</span>
                                <span>Dimer {percent(dimer / reads)}</span>
                                <span>Trimer+ {percent(trimer / reads)}</span>
                            </div>
                            <p className="mt-1 text-[10px] text-[var(--text-secondary)]">Read counts from the length screen ({reads.toLocaleString()} reads). Dimer is 1.5 to 2.5 times the expected size and Trimer+ is above that. Shaded histogram bands mark 1×, 2× and 3× the reference length ±10%.</p>
                        </>
                    ) : <span className="text-[var(--text-secondary)]">No reads were considered.</span>}
                </div>
            </div>
        </section>
    );
}

/** Positions where reads disagree with the major allele, labelled by likely cause. */
function SiteReviewTable({ review, canOpen, onOpen }: { review: OntSiteReview; canOpen: boolean; onOpen: (position: number) => void }) {
    const [filter, setFilter] = useState<'all' | 'methylation' | 'homopolymer' | 'other'>('all');
    const kind = (site: OntSiteReviewSite) => site.contexts.some(c => c.startsWith('dam') || c.startsWith('dcm')) ? 'methylation'
        : site.contexts.some(c => c.startsWith('homopolymer')) ? 'homopolymer' : 'other';
    const counts = review.sites.reduce<Record<string, number>>((acc, site) => { acc[kind(site)] = (acc[kind(site)] ?? 0) + 1; return acc; }, {});
    const shown = review.sites.filter(site => filter === 'all' || kind(site) === filter);
    return (
        <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3" aria-label="Positions to review">
            <h4 className="text-sm font-semibold text-[var(--text-primary)]">Positions to review</h4>
            <p className="mt-1 text-xs text-[var(--text-secondary)]">
                {review.site_count.toLocaleString()} of {review.positions_evaluated.toLocaleString()} positions have ≥{percent(review.min_fraction, 0)} of reads disagreeing with the major allele or inserting.
                Reference carries {review.motif_site_totals.dam_gatc} GATC (Dam) and {review.motif_site_totals.dcm_ccwgg} CCWGG (Dcm) sites; systematic errors there usually mean methylated template, and long homopolymers are a known nanopore error mode. This table is evidence only and does not change the verdict.
            </p>
            <div className="my-2 flex flex-wrap gap-1 text-xs" role="group" aria-label="Filter positions">
                {(['all', 'methylation', 'homopolymer', 'other'] as const).map(key => (
                    <button key={key} type="button" aria-pressed={filter === key} onClick={() => setFilter(key)}
                        className={`rounded border px-2 py-0.5 ${filter === key ? 'border-[var(--accent-secondary)] text-[var(--text-primary)]' : 'border-[var(--border-primary)] text-[var(--text-secondary)]'}`}>
                        {key === 'all' ? `All ${review.sites.length}` : `${key[0].toUpperCase()}${key.slice(1)} ${counts[key] ?? 0}`}
                    </button>
                ))}
            </div>
            {review.sites.length < review.site_count && <p className="text-[11px] text-[var(--warning)]">Showing the {review.sites.length} strongest positions; download per-base support for all.</p>}
            {shown.length === 0 ? <p className="text-xs text-[var(--text-secondary)]">No positions in this category.</p> : (
                <div className="max-h-80 overflow-auto">
                    <table className="w-full text-xs">
                        <thead className="sticky top-0 bg-[var(--bg-secondary)]">
                            <tr className="border-b border-[var(--border-primary)] text-left text-[var(--text-secondary)]">
                                <th className="px-2 py-1">Position</th><th className="px-2 py-1">Ref → consensus</th><th className="px-2 py-1">Depth (fwd/rev)</th>
                                <th className="px-2 py-1">Disagree</th><th className="px-2 py-1">Mismatch</th><th className="px-2 py-1">Deletion</th><th className="px-2 py-1">Insertion</th>
                                <th className="px-2 py-1">Context</th><th className="px-2 py-1">Reads</th>
                            </tr>
                        </thead>
                        <tbody>
                            {shown.map(site => (
                                <tr key={site.position_1based} className="border-b border-[var(--border-primary)]/40" data-site-position={site.position_1based}>
                                    <td className="px-2 py-1 font-mono">{site.position_1based.toLocaleString()}</td>
                                    <td className={`px-2 py-1 font-mono ${site.consensus_base && site.consensus_base !== site.reference_base ? 'text-[var(--error)]' : ''}`}>{site.reference_base} → {site.consensus_base || '—'}</td>
                                    <td className="px-2 py-1 font-mono">{site.depth.toLocaleString()} ({site.forward_depth.toLocaleString()}/{site.reverse_depth.toLocaleString()})</td>
                                    <td className="px-2 py-1 font-mono">{percent(site.disagreement_fraction)}</td>
                                    <td className="px-2 py-1 font-mono">{percent(site.mismatch_fraction)}</td>
                                    <td className="px-2 py-1 font-mono">{percent(site.deletion_fraction)}</td>
                                    <td className="px-2 py-1 font-mono">{percent(site.insertion_fraction)}</td>
                                    <td className="px-2 py-1">{site.contexts.length ? site.contexts.map(contextLabel).join(', ') : '—'}</td>
                                    <td className="px-2 py-1">
                                        <button type="button" disabled={!canOpen} onClick={() => onOpen(site.position_1based)}
                                            className="rounded border border-[var(--border-primary)] px-2 py-0.5 text-[11px] disabled:opacity-50">View in IGV</button>
                                    </td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </div>
            )}
        </section>
    );
}

export function OntFastqQcResultPanel({
    result,
    loading,
    error,
    projectId,
    onOpenViewer,
    onRecoverAccess,
    recoveryPending = false,
}: OntFastqQcResultPanelProps) {
    const [pages, setPages] = useState<Partial<Record<OntResultCollection, { result: OntFastqQcResult; previousOffsets: number[] }>>>({});
    const [pageLoading, setPageLoading] = useState<Partial<Record<OntResultCollection, boolean>>>({});
    const [pageErrors, setPageErrors] = useState<Partial<Record<OntResultCollection, string>>>({});
    const [savingConsensus, setSavingConsensus] = useState(false);
    const [savedConsensus, setSavedConsensus] = useState<SaveNgsConsensusResponse | null>(null);
    const [handoffBusy, setHandoffBusy] = useState<'msa' | 'molbio' | null>(null);
    const [consensusActionError, setConsensusActionError] = useState<string | null>(null);
    const identity = result ? JSON.stringify([result.job.id, result.authority.sequence_qc_manifest_sha256, result.authority.construct_verification_manifest_sha256, result.authority.artifact_set_sha256]) : '';
    const identityRef = useRef(identity);
    identityRef.current = identity;
    useEffect(() => {
        setPages({});
        setPageErrors({});
        setPageLoading({});
        setSavedConsensus(null);
        setConsensusActionError(null);
    }, [identity]);

    const loadPage = async (collection: OntResultCollection, offset: number, previousOffsets: number[]) => {
        if (!result) return;
        const sourceIdentity = identity;
        setPageLoading((current) => ({ ...current, [collection]: true }));
        setPageErrors((current) => ({ ...current, [collection]: '' }));
        try {
            const next = await fetchOntFastqQcResult(result.job.id, { collection, page_size: 64, [collection === 'variants' ? 'variant_offset' : 'artifact_offset']: offset });
            if (identityRef.current !== sourceIdentity) return;
            if (next.authority.artifact_set_sha256 !== result.authority.artifact_set_sha256 || next.authority.construct_verification_manifest_sha256 !== result.authority.construct_verification_manifest_sha256 || next.authority.sequence_qc_manifest_sha256 !== result.authority.sequence_qc_manifest_sha256) throw new Error('The scientific result changed; reload its summary before paging.');
            setPages((current) => ({ ...current, [collection]: { result: next, previousOffsets } }));
        } catch (reason) {
            if (identityRef.current === sourceIdentity) setPageErrors((current) => ({ ...current, [collection]: reason instanceof Error ? reason.message : 'This result page is unavailable.' }));
        } finally {
            if (identityRef.current === sourceIdentity) setPageLoading((current) => ({ ...current, [collection]: false }));
        }
    };
    const pageControls = (collection: OntResultCollection) => {
        const current = pages[collection];
        const page = (current?.result ?? result)?.pagination?.[collection];
        if (!page) return null;
        const history = current?.previousOffsets ?? [];
        return <div className="my-2 flex flex-wrap items-center gap-2 text-xs" data-result-pagination={collection}>
            <span>{page.count ? `${page.offset + 1}–${page.offset + page.count}` : '0'} of {page.total.toLocaleString()} {collection}</span>
            {history.length > 0 && <button type="button" disabled={pageLoading[collection]} onClick={() => void loadPage(collection, history[history.length - 1], history.slice(0, -1))} className="rounded border px-2 py-1 disabled:opacity-50">Previous {collection}</button>}
            {page.next_offset !== null && <button type="button" disabled={pageLoading[collection]} onClick={() => void loadPage(collection, page.next_offset!, page.count ? [...history, page.offset] : history)} className="rounded border px-2 py-1 disabled:opacity-50">{pageLoading[collection] ? 'Loading…' : page.count ? `Next ${collection}` : `Load ${collection}`}</button>}
            {pageErrors[collection] && <span role="alert" className="text-[var(--error)]">{pageErrors[collection]}</span>}
        </div>;
    };
    if (loading) return <p className="text-sm text-[var(--text-secondary)]">Loading validated FASTQ-QC result…</p>;
    if (error) {
        return (
            <div role="alert" className="space-y-2 text-sm text-[var(--error)]">
                <p>{error}</p>
                {onRecoverAccess && (
                    <button
                        type="button"
                        onClick={onRecoverAccess}
                        disabled={recoveryPending}
                        className="rounded border border-[color-mix(in_srgb,var(--error)_40%,transparent)] px-3 py-1.5 text-xs font-semibold disabled:opacity-50"
                    >
                        {recoveryPending ? 'Restoring access…' : 'Restore access'}
                    </button>
                )}
            </div>
        );
    }
    if (!result) return <p className="text-sm text-[var(--text-secondary)]">Validated FASTQ-QC result is unavailable.</p>;

    const verification = { ...result.verification, variants: (pages.variants?.result ?? result).verification.variants };
    const verdictClass = verification.verdict === 'PASS'
        ? 'text-[var(--success)] border-[color-mix(in_srgb,var(--success)_40%,transparent)]'
        : verification.verdict === 'FAIL'
            ? 'text-[var(--error)] border-[color-mix(in_srgb,var(--error)_40%,transparent)]'
            : 'text-[var(--warning)] border-[color-mix(in_srgb,var(--warning)_40%,transparent)]';
    const verdictLabel = verification.verdict === 'REVIEW' ? 'REVIEW REQUIRED' : verification.verdict;
    const coverageFraction = verification.summary.coverage_fraction;
    const sequenceIdentity = verification.summary.sequence_identity_fraction;
    const decisionMinimumDepth = verification.checks.coverage.metrics.minimum_depth;
    const totalReads = metric(result, 'total_reads') ?? metric(result, 'reads_considered');
    const mappedReads = metric(result, 'mapped_reads');
    const referenceLengthValue = verification.summary.reference_length;
    const referenceLength = typeof referenceLengthValue === 'number' ? referenceLengthValue : 0;
    const cards = [
        { label: 'Total reads', value: display(totalReads), detail: 'integer read count' },
        {
            label: 'Mapped reads',
            value: typeof mappedReads === 'number' && typeof totalReads === 'number'
                ? `${mappedReads.toLocaleString()} / ${totalReads.toLocaleString()}`
                : '—',
            detail: 'mapped count over total reads',
        },
        { label: 'Total bases', value: display(metric(result, 'total_bases'), ' bp'), detail: 'sequenced bases' },
        {
            label: 'Reference coverage',
            value: typeof coverageFraction === 'number' ? `${(coverageFraction * 100).toFixed(2)}%` : '—',
            detail: 'bases with ≥1 base-covering alignment record',
        },
        {
            label: 'Decision minimum support depth',
            value: typeof decisionMinimumDepth === 'number' ? decisionMinimumDepth.toLocaleString() : '—',
            detail: 'alignment observations from per-base support; deletion-spanning observations participate',
        },
        {
            label: 'Coverage-envelope minimum',
            value: `${result.coverage.minimum_depth.toLocaleString()} at ${result.coverage.minimum_depth_position_1based.toLocaleString()}`,
            detail: 'base-covering alignment records from samtools depth -aa; deletion bases are excluded',
        },
        {
            label: 'Consensus identity',
            value: typeof sequenceIdentity === 'number' ? `${(sequenceIdentity * 100).toFixed(4)}%` : '—',
            detail: 'observed consensus versus bound reference',
        },
    ];
    const orderedArtifacts = [...(pages.artifacts?.result ?? result).artifacts].sort((left, right) => left.display_order - right.display_order);
    const artifactRoleGroups = orderedArtifacts.reduce<Array<{
        role: string;
        artifacts: typeof orderedArtifacts;
    }>>((groups, artifact) => {
        const existing = groups.find((group) => group.role === artifact.scientific_role);
        if (existing) existing.artifacts.push(artifact);
        else groups.push({ role: artifact.scientific_role, artifacts: [artifact] });
        return groups;
    }, []);
    const logArtifacts = orderedArtifacts.filter((artifact) => artifact.scientific_role === 'audit_log');
    // The strip and the AB1 file come from the same per-base read counts.
    const perBaseTable = orderedArtifacts.find((artifact) => artifact.kind === 'per_base_support' && artifact.state === 'present' && artifact.url);
    const pileupAb1 = orderedArtifacts.find((artifact) => artifact.kind === 'pileup_chromatogram' && artifact.state === 'present' && artifact.url);
    const consensusArtifact = orderedArtifacts.find((artifact) => artifact.kind === 'consensus' && artifact.state === 'present' && artifact.url);
    const referenceArtifact = orderedArtifacts.find((artifact) => artifact.kind === 'reference_fasta' && artifact.state === 'present' && artifact.url);
    const hasConsensusExport = Boolean(consensusArtifact) || result.summary.consensus_status === 'available' || result.summary.consensus_status === 'generated';
    const refTopology = verification.summary.reference_topology === 'circular' ? 'circular' : 'linear';

    const handleSaveConsensusToMolBio = async () => {
        setSavingConsensus(true);
        setConsensusActionError(null);
        try {
            const response = await api.post<SaveNgsConsensusResponse>('/api/molbio/sequences/from-ngs-consensus', {
                job_id: result.job.id,
                project_id: projectId ?? null,
                name: `${result.job.name || result.job.id} consensus`,
                topology: refTopology,
                include_plannotate_annotations: true,
            });
            setSavedConsensus(response.data);
        } catch (err) {
            const detail = (err as { response?: { data?: { detail?: { message?: string } | string } } })?.response?.data?.detail;
            setConsensusActionError(typeof detail === 'string' ? detail : detail?.message || (err instanceof Error ? err.message : 'Could not save consensus to MolBio.'));
        } finally {
            setSavingConsensus(false);
        }
    };

    const handleConsensusHandoff = async (target: 'msa' | 'molbio') => {
        if (!consensusArtifact?.url) {
            setConsensusActionError('No published consensus FASTA artifact is available for handoff.');
            return;
        }
        setHandoffBusy(target);
        setConsensusActionError(null);
        try {
            const consensusResp = await api.get<string>(consensusArtifact.url, { responseType: 'text' });
            const consensusFasta = typeof consensusResp.data === 'string' ? consensusResp.data : String(consensusResp.data ?? '');
            if (!consensusFasta.trim()) throw new Error('Published consensus FASTA is empty.');
            if (target === 'msa') {
                let combinedFasta = consensusFasta.trim();
                if (referenceArtifact?.url) {
                    try {
                        const refResp = await api.get<string>(referenceArtifact.url, { responseType: 'text' });
                        const refText = typeof refResp.data === 'string' ? refResp.data.trim() : '';
                        if (refText) combinedFasta = `${refText}\n${combinedFasta}`;
                    } catch {
                        // Keep consensus alone when expected reference text cannot be fetched.
                    }
                }
                const href = stageAlignmentsFastaHandoff({
                    fasta: `${combinedFasta}\n`,
                    molecule: 'dna',
                    sourceLabel: `FASTQ-QC consensus (${result.job.name || result.job.id})`,
                    jobId: result.job.id,
                    plasmidPreset: refTopology === 'circular',
                    projectId,
                });
                window.location.assign(href);
                return;
            }
            const seqBody = consensusFasta
                .split(/\r?\n/)
                .filter((line) => !line.trimStart().startsWith('>'))
                .join('')
                .replace(/\s+/g, '');
            const href = stageMolBioAlignmentHandoff({
                queryName: `${result.job.name || result.job.id} consensus`,
                querySequence: seqBody || consensusFasta,
                sourceJobId: result.job.id,
                sourceLabel: result.job.name || result.job.id,
                projectId,
            });
            window.location.assign(href);
        } catch (err) {
            setConsensusActionError(err instanceof Error ? err.message : 'Could not fetch consensus FASTA for handoff.');
        } finally {
            setHandoffBusy(null);
        }
    };

    const histogramX = result.read_length_histogram.bins.map((bin) => (bin.start_bp + bin.end_bp_exclusive) / 2);
    const histogramY = result.read_length_histogram.bins.map((bin) => bin.read_count);
    const coverageX = result.coverage.points.map((point) => point.position_1based);
    const coverageY = result.coverage.points.map((point) => point.depth);

    return (
        <div className="space-y-4" data-testid="ont-fastq-qc-result">
            <section className={`rounded border bg-[var(--bg-secondary)] p-4 ${verdictClass}`}>
                <div className="flex flex-wrap items-start justify-between gap-3">
                    <div>
                        <div className="text-xs text-[var(--text-secondary)]">{result.job.name}</div>
                        <h4 className="text-lg font-semibold">Configured-check verdict: {verdictLabel}</h4>
                        {verification.verdict === 'PASS' && <div>Passes configured checks; not automatic release approval.</div>}
                        {verification.threshold_profile.calibration_status !== 'calibrated' && <div>Profile uncalibrated; biological accuracy is not validated.</div>}
                        <div className="mt-1 text-xs text-[var(--text-secondary)]">
                            Execution {result.job.status} · ont_fastq_qc · FASTQ · Job {result.job.id}
                        </div>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                        {hasConsensusExport && (
                            <button
                                type="button"
                                onClick={() => void handleSaveConsensusToMolBio()}
                                disabled={savingConsensus}
                                data-testid="fastq-save-consensus-molbio"
                                className="rounded border border-[var(--accent-primary)]/60 px-3 py-1.5 text-xs font-semibold text-[var(--accent-primary)] disabled:opacity-50"
                            >
                                {savingConsensus ? 'Saving…' : 'Save consensus to MolBio'}
                            </button>
                        )}
                        {consensusArtifact?.url && (
                            <>
                                <button
                                    type="button"
                                    onClick={() => void handleConsensusHandoff('msa')}
                                    disabled={handoffBusy !== null}
                                    data-testid="fastq-send-to-alignments"
                                    className="rounded border border-[var(--border-primary)] px-3 py-1.5 text-xs text-[var(--text-primary)] disabled:opacity-50"
                                >
                                    {handoffBusy === 'msa' ? 'Opening…' : 'Send to Alignments (MSA)'}
                                </button>
                                <button
                                    type="button"
                                    onClick={() => void handleConsensusHandoff('molbio')}
                                    disabled={handoffBusy !== null}
                                    data-testid="fastq-compare-in-molbio"
                                    className="rounded border border-[var(--border-primary)] px-3 py-1.5 text-xs text-[var(--text-primary)] disabled:opacity-50"
                                >
                                    {handoffBusy === 'molbio' ? 'Opening…' : 'Compare in MolBio'}
                                </button>
                            </>
                        )}
                        {onOpenViewer && (
                            <button
                                type="button"
                                onClick={() => onOpenViewer()}
                                disabled={result.authority.alignment_readiness !== 'ready'}
                                className="rounded border border-current/40 px-3 py-1.5 text-xs font-semibold disabled:cursor-not-allowed disabled:opacity-50"
                            >
                                Open local IGV
                            </button>
                        )}
                    </div>
                </div>
                {savedConsensus && (
                    <div role="status" data-testid="fastq-saved-molbio-banner" className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded border border-[var(--success)]/40 bg-[var(--bg-tertiary)] px-3 py-2 text-xs text-[var(--text-primary)]">
                        <span>
                            Saved <strong className="font-mono">{savedConsensus.name}</strong> ({savedConsensus.length.toLocaleString()} bp, {savedConsensus.feature_count} feature{savedConsensus.feature_count === 1 ? '' : 's'}{savedConsensus.project_linked ? ' · linked to project' : ''}) to MolBio.
                        </span>
                        <a href={savedConsensus.designer_href} className="font-semibold text-[var(--accent-primary)] underline">
                            Open in MolBio
                        </a>
                    </div>
                )}
                {consensusActionError && (
                    <p role="alert" className="mt-2 text-xs text-[var(--error)]">{consensusActionError}</p>
                )}
                {verification.reason_codes.length > 0 && (
                    <div className="mt-2 text-xs font-mono">{verification.reason_codes.join(' · ')}</div>
                )}
                <div className="mt-2 text-[11px] text-[var(--text-secondary)]">
                    Manifests {result.authority.manifest_readiness}; alignment {result.authority.alignment_readiness}; artifacts {result.authority.present_artifact_count}/{result.authority.declared_artifact_count} present
                </div>
            </section>

            <section className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-7" aria-label="Run summary">
                {cards.map((card) => (
                    <div key={card.label} className="rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-3 py-2">
                        <div className="text-[11px] text-[var(--text-secondary)]">{card.label}</div>
                        <div className="font-mono text-sm text-[var(--text-primary)]">{card.value}</div>
                        <div className="mt-1 text-[9px] leading-tight text-[var(--text-secondary)]">{card.detail}</div>
                    </div>
                ))}
            </section>

            <SampleSummary result={result} />

            {result.site_review && (
                <SiteReviewTable
                    review={result.site_review}
                    canOpen={Boolean(onOpenViewer) && result.authority.alignment_readiness === 'ready'}
                    onOpen={(position) => {
                        const locus = variantLocus(result, position, position);
                        if (locus) onOpenViewer?.(locus);
                    }}
                />
            )}

            {perBaseTable?.url && (
                <PileupChromatogram
                    tableUrl={perBaseTable.url}
                    ab1Url={pileupAb1?.url ?? null}
                    initialPosition={result.site_review?.sites[0]?.position_1based}
                />
            )}
            <section>
                <h4 className="mb-2 text-xs uppercase tracking-wide text-[var(--text-secondary)]">Decision checks</h4>
                <div className="grid grid-cols-1 gap-2 md:grid-cols-2 xl:grid-cols-5">
                    {CHECKS.map(({ key, label, limitation }) => (
                        <CheckCard key={key} label={label} limitation={limitation} check={verification.checks[key]} />
                    ))}
                </div>
            </section>
            <LinearReadEnds check={verification.checks.topology} />

            <section className="grid grid-cols-1 gap-3 xl:grid-cols-2">
                <div className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                    <h4 className="text-sm font-semibold text-[var(--text-primary)]">Read-length distribution</h4>
                    <p className="mt-1 text-xs text-[var(--text-secondary)]">Purpose: Show read-length shape against the {referenceLength.toLocaleString()} bp reference. Server-derived fixed_width_v1 bins preserve all producer per-read counts without browser rebinning.</p>
                    <p className="mt-1 text-[11px] text-[var(--warning)]">Reference marker: {referenceLength.toLocaleString()} bp. Historical producer expected plasmid size: {display(metric(result, 'expected_plasmid_size'), ' bp')}; historical copy-number and multimer metrics do not control this decision.</p>
                    <InspectablePlot
                        figureLabel="Read-length distribution"
                        data={[{
                            type: 'bar',
                            x: histogramX,
                            y: histogramY,
                            marker: { color: '#55a7ff' },
                            hovertemplate: 'Read length %{x:.0f} bp<br>Reads %{y:,}<extra></extra>',
                        }]}
                        layout={{
                            title: { text: 'Read count by read length' },
                            xaxis: { title: { text: 'Read length (bp)' } },
                            yaxis: { title: { text: 'Read count' } },
                            shapes: [
                                ...[1, 2, 3].map((multiple) => ({
                                    type: 'rect' as const,
                                    x0: referenceLength * multiple * 0.9,
                                    x1: referenceLength * multiple * 1.1,
                                    y0: 0,
                                    y1: 1,
                                    yref: 'paper' as const,
                                    fillcolor: ['#63d39b', '#f59e0b', '#ef4444'][multiple - 1],
                                    opacity: 0.12,
                                    line: { width: 0 },
                                })),
                                {
                                    type: 'line',
                                    x0: referenceLength,
                                    x1: referenceLength,
                                    y0: 0,
                                    y1: 1,
                                    yref: 'paper',
                                    line: { color: '#fbbf24', dash: 'dot', width: 1.5 },
                                },
                            ],
                            margin: { l: 62, r: 18, t: 44, b: 56 },
                            height: 300,
                            paper_bgcolor: 'rgba(0,0,0,0)',
                            plot_bgcolor: 'rgba(0,0,0,0)',
                            font: { color: '#b8c4d8' },
                        }}
                        config={{ responsive: true, displaylogo: false }}
                        useResizeHandler
                        style={{ width: '100%', height: '300px' }}
                    />
                </div>
                <div className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                    <h4 className="text-sm font-semibold text-[var(--text-primary)]">Coverage across the construct</h4>
                    <p className="mt-1 text-xs text-[var(--text-secondary)]">Purpose: Identify low aligned-base coverage and the context of review loci. Series: {result.coverage.method}; basis: {result.coverage.depth_basis}; {result.coverage.source_row_count.toLocaleString()} source positions.</p>
                    <p className="mt-1 text-[11px] text-[var(--warning)]">
                        Envelope minimum: {result.coverage.minimum_depth.toLocaleString()} at position {result.coverage.minimum_depth_position_1based.toLocaleString()} ({result.coverage.depth_unit}). Decision support minimum: {typeof decisionMinimumDepth === 'number' ? decisionMinimumDepth.toLocaleString() : '—'} (alignment observations; separate per-base-support basis).
                    </p>
                    <InspectablePlot
                        figureLabel="Coverage across the construct"
                        data={[{
                            type: 'scatter',
                            mode: 'lines',
                            x: coverageX,
                            y: coverageY,
                            line: { color: '#63d39b', width: 1.5 },
                            hovertemplate: 'Coordinate %{x:,}<br>Base-covering alignment records %{y:,}<extra></extra>',
                        }]}
                        layout={{
                            title: { text: `Deletion-excluding aligned-base coverage by ${verification.summary.reference_name} coordinate` },
                            xaxis: { title: { text: `${verification.summary.reference_name} coordinate (1-based)` } },
                            yaxis: { title: { text: 'Base-covering alignment records' }, rangemode: 'tozero' },
                            margin: { l: 72, r: 18, t: 44, b: 56 },
                            height: 300,
                            paper_bgcolor: 'rgba(0,0,0,0)',
                            plot_bgcolor: 'rgba(0,0,0,0)',
                            font: { color: '#b8c4d8' },
                        }}
                        config={{ responsive: true, displaylogo: false }}
                        useResizeHandler
                        style={{ width: '100%', height: '300px' }}
                    />
                </div>
            </section>

            <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                <h4 className="mb-2 text-xs uppercase tracking-wide text-[var(--text-secondary)]">Normalized variants</h4>
                {pageControls('variants')}
                {verification.variants.length === 0 ? (
                    <p className="text-sm text-[var(--text-secondary)]">{result.pagination?.variants.total ? 'Variant details are available on demand; the scientific summary includes the full result.' : 'No normalized variant records available; see sequence-identity status and reasons.'}</p>
                ) : (
                    <div className="overflow-x-auto">
                        <table className="w-full text-xs">
                            <thead>
                                <tr className="border-b border-[var(--border-primary)] text-[var(--text-secondary)]">
                                    <th className="px-2 py-1 text-left">Variant</th>
                                    <th className="px-2 py-1 text-left">Kind</th>
                                    <th className="px-2 py-1 text-left">VCF record</th>
                                    <th className="px-2 py-1 text-left">Affected interval</th>
                                    <th className="px-2 py-1 text-left">Change</th>
                                    <th className="px-2 py-1 text-left">Depth</th>
                                    <th className="px-2 py-1 text-left">Support</th>
                                    <th className="px-2 py-1 text-left">State</th>
                                    <th className="px-2 py-1 text-left">Viewer</th>
                                </tr>
                            </thead>
                            <tbody>
                                {verification.variants.map((variant) => {
                                    const locus = variantLocus(result, variant.affected_start_1based, variant.affected_end_1based);
                                    return (
                                        <tr key={variant.id} className="border-b border-[var(--border-primary)]/40">
                                            <td className="px-2 py-1 font-mono">{variant.id}</td>
                                            <td className="px-2 py-1 font-mono">{variant.kind}</td>
                                            <td className="px-2 py-1 font-mono">{variant.record_start_1based}-{variant.record_end_1based}</td>
                                            <td className="px-2 py-1">{variant.affected_interval_kind}: {affectedVariantInterval(variant)}</td>
                                            <td className="px-2 py-1 font-mono">{variant.ref}→{variant.alt}</td>
                                            <td className="px-2 py-1 font-mono">{variant.depth?.toLocaleString() ?? '—'}</td>
                                            <td className="px-2 py-1 font-mono">
                                                {variant.support_fraction == null ? '—' : `${(variant.support_fraction * 100).toFixed(2)}%`}
                                            </td>
                                            <td className="px-2 py-1">{variant.support_status}</td>
                                            <td className="px-2 py-1">
                                                <button
                                                    type="button"
                                                    disabled={!locus || !onOpenViewer || result.authority.alignment_readiness !== 'ready'}
                                                    onClick={() => locus && onOpenViewer?.(locus)}
                                                    className="rounded border border-[var(--border-primary)] px-2 py-1 text-[11px] disabled:cursor-not-allowed disabled:opacity-50"
                                                >
                                                    View in IGV
                                                </button>
                                            </td>
                                        </tr>
                                    );
                                })}
                            </tbody>
                        </table>
                    </div>
                )}
            </section>

            <section className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                <h4 className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">Downloads</h4>
                {pageControls('artifacts')}
                <div className="mt-2 space-y-3">
                    {artifactRoleGroups.map((group) => (
                        <section key={group.role} data-artifact-role={group.role}>
                            <h5 className="mb-1 text-[11px] font-semibold text-[var(--text-secondary)]">{metricLabel(group.role)}</h5>
                            <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                                {group.artifacts.map((artifact) => artifact.state === 'present' ? (
                                    <a
                                        key={`${artifact.source}:${artifact.kind}:${artifact.sha256}`}
                                        href={artifact.url || undefined}
                                        download
                                        data-artifact-display-order={artifact.display_order}
                                        className="rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] p-2 text-xs hover:border-[color-mix(in_srgb,var(--accent-primary)_50%,transparent)]"
                                    >
                                        <div className="font-semibold text-[var(--accent-primary)]">{metricLabel(artifact.kind)}</div>
                                        <div className="mt-1 text-[var(--text-secondary)]">{artifact.source} · {artifact.size_bytes?.toLocaleString()} bytes</div>
                                        <div className="mt-1 font-mono text-[10px] text-[var(--text-secondary)]">SHA-256 {artifact.sha256?.slice(0, 16)}…</div>
                                    </a>
                                ) : (
                                    <div key={`${artifact.source}:${artifact.kind}`} data-artifact-display-order={artifact.display_order} className="rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] p-2 text-xs">
                                        <div className="font-semibold text-[var(--text-primary)]">{metricLabel(artifact.kind)}</div>
                                        <div className="mt-1 text-[var(--text-secondary)]">{artifact.unavailable_reason || artifact.state}</div>
                                    </div>
                                ))}
                            </div>
                        </section>
                    ))}
                </div>
            </section>

            <details className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs">
                <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">Alignment sessions</summary>
                <div className="mt-2 space-y-1 text-[var(--text-secondary)]">
                    {result.alignment_sessions.map((session) => (
                        <div key={session.session_id}>
                            <span className="font-mono">{session.session_id}</span> · {session.mode} · {session.ready ? 'ready' : session.unavailable_reason}
                        </div>
                    ))}
                </div>
            </details>

            <details className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs">
                <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">Processing stages</summary>
                <div className="mt-2 space-y-1 text-[var(--text-secondary)]">
                    {result.stages.map((stage) => (
                        <div key={stage.stage}>{stage.stage}: {stage.status} · {stage.output_count.toLocaleString()} output files</div>
                    ))}
                </div>
            </details>

            <details className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs">
                <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">Logs</summary>
                <div className="mt-2 space-y-1 text-[var(--text-secondary)]">
                    {logArtifacts.map((artifact) => artifact.state === 'present' ? (
                        <a key={artifact.display_order} href={artifact.url || undefined} download className="block text-[var(--accent-primary)] underline">
                            {artifact.display_order}. {metricLabel(artifact.kind)} · {artifact.source}
                        </a>
                    ) : (
                        <div key={artifact.display_order}>{artifact.display_order}. {metricLabel(artifact.kind)} · {artifact.unavailable_reason}</div>
                    ))}
                </div>
            </details>

            <details className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs">
                <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">Run provenance and resource use</summary>
                <div className="mt-2 space-y-1 text-[var(--text-secondary)]">
                    <div>Sequence-QC manifest SHA-256: <span className="font-mono">{result.authority.sequence_qc_manifest_sha256}</span></div>
                    <div>Construct-verification manifest SHA-256: <span className="font-mono">{result.authority.construct_verification_manifest_sha256}</span></div>
                    <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-all text-[10px]">{JSON.stringify(result.execution_resources, null, 2)}</pre>
                </div>
            </details>

            <details className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs">
                <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">Run details</summary>
                <div className="mt-2 space-y-1 text-[var(--text-secondary)]">
                    <div>Threshold profile: {verification.threshold_profile.id} v{verification.threshold_profile.version} · {verification.threshold_profile.calibration_status}</div>
                    <div>Artifact set SHA-256: <span className="font-mono">{result.authority.artifact_set_sha256}</span></div>
                    <div>GPU: not applicable. This workflow consumes existing FASTQ and does not invoke Dorado.</div>
                </div>
            </details>
        </div>
    );
}
