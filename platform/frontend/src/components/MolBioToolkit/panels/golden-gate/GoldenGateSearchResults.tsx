import type { SearchResult, SearchSolution } from '../../../../lib/goldenGateDesign';
import { ggBtnPrimary, ggBtnSm, ggCard, ggTable, ggTd, ggTh } from './Fields';

/** A native search candidate is not yet a prepared physical design. */
export function GoldenGateSearchResults({
  result: r,
  selectedIndex,
  onSelect,
}: {
  result: SearchResult;
  selectedIndex: number | null;
  onSelect: (index: number, solution: SearchSolution) => void;
}) {
  const scope = r.search_scope;
  return (
    <section aria-label="Native Golden Gate search results" className={`${ggCard} text-xs text-slate-200`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-slate-100">{r.status}</h3>
        <span className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-0.5 font-mono text-[11px] text-cyan-200">
          {r.dataset_id ?? 'unscored'} · {r.metric_version}
        </span>
      </div>
      <p className="text-[11px] text-slate-400">
        {r.metric_version} · {r.dataset_id ?? 'unscored'} · {r.condition_use} · {r.scope}
      </p>
      <p className="text-[11px] text-slate-300">
        {scope.algorithm}; {scope.attempted} attempted / {scope.scored} scored; domain {scope.domain_size}. Search{' '}
        {scope.complete ? 'complete within the stated domain' : 'incomplete / bounded'}; optimality{' '}
        {scope.optimality_proven ? 'proven within stated domain' : 'not proven'}.
      </p>
      <p className="text-[11px] text-slate-400">
        Objective {scope.objective}. Tie-break: {scope.tie_break}.
      </p>
      <p className="text-[11px] text-slate-400">
        Seed {r.settings.seed}; evaluation budget {r.settings.evaluation_budget}; restarts {r.settings.restarts}; exact limit {r.settings.exact_limit}; alternatives {r.settings.alternatives}; unique classes {String(r.settings.unique_classes)}; exclude palindromes {String(r.settings.exclude_palindromes)}; ranking {r.settings.ranking_mode}.
      </p>
      {r.diagnostics.length > 0 && (
        <ul className="list-disc space-y-0.5 pl-4 text-[11px] text-amber-200">
          {r.diagnostics.map((d, i) => (
            <li key={i}>{d}</li>
          ))}
        </ul>
      )}
      {!r.solutions.length && (
        <p className="rounded-lg border border-slate-700/80 bg-slate-950/60 px-3 py-2 text-xs text-slate-400">
          No candidate returned. This is not a claim of global infeasibility; manual designs remain available.
        </p>
      )}
      {r.solutions.length > 0 && (
        <div className="overflow-x-auto">
          <table className={ggTable}>
            <caption className="pb-1.5 text-left text-[11px] text-slate-400">
              Explicit best-found candidates; selecting does not run another search
            </caption>
            <thead>
              <tr>
                <th className={ggTh}>Candidate</th>
                <th className={ggTh}>Junctions</th>
                <th className={ggTh}>Estimated set correctness</th>
                <th className={ggTh}>Fusion starts / segment lengths</th>
                <th className={ggTh}>Size penalty</th>
              </tr>
            </thead>
            <tbody>
              {r.solutions.map((s, i) => (
                <tr key={i} className="hover:bg-slate-800/40">
                  <td className={ggTd}>
                    <button
                      type="button"
                      aria-pressed={selectedIndex === i}
                      className={selectedIndex === i ? ggBtnPrimary : ggBtnSm}
                      onClick={() => onSelect(i, structuredClone(s))}
                    >
                      Select search candidate {i + 1}
                    </button>
                  </td>
                  <td className={`${ggTd} font-mono text-cyan-200`}>{s.junctions.join(' ')}</td>
                  <td className={`${ggTd} font-mono tabular-nums`}>
                    {s.f_set !== null ? `${(s.f_set * 100).toFixed(2)}% (${s.f_set})` : 'unavailable'} (log{' '}
                    {s.log_f_set ?? 'unavailable'})
                  </td>
                  <td className={`${ggTd} font-mono text-[11px]`}>
                    {s.cuts?.map(c => `${c.position}: ${c.sequence}`).join('; ') ?? 'no target coordinates'} /{' '}
                    {s.fragment_lengths?.join(', ') ?? 'not calculated'}
                  </td>
                  <td className={`${ggTd} font-mono`}>{s.size_penalty ?? 'not applicable'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="text-[11px] text-slate-400">
        Segment lengths are distances between fusion starts, not prepared amplicon lengths. Physical preparations and primer tradeoffs must be calculated by the design owner before retaining a complete workup.
      </p>
    </section>
  );
}
