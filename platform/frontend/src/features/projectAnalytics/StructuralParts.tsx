import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { api } from '../../lib/api/http';
import { downloadTsv } from './projectAnalyticsApi';

type Part = { run_id: string; status: string; kind?: string };
type Batch = { batch_id: string; parts: Part[] };
type CombinedRow = {
    run_id?: string;
    ordinal?: number;
    reference: boolean;
    design_id: string;
    data: Record<string, unknown>;
};
type Combined = {
    parts?: Part[];
    models: number;
    selected: number;
    pairs: number;
    missing_pairs: number;
    minimum_missing_pairs?: number;
    missing_examples: string[][];
    unavailable: string[];
    rows: CombinedRow[];
};
const base = '/api/analytics/structural-batch';
const active = (p: Part) => p.status === 'queued' || p.status === 'running';

function cell(value: unknown): string | number {
    return typeof value === 'number' || typeof value === 'string' ? value : '';
}

function num(value: unknown, digits = 2): string {
    return typeof value === 'number' && Number.isFinite(value) ? value.toFixed(digits) : '—';
}

function CombinedRows({ batch }: { batch: Batch }) {
    const [shown, setShown] = useState(false);
    const query = useQuery({
        queryKey: ['combined-structural', batch.batch_id, batch.parts.map((p) => p.status)],
        enabled: shown,
        queryFn: async ({ signal }) => (await api.get<Combined>(`${base}/${encodeURIComponent(batch.batch_id)}`, { signal })).data,
    });
    const data = query.data;

    function downloadJson() {
        const a = document.createElement('a');
        a.href = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' }));
        a.download = `structural-${batch.batch_id}.json`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    }

    function exportTsv() {
        if (!data) return;
        const isSurface = data.rows.some((r) => Boolean((r.data as { whole_domain?: unknown }).whole_domain)) || (!data.rows.length && data.parts?.[0]?.kind === 'surface');
        if (isSurface) {
            downloadTsv(
                `structural-${batch.batch_id}.tsv`,
                ['part', 'role', 'job_id', 'design_id', 'job_name', 'sasa_A2', 'exposed_net_charge', 'mean_esp_kTe', 'dipole_D', 'salt_bridges'],
                data.rows.map((r, i) => {
                    const wd = (r.data.whole_domain ?? {}) as Record<string, unknown>;
                    return [
                        r.ordinal ?? i + 1,
                        r.reference ? 'reference' : 'target',
                        String(r.data.job_id ?? ''),
                        r.design_id,
                        String(r.data.job_name ?? ''),
                        cell(wd.sasa),
                        cell(wd.exposed_net_charge),
                        cell(wd.mean_esp_kTe),
                        cell(r.data.dipole_magnitude_debye),
                        cell(r.data.salt_bridge_count),
                    ];
                }),
            );
        } else {
            downloadTsv(
                `structural-${batch.batch_id}.tsv`,
                ['part', 'role', 'job_id', 'design_id', 'job_name', 'n_models', 'mean_rmsf_A', 'peak_rmsf_A'],
                data.rows.map((r, i) => [
                    r.ordinal ?? i + 1,
                    r.reference ? 'reference' : 'target',
                    String(r.data.job_id ?? ''),
                    r.design_id,
                    String(r.data.job_name ?? ''),
                    cell(r.data.n_models),
                    cell(r.data.mean_rmsf_angstrom),
                    cell(r.data.peak_rmsf_angstrom),
                ]),
            );
        }
    }

    const isSurface = Boolean(data?.rows.some((r) => Boolean((r.data as { whole_domain?: unknown }).whole_domain)) || (data && !data.rows.length && data.parts?.[0]?.kind === 'surface'));
    const missingCount = data ? (data.unavailable.length > 0 ? Math.max(data.missing_pairs, data.minimum_missing_pairs ?? data.missing_pairs) : data.missing_pairs) : 0;

    return (
        <>
            <button type="button" className="text-accent" aria-expanded={shown} onClick={() => setShown(!shown)}>
                Combined rows
            </button>
            {shown &&
                (data ? (
                    <div className="mt-2 w-full min-w-0 max-w-full space-y-2 overflow-hidden rounded-lg border border-border-primary bg-surface p-3 text-xs">
                        <p>
                            {data.models} distinct models · {data.selected} selected inputs · {data.pairs} observed pairs ·{' '}
                            {data.unavailable.length > 0
                                ? `at least ${missingCount} missing pairs (${data.missing_pairs} among identified models)`
                                : `${data.missing_pairs} missing among identified models`}
                        </p>
                        {data.unavailable.length > 0 && (
                            <p className="text-amber-300">
                                {data.unavailable.length} {data.unavailable.length === 1 ? 'part' : 'parts'} without readable results. Coverage is partial.
                            </p>
                        )}
                        {data.missing_examples.length > 0 && (
                            <p className="break-words">Not compared: {data.missing_examples.map((pair) => pair.join(' / ')).join('; ')}</p>
                        )}
                        <div className="flex flex-wrap gap-3">
                            <button type="button" className="text-accent underline" onClick={exportTsv}>
                                Download combined TSV
                            </button>
                            <button type="button" className="text-accent underline" onClick={downloadJson}>
                                Export rows, comparisons and part membership (JSON)
                            </button>
                        </div>
                        <div className="max-h-64 w-full max-w-full overflow-auto">
                            <table className="w-full min-w-[560px] border-collapse text-xs">
                                <thead>
                                    <tr className="border-b border-border-primary text-content-muted">
                                        <th className="px-2 py-1 text-left">Part</th>
                                        <th className="px-2 py-1 text-left">Structure</th>
                                        <th className="px-2 py-1 text-left">Role</th>
                                        {isSurface ? (
                                            <>
                                                <th className="px-2 py-1 text-right">SASA</th>
                                                <th className="px-2 py-1 text-right">Net Q</th>
                                                <th className="px-2 py-1 text-right">ESP</th>
                                            </>
                                        ) : (
                                            <>
                                                <th className="px-2 py-1 text-right">Models</th>
                                                <th className="px-2 py-1 text-right">Mean RMSF</th>
                                            </>
                                        )}
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-border-primary">
                                    {data.rows.map((r, i) => {
                                        const wd = (r.data.whole_domain ?? {}) as Record<string, unknown>;
                                        const label = String(r.data.job_name ?? r.data.job_id ?? r.design_id);
                                        return (
                                            <tr key={`${r.run_id ?? i}:${r.design_id}:${i}`}>
                                                <td className="px-2 py-1 whitespace-nowrap text-content-muted">
                                                    {r.ordinal ? `Part ${r.ordinal}` : '—'}
                                                </td>
                                                <td className="max-w-[18rem] px-2 py-1 break-words">
                                                    <Link className="break-all text-accent" to={`/subjects/${encodeURIComponent('structure:' + r.design_id)}`}>
                                                        {label}
                                                    </Link>
                                                    <span className="ml-1.5 font-mono text-[10px] text-content-muted">{r.design_id}</span>
                                                </td>
                                                <td className="px-2 py-1 whitespace-nowrap">
                                                    {r.reference ? 'Reference' : 'Target'}
                                                </td>
                                                {isSurface ? (
                                                    <>
                                                        <td className="px-2 py-1 text-right font-mono whitespace-nowrap">{num(wd.sasa, 0)}</td>
                                                        <td className="px-2 py-1 text-right font-mono whitespace-nowrap">{num(wd.exposed_net_charge, 1)}</td>
                                                        <td className="px-2 py-1 text-right font-mono whitespace-nowrap">{num(wd.mean_esp_kTe, 3)}</td>
                                                    </>
                                                ) : (
                                                    <>
                                                        <td className="px-2 py-1 text-right font-mono whitespace-nowrap">{String(r.data.n_models ?? '—')}</td>
                                                        <td className="px-2 py-1 text-right font-mono whitespace-nowrap">{num(r.data.mean_rmsf_angstrom, 2)}</td>
                                                    </>
                                                )}
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    </div>
                ) : (
                    <p>{query.isError ? 'Combined results unavailable.' : 'Reading saved rows…'}</p>
                ))}
        </>
    );
}

export default function StructuralParts({ runId, open }: { runId: string; open: (id: string) => void }) {
    const query = useQuery({
        queryKey: ['structural-parts', runId],
        queryFn: async ({ signal }) => (await api.get<{ batches: Batch[] }>(`${base}/by-run/${encodeURIComponent(runId)}`, { signal })).data.batches,
        refetchInterval: (q) => (q.state.data?.some((b) => b.parts.some(active)) ? 5000 : false),
    });
    if (query.isError) return <p>Related parts unavailable.</p>;
    return (
        <>
            {query.data?.map((b, i) => (
                <div className="space-y-1 text-xs" key={b.batch_id}>
                    <div className="flex flex-wrap items-center gap-3">
                        {query.data.length > 1 && <span>Selection {i + 1}</span>}
                        {b.parts.map((p, n) => (
                            <button
                                type="button"
                                key={n}
                                disabled={p.run_id === runId || p.status === 'unavailable'}
                                className="text-accent disabled:text-content-muted"
                                onClick={() => open(p.run_id)}
                            >
                                Part {n + 1} · {p.status}
                            </button>
                        ))}
                        <CombinedRows batch={b} />
                    </div>
                </div>
            ))}
        </>
    );
}
