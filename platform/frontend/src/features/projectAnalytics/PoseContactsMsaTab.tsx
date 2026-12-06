import { useMemo, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { Play, Link2 } from 'lucide-react';
import type { Job } from '../../lib/api';
import { Button } from '../../components/ui/Button';
import {
    createCohortCompare,
    fetchCohortCompare,
    type CohortCompareResponse,
    type CohortContactRow,
} from '../analytics/cohortCompareApi';
import {
    listLinkableProjectMsas,
    projectMsaConservation,
    type MsaConservationProjection,
    type ProjectAnalyticsConfig,
} from './projectAnalyticsApi';

interface PoseContactsMsaTabProps {
    projectId: string;
    jobs: readonly Job[];
    config: ProjectAnalyticsConfig;
    cohortRunId: string | null;
    onCohortRunIdChange: (runId: string) => void;
    msaProjection: MsaConservationProjection | null;
    onMsaProjectionChange: (proj: MsaConservationProjection | null) => void;
    onFocusResidueInMolstar: (pos: number) => void;
}

export function PoseContactsMsaTab({
    projectId,
    jobs,
    config,
    cohortRunId,
    onCohortRunIdChange,
    msaProjection,
    onMsaProjectionChange,
    onFocusResidueInMolstar,
}: PoseContactsMsaTabProps) {
    const [zoomDocked, setZoomDocked] = useState(false);
    const [selectedMsaReceiptId, setSelectedMsaReceiptId] = useState<string>(config.linked_msa_receipt_id ?? '');
    const [contactFilter, setContactFilter] = useState<'all' | '50' | 'sig'>('50');

    const msaListQuery = useQuery({
        queryKey: ['project-linkable-msas', projectId],
        queryFn: ({ signal }) => listLinkableProjectMsas(projectId, signal),
    });

    const startCohortMutation = useMutation({
        mutationFn: async () => createCohortCompare({
            job_ids: jobs.map((j) => j.id).slice(0, 24),
            reference_label: config.reference_label,
            reference_numbering_offset: config.reference_offset,
            plddt_threshold: config.rigid_core_plddt_cutoff,
            alignment_mode: 'sequence_global',
        }),
        onSuccess: (resp) => {
            if (resp.data.run_id) onCohortRunIdChange(resp.data.run_id);
        },
    });

    const cohortQuery = useQuery({
        queryKey: ['project-cohort-compare', cohortRunId],
        enabled: Boolean(cohortRunId),
        queryFn: ({ signal }) => fetchCohortCompare(cohortRunId!, undefined, signal),
        refetchInterval: (q) => {
            const st = q.state.data?.status;
            return st && ['completed', 'failed'].includes(st) ? false : 2000;
        },
    });

    const completed: CohortCompareResponse | null = cohortQuery.data?.status === 'completed'
        ? cohortQuery.data
        : null;

    const projectMsaMutation = useMutation({
        mutationFn: async (receiptId: string) => {
            const contacts = completed?.contacts ?? [];
            const residues = completed?.residue_plddt ?? [];
            const resByPos = new Map<number, string>();
            for (const c of contacts) {
                if (c.reference_residue) resByPos.set(c.aligned_pos, c.reference_residue);
            }
            const positions = residues.map((r) => ({
                aligned_pos: r.aligned_pos,
                residue: (resByPos.get(r.aligned_pos) || r.canonical_label.replace(/[^A-Za-z]/g, '') || 'X').slice(0, 1),
            }));
            return projectMsaConservation(projectId, {
                receipt_id: receiptId,
                positions: positions.length > 0 ? positions : undefined,
            });
        },
        onSuccess: (proj) => onMsaProjectionChange(proj),
    });

    const conservationByPos = useMemo(() => {
        const map = new Map<number, { cons: number | null; occ: number | null }>();
        for (const pt of msaProjection?.tracks ?? []) {
            map.set(pt.aligned_pos, { cons: pt.conservation_entropy, occ: pt.occupancy });
        }
        return map;
    }, [msaProjection]);

    const posePoints = useMemo(() => {
        const models = completed?.models ?? [];
        return models
            .filter((m) => typeof m.partner_lrmsd === 'number' && typeof m.partner_tilt_deg === 'number')
            .map((m) => ({
                id: m.design_id,
                jobName: m.job_name,
                lrmsd: m.partner_lrmsd!,
                tilt: m.partner_tilt_deg!,
                iptm: m.iptm,
            }));
    }, [completed]);

    const wholeDomainDelta = useMemo(() => {
        const runs = completed?.runs ?? [];
        const rows = completed?.residue_plddt ?? [];
        return runs.map((run) => {
            let sum = 0;
            let count = 0;
            for (const r of rows) {
                const d = r.per_run_delta_plddt?.[run.job_id];
                if (typeof d === 'number' && Number.isFinite(d)) {
                    sum += d;
                    count += 1;
                }
            }
            return {
                jobId: run.job_id,
                label: run.job_name,
                meanDelta: count > 0 ? sum / count : null,
            };
        }).filter((entry) => entry.meanDelta !== null);
    }, [completed]);

    const minContactQ = (row: CohortContactRow): number | null => {
        const qs = Object.values(row.per_run ?? {})
            .map((cell) => cell.fdr_q)
            .filter((q): q is number => typeof q === 'number' && Number.isFinite(q));
        return qs.length > 0 ? Math.min(...qs) : null;
    };

    const filteredContacts = useMemo<CohortContactRow[]>(() => {
        const rows = completed?.contacts ?? [];
        return rows.filter((row) => {
            if (contactFilter === 'sig') {
                const q = minContactQ(row);
                return q !== null && q < 0.05;
            }
            if (contactFilter === '50') {
                return Object.values(row.per_run ?? {}).some((entry) => (entry.persistence ?? 0) >= 0.5);
            }
            return true;
        }).slice(0, 40);
    }, [completed, contactFilter]);

    return (
        <div className="space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border-primary bg-surface-secondary p-3 text-xs">
                <div className="flex flex-wrap items-center gap-2">
                    <span className="font-bold text-content-primary">Cohort Contacts &amp; Family MSA Bridge</span>
                    <span className="rounded-full border border-border-primary bg-surface px-2.5 py-0.5 font-mono text-content-muted">
                        cohort_structural_compare_v1: {cohortQuery.data?.status ?? 'idle'}
                    </span>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <select
                        aria-label="Link project Family MSA"
                        value={selectedMsaReceiptId}
                        onChange={(e) => setSelectedMsaReceiptId(e.target.value)}
                        className="rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                    >
                        <option value="">Select linked Family MSA…</option>
                        {(msaListQuery.data ?? []).map((msa) => (
                            <option key={msa.receipt_id} value={msa.receipt_id}>
                                {msa.title} ({msa.sequence_count} seqs · {msa.entity_kind === 'family_msa_import' ? 'Import' : 'Native'})
                            </option>
                        ))}
                    </select>
                    <Button
                        size="sm"
                        variant="secondary"
                        disabled={!selectedMsaReceiptId || projectMsaMutation.isPending || !completed}
                        onClick={() => projectMsaMutation.mutate(selectedMsaReceiptId)}
                    >
                        <Link2 className="h-3.5 w-3.5" />
                        {projectMsaMutation.isPending ? 'Projecting…' : 'Project MSA Conservation'}
                    </Button>
                    <Button
                        size="sm"
                        disabled={startCohortMutation.isPending || jobs.length < 2}
                        onClick={() => startCohortMutation.mutate()}
                    >
                        <Play className="h-3.5 w-3.5" /> Run Cohort Contacts &amp; Pose
                    </Button>
                </div>
            </div>

            <div className="grid grid-cols-1 gap-4 xl:grid-cols-12">
                {/* Left: 2D Pose Geometry Scatter + Whole-Domain Delta-pLDDT */}
                <section className="space-y-3 rounded-xl border border-border-primary bg-surface-secondary p-4 xl:col-span-6">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                            <h2 className="text-sm font-bold text-content-primary">
                                3D Pose Geometry Landscape (Partner L-RMSD vs Tilt °)
                            </h2>
                            <p className="text-xs text-content-muted">
                                Docked (&lt; 3 Å, &lt; 12°) · Tilted · Ejected (&gt; 40 Å) regimes
                            </p>
                        </div>
                        <div className="flex gap-1">
                            <Button size="sm" variant={zoomDocked ? 'secondary' : 'primary'} onClick={() => setZoomDocked(false)}>
                                Full Log-X
                            </Button>
                            <Button size="sm" variant={zoomDocked ? 'primary' : 'secondary'} onClick={() => setZoomDocked(true)}>
                                Docked Zoom (0–6 Å)
                            </Button>
                        </div>
                    </div>

                    {posePoints.length > 0 ? (
                        <PoseScatterSvg points={posePoints} zoomDocked={zoomDocked} />
                    ) : (
                        <p className="rounded-lg border border-border-primary bg-surface p-4 text-xs text-content-muted">
                            Run Cohort Contacts &amp; Pose on 2+ complex jobs to plot partner L-RMSD vs tilt angle.
                        </p>
                    )}

                    {wholeDomainDelta.length > 0 && (
                        <div className="space-y-2 border-t border-border-primary pt-3">
                            <h3 className="text-xs font-bold text-content-primary">Whole-Domain Mean Apo→Holo ΔpLDDT</h3>
                            <div className="space-y-1.5 text-xs">
                                {wholeDomainDelta.map((entry) => {
                                    const d = entry.meanDelta ?? 0;
                                    const pct = Math.min(100, Math.abs(d) * 18);
                                    return (
                                        <div key={entry.jobId} className="grid grid-cols-12 items-center gap-2">
                                            <span className="col-span-5 truncate text-content-muted">{entry.label}</span>
                                            <div className="col-span-5 h-2 rounded-full bg-surface">
                                                <div
                                                    className={`h-2 rounded-full ${d >= 0 ? 'bg-success' : 'bg-error'}`}
                                                    style={{ width: `${Math.max(4, pct)}%` }}
                                                />
                                            </div>
                                            <span className="col-span-2 text-right font-mono font-semibold text-content-primary">
                                                {d >= 0 ? `+${d.toFixed(2)}` : d.toFixed(2)}
                                            </span>
                                        </div>
                                    );
                                })}
                            </div>
                        </div>
                    )}
                </section>

                {/* Right: Contact Persistence Heatmap + MSA Conservation Track */}
                <section className="space-y-3 rounded-xl border border-border-primary bg-surface-secondary p-4 xl:col-span-6">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                            <h2 className="text-sm font-bold text-content-primary">
                                Interface Contact Persistence (&lt; 4.5 Å) + MSA Conservation
                            </h2>
                            <p className="text-xs text-content-muted">
                                {msaProjection
                                    ? `Linked: ${msaProjection.title} (${msaProjection.n_taxa} taxa · ${(msaProjection.sequence_identity * 100).toFixed(0)}% ID · semi-global)`
                                    : 'Link a project Family MSA above to overlay normalized Shannon-entropy conservation (1 − H).'}
                            </p>
                        </div>
                        <select
                            aria-label="Contact persistence filter"
                            value={contactFilter}
                            onChange={(e) => setContactFilter(e.target.value as 'all' | '50' | 'sig')}
                            className="rounded-lg border border-border-primary bg-surface-tertiary px-2 py-1 text-xs text-content-primary"
                        >
                            <option value="50">≥ 50% persistence</option>
                            <option value="sig">BH-FDR q &lt; 0.05</option>
                            <option value="all">All contacting sites</option>
                        </select>
                    </div>

                    {filteredContacts.length === 0 ? (
                        <p className="rounded-lg border border-border-primary bg-surface p-4 text-xs text-content-muted">
                            No contact rows match the active filter yet.
                        </p>
                    ) : (
                        <div className="max-h-96 overflow-auto">
                            <table className="w-full border-collapse text-xs">
                                <thead>
                                    <tr className="border-b border-border-primary text-content-muted">
                                        <th className="py-1.5 text-left">Site</th>
                                        <th className="py-1.5 text-left">MSA (1−H)</th>
                                        {(completed?.runs ?? []).slice(0, 6).map((r) => (
                                            <th key={r.job_id} className="max-w-[72px] truncate py-1.5 text-center" title={r.job_name}>
                                                {r.job_name.slice(0, 10)}
                                            </th>
                                        ))}
                                        <th className="py-1.5 text-right">BH q</th>
                                    </tr>
                                </thead>
                                <tbody className="divide-y divide-border-primary">
                                    {filteredContacts.map((row) => {
                                        const consEntry = conservationByPos.get(row.aligned_pos);
                                        const consVal = consEntry?.cons ?? null;
                                        return (
                                            <tr
                                                key={row.aligned_pos}
                                                onClick={() => onFocusResidueInMolstar(row.aligned_pos)}
                                                className="cursor-pointer hover:bg-surface"
                                            >
                                                <td className="py-1.5 font-mono font-semibold text-content-primary">
                                                    {row.canonical_label}
                                                </td>
                                                <td className="py-1.5">
                                                    {consVal !== null ? (
                                                        <div className="flex items-center gap-1.5">
                                                            <div className="h-2 w-14 rounded-full bg-surface">
                                                                <div
                                                                    className="h-2 rounded-full bg-accent"
                                                                    style={{ width: `${Math.round(consVal * 100)}%` }}
                                                                />
                                                            </div>
                                                            <span className="font-mono text-content-muted">{consVal.toFixed(2)}</span>
                                                        </div>
                                                    ) : (
                                                        <span className="text-content-muted">—</span>
                                                    )}
                                                </td>
                                                {(completed?.runs ?? []).slice(0, 6).map((run) => {
                                                    const pers = row.per_run?.[run.job_id]?.persistence ?? 0;
                                                    return (
                                                        <td key={run.job_id} className="py-1.5 text-center font-mono text-content-primary">
                                                            {Math.round(pers * 100)}%
                                                        </td>
                                                    );
                                                })}
                                                <td className="py-1.5 text-right font-mono text-content-muted">
                                                    {(() => {
                                                        const q = minContactQ(row);
                                                        return q !== null ? q.toExponential(1) : '—';
                                                    })()}
                                                </td>
                                            </tr>
                                        );
                                    })}
                                </tbody>
                            </table>
                        </div>
                    )}
                </section>
            </div>
        </div>
    );
}

function PoseScatterSvg({
    points,
    zoomDocked,
}: {
    points: Array<{ id: string; jobName: string; lrmsd: number; tilt: number; iptm: number | null }>;
    zoomDocked: boolean;
}) {
    const W = 460;
    const H = 260;
    const pL = 44;
    const pR = 16;
    const pT = 16;
    const pB = 34;
    const maxY = zoomDocked ? 26 : 170;
    const sx = (x: number) => {
        if (zoomDocked) return pL + (Math.min(6, x) / 6) * (W - pL - pR);
        const lx = Math.log10(Math.max(0.2, x));
        return pL + ((lx - Math.log10(0.2)) / (Math.log10(90) - Math.log10(0.2))) * (W - pL - pR);
    };
    const sy = (y: number) => H - pB - (Math.min(maxY, y) / maxY) * (H - pT - pB);
    const dockX = sx(3.0);
    const dockY = sy(12);

    return (
        <div className="rounded-lg border border-border-primary bg-surface p-2">
            <svg viewBox={`0 0 ${W} ${H}`} className="h-auto w-full">
                <rect x={pL} y={pT} width={W - pL - pR} height={H - pT - pB} fill="none" stroke="currentColor" strokeOpacity={0.2} rx={4} />
                <rect x={pL} y={dockY} width={Math.max(0, dockX - pL)} height={Math.max(0, H - pB - dockY)} fill="#54d8a2" fillOpacity={0.09} />
                <text x={pL + 6} y={H - pB - 6} fontSize={11} fill="#54d8a2">Docked (&lt;3 Å, &lt;12°)</text>
                {points.map((pt) => {
                    if (zoomDocked && (pt.lrmsd > 6 || pt.tilt > 26)) return null;
                    return (
                        <circle
                            key={pt.id}
                            cx={sx(pt.lrmsd)}
                            cy={sy(pt.tilt)}
                            r={4.2}
                            fill="#83a7ff"
                            fillOpacity={0.85}
                            stroke="#0b1020"
                            strokeWidth={0.8}
                        >
                            <title>{`${pt.jobName}: L-RMSD=${pt.lrmsd.toFixed(2)} Å, Tilt=${pt.tilt.toFixed(1)}°`}</title>
                        </circle>
                    );
                })}
                <text x={W / 2} y={H - 8} textAnchor="middle" fontSize={11} fill="currentColor" opacity={0.7}>
                    Partner L-RMSD (Å{zoomDocked ? ' · linear zoom' : ' · log scale'})
                </text>
            </svg>
        </div>
    );
}
