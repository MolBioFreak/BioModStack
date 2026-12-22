import type { SuggestGoldenGateProposal } from '../../../../lib/api';
import { ggBtnSm } from './Fields';

const copy = (text: string) => {
  void navigator.clipboard?.writeText(text);
};

/** FASTA text of everything to order, one record per bare part. */
export const orderFasta = (proposal: SuggestGoldenGateProposal): string =>
  (proposal.prepared_fragments ?? [])
    .filter(r => r.order_sequence)
    .map(r => `>${r.name} ${r.tailed_length ?? r.order_sequence!.length} bp\n${r.order_sequence}`)
    .join('\n');

/** CSV text: name,length_bp,sequence. */
export const orderCsv = (proposal: SuggestGoldenGateProposal): string =>
  [
    'name,length_bp,sequence',
    ...(proposal.prepared_fragments ?? [])
      .filter(r => r.order_sequence)
      .map(r => `${r.name},${r.tailed_length ?? r.order_sequence!.length},${r.order_sequence}`),
  ].join('\n');

/** What to order for one plan: bare parts get their sequence with Type IIS flanks; pre-configured parts are used as supplied. */
export function GoldenGateOrderList({ proposal }: { proposal: SuggestGoldenGateProposal }) {
  const rows = proposal.prepared_fragments ?? [];
  if (rows.length === 0 && !proposal.order_summary) return null;
  const summary = proposal.order_summary;
  const toOrder = rows.filter(r => r.order_sequence);
  const total =
    summary?.order_total_bp ??
    toOrder.reduce((n, r) => n + (r.tailed_length ?? r.order_sequence!.length), 0);
  const method = summary?.method ?? rows.find(r => r.preparation !== 'donor')?.preparation ?? 'synthesis';

  return (
    <div aria-label="Order list" className="space-y-2 rounded-lg border border-slate-700/80 bg-slate-950/80 p-2.5 text-xs">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="font-semibold text-slate-100">Order list</div>
        {toOrder.length > 0 && (
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className={`${ggBtnSm} text-cyan-300`} onClick={() => copy(orderCsv(proposal))}>
              Copy all as CSV
            </button>
            <button type="button" className={`${ggBtnSm} text-cyan-300`} onClick={() => copy(orderFasta(proposal))}>
              Copy all as FASTA
            </button>
          </div>
        )}
      </div>
      <div className="text-slate-300">
        {toOrder.length} to order by {method} · total {total.toLocaleString()} bp
        {proposal.final_sequence ? ` · final product ${proposal.final_sequence.length.toLocaleString()} bp` : ''}
        {summary ? ` · ${summary.prepared_parts} used as supplied` : ''}
      </div>
      <ul className="space-y-1.5">
        {rows.map((r, i) => (
          <li key={`${r.part_id}-${i}`} className="rounded border border-slate-800/80 bg-slate-900/50 p-2 text-slate-300">
            {r.order_sequence ? (
              <div className="space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span>
                    <span className="font-semibold text-slate-100">{r.name}</span> ·{' '}
                    {(r.tailed_length ?? r.order_sequence.length).toLocaleString()} bp
                    {r.payload_length != null ? ` (${r.payload_length.toLocaleString()} bp payload)` : ''}
                  </span>
                  <button
                    type="button"
                    className={`${ggBtnSm} text-cyan-300`}
                    onClick={() => copy(r.order_sequence!)}
                  >
                    Copy sequence for {r.name}
                  </button>
                </div>
                <code className="block max-h-20 overflow-auto break-all rounded bg-slate-950 p-1.5 font-mono text-[11px] text-slate-300">
                  {r.order_sequence}
                </code>
                {r.primers?.length > 0 && (
                  <div className="font-mono text-[11px] text-slate-400">Primers: {r.primers.join(', ')}</div>
                )}
              </div>
            ) : (
              <span>
                <span className="font-semibold text-slate-100">{r.name}</span> · used as supplied, nothing to order
                {r.left_overhang || r.right_overhang
                  ? ` (${r.left_overhang ?? '—'} … ${r.right_overhang ?? '—'})`
                  : ''}
              </span>
            )}
          </li>
        ))}
      </ul>
    </div>
  );
}
