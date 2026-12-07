import type { GcpQuotaSummary } from '../lib/api';
import { summarizeGcpQuotaTiles } from '../lib/api/gcpAdvisor';

const TILE_CLS = 'flex flex-col justify-between gap-1 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)]/70 px-3 py-2 text-xs';

/** Clean 4-tile GCP quota & regional capacity summary (replaces raw per-region text walls). */
export function GcpQuotaTiles({ quotas }: { quotas: GcpQuotaSummary | null }) {
    if (!quotas) return null;
    if (!quotas.quotas_available) {
        return (
            <div aria-label="GCP quota notice" className="rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-3 py-2 text-xs text-[var(--text-muted)]">
                {quotas.notice || 'Cloud Quotas unavailable; refresh and VM creation remain enabled.'}
            </div>
        );
    }
    const summary = summarizeGcpQuotaTiles(quotas);
    if (!summary) return null;

    const g4SpotZero = summary.g4Preempt === '0';
    const g4StdZero = summary.g4Standard === '0';
    const g2SpotZero = summary.g2Preempt === '0';
    const g2StdZero = summary.g2Standard === '0';

    return (
        <div aria-label="GCP quota summary" className="space-y-1.5">
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                <div className={TILE_CLS}>
                    <div className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--text-muted)]">Global GPU Cap</div>
                    <div className="flex items-baseline gap-1.5">
                        <span className="text-base font-semibold tabular-nums text-[var(--text-primary)]">{summary.globalGpu}</span>
                        <span className="text-[11px] text-[var(--text-muted)]">concurrent project-wide</span>
                    </div>
                </div>

                <div className={TILE_CLS} title={summary.g4Title || undefined}>
                    <div className="flex items-center justify-between gap-1">
                        <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--text-muted)]">G4 Blackwell</span>
                        {summary.g4RegionCount > 0 && <span className="text-[10px] text-[var(--text-muted)]">{summary.g4RegionCount} US regions</span>}
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px] tabular-nums">
                        <span className={`rounded-md border px-1.5 py-0.5 font-medium ${g4SpotZero ? 'border-slate-600/40 bg-slate-800/40 text-slate-400' : 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200'}`}>
                            Spot/Flex: {summary.g4Preempt}/reg
                        </span>
                        <span className={`rounded-md border px-1.5 py-0.5 font-medium ${g4StdZero ? 'border-slate-600/40 bg-slate-800/40 text-slate-400' : 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200'}`}>
                            Std: {summary.g4Standard}
                        </span>
                    </div>
                </div>

                <div className={TILE_CLS} title={summary.g2Title || undefined}>
                    <div className="flex items-center justify-between gap-1">
                        <span className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--text-muted)]">G2 NVIDIA L4</span>
                        {summary.g2RegionCount > 0 && <span className="text-[10px] text-[var(--text-muted)]">{summary.g2RegionCount} US regions</span>}
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5 text-[11px] tabular-nums">
                        <span className={`rounded-md border px-1.5 py-0.5 font-medium ${g2SpotZero ? 'border-slate-600/40 bg-slate-800/40 text-slate-400' : 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200'}`}>
                            Spot/Flex: {summary.g2Preempt}/reg
                        </span>
                        <span className={`rounded-md border px-1.5 py-0.5 font-medium ${g2StdZero ? 'border-slate-600/40 bg-slate-800/40 text-slate-400' : 'border-emerald-500/35 bg-emerald-500/10 text-emerald-200'}`}>
                            Std: {summary.g2Standard}/reg
                        </span>
                    </div>
                </div>

                <div className={TILE_CLS} title={summary.storageTitle || undefined}>
                    <div className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--text-muted)]">Storage / Region</div>
                    <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] tabular-nums text-[var(--text-secondary)]">
                        <span>Hyperdisk: <strong className="font-semibold text-[var(--text-primary)]">{summary.hyperdisk}</strong></span>
                        {summary.localSsdG4 && <span>G4 NVMe: <strong className="font-semibold text-emerald-200">{summary.localSsdG4}</strong></span>}
                        {summary.localSsdG2 && <span className="text-[var(--text-muted)]">G2 NVMe: {summary.localSsdG2}</span>}
                    </div>
                </div>
            </div>
            {quotas.notice && <p className="text-[11px] text-[var(--text-muted)]">{quotas.notice}</p>}
        </div>
    );
}

