import { useState, type ReactNode } from 'react';
import type {
  DomesticationResult,
  Feature,
  FidelityResult,
  GoldenGateDesignResult,
  Primer,
  ReactionResult,
  ReactionRow,
  Solution,
} from '../../../../lib/goldenGateDesign';
import {
  ggBtnPrimary,
  ggBtnSm,
  ggCard,
  ggFieldset,
  ggLegend,
  ggSelect,
  ggTable,
  ggTd,
  ggTh,
} from './Fields';
import { shortEnzymeName } from './GoldenGateEnzymeCards';

const copyText = (text: string) => {
  void navigator.clipboard?.writeText(text);
};

function Messages({ values }: { values: string[] }) {
  if (!values.length) return null;
  return (
    <ul className="list-disc space-y-0.5 pl-4 text-xs text-amber-200/90">
      {values.map((s, i) => (
        <li key={i}>{s}</li>
      ))}
    </ul>
  );
}

function Features({ features }: { features: Feature[] }) {
  if (!features.length) return null;
  return (
    <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-2">
      <table className={ggTable}>
        <caption className="pb-1.5 text-left text-[11px] text-slate-400">
          Mapped annotations · 0-based half-open locations in biological order
        </caption>
        <thead>
          <tr>
            <th className={ggTh}>Name / ID</th>
            <th className={ggTh}>Type</th>
            <th className={ggTh}>Segments</th>
            <th className={ggTh}>Strand</th>
            <th className={ggTh}>CDS codon start</th>
            <th className={ggTh}>Status / frame preserved</th>
            <th className={ggTh}>Qualifiers</th>
          </tr>
        </thead>
        <tbody>
          {features.map(f => (
            <tr key={f.id} className="hover:bg-slate-800/35">
              <td className={`${ggTd} font-medium text-slate-100`}>
                {f.name} / {f.id}
              </td>
              <td className={ggTd}>{f.type}</td>
              <td className={`${ggTd} font-mono text-[11px]`}>
                {f.segments.map(r => `${r.start}–${r.end}${r.wraps_origin ? ' wraps' : ''}`).join(', ')}
              </td>
              <td className={`${ggTd} font-mono`}>{f.strand}</td>
              <td className={`${ggTd} font-mono`}>{f.codon_start ?? 'unknown'}</td>
              <td className={ggTd}>
                {f.status} / {String(f.frame_preserved ?? 'unknown')}
              </td>
              <td className={`${ggTd} text-[11px] text-slate-400`}>
                {Object.entries(f.qualifiers).map(([k, v]) => (
                  <div key={k}>
                    {k}: {Array.isArray(v) ? v.map(String).join('; ') : String(v)}
                  </div>
                ))}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function Reveal({ label, children }: { label: string; children: () => ReactNode }) {
  const [open, setOpen] = useState(false);
  return (
    <section className="space-y-2">
      <button type="button" aria-expanded={open} className={ggBtnSm} onClick={() => setOpen(!open)}>
        {open ? 'Hide' : 'Show'} {label}
      </button>
      {open && <div className="space-y-2">{children()}</div>}
    </section>
  );
}

export interface GoldenGateKpiStripProps {
  productBp: number | null;
  productTopology?: string | null;
  primerCount: number | null;
  primerHint?: string | null;
  fSet: number | null;
  fSetHint?: string | null;
  residualSites: number | null;
  enzymeName?: string | null;
  statusHint?: string | null;
}

export function GoldenGateKpiStrip({
  productBp,
  productTopology,
  primerCount,
  primerHint,
  fSet,
  fSetHint,
  residualSites,
  enzymeName,
  statusHint,
}: GoldenGateKpiStripProps) {
  const shortEnzyme = shortEnzymeName(enzymeName) || enzymeName || 'sites';
  const fSetTone =
    fSet === null
      ? 'text-slate-300'
      : fSet >= 0.95
        ? 'text-emerald-300'
        : fSet >= 0.7
          ? 'text-amber-300'
          : 'text-rose-300';
  const sitesTone =
    residualSites === null
      ? 'text-slate-300'
      : residualSites === 0
        ? 'text-emerald-300'
        : 'text-amber-300';

  return (
    <div
      data-gg-kpi-strip="true"
      className="grid grid-cols-2 gap-2.5 sm:grid-cols-4"
    >
      <div className="rounded-lg border border-slate-700/80 bg-slate-950/75 px-3 py-2.5">
        <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">Product bp</div>
        <div className="mt-1 font-mono text-base font-bold tabular-nums text-slate-100">
          {productBp !== null ? `${productBp.toLocaleString()} bp` : '—'}
        </div>
        <div className="mt-0.5 truncate text-[10px] text-slate-400">
          {productTopology || (productBp !== null ? 'assembled' : 'Run task to compute')}
        </div>
      </div>

      <div className="rounded-lg border border-slate-700/80 bg-slate-950/75 px-3 py-2.5">
        <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">Primers</div>
        <div className="mt-1 font-mono text-base font-bold tabular-nums text-slate-100">
          {primerCount !== null ? `${primerCount} ${primerCount === 1 ? 'oligo' : 'oligos'}` : '—'}
        </div>
        <div className="mt-0.5 truncate text-[10px] text-slate-400">
          {primerHint || (primerCount === 0 ? 'Donor / synthesis' : 'PCR flanks')}
        </div>
      </div>

      <div className="rounded-lg border border-slate-700/80 bg-slate-950/75 px-3 py-2.5">
        <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">Empirical f_set %</div>
        <div className={`mt-1 font-mono text-base font-bold tabular-nums ${fSetTone}`}>
          {fSet !== null ? `${(fSet * 100).toFixed(1)}%` : 'Unscored'}
        </div>
        <div className="mt-0.5 truncate text-[10px] text-slate-400">
          {fSetHint || (fSet !== null ? 'Pryor 2020 model' : 'No reference dataset')}
        </div>
      </div>

      <div className="rounded-lg border border-slate-700/80 bg-slate-950/75 px-3 py-2.5">
        <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-400">Residual Sites / Status</div>
        <div className={`mt-1 font-mono text-base font-bold tabular-nums ${sitesTone}`}>
          {residualSites !== null ? `${residualSites} ${shortEnzyme}` : 'Ready'}
        </div>
        <div className="mt-0.5 truncate text-[10px] text-slate-400">
          {statusHint || (residualSites === 0 ? 'No residual sites' : residualSites !== null ? 'Sites in product' : 'Awaiting run')}
        </div>
      </div>
    </div>
  );
}

function GoldenGatePrimerCards({
  primers,
  algorithmLabel,
}: {
  primers: Primer[];
  algorithmLabel: string;
}) {
  const [copiedId, setCopiedId] = useState<string | null>(null);
  if (!primers.length) return null;

  const warningCount = primers.reduce((sum, p) => sum + p.qc.warnings.length + p.tm.warnings.length, 0);

  return (
    <section
      aria-label="Generated amplification primers"
      data-gg-primer-cards="true"
      className={ggCard}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-300">
            Generated Amplification Primers ({primers.length})
          </h4>
          <p className="text-[11px] text-slate-400">{algorithmLabel} · Tm on annealing footprint, QC on full oligo</p>
        </div>
        <span
          className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${
            warningCount === 0
              ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
              : 'border-amber-400/50 bg-amber-500/15 text-amber-200'
          }`}
        >
          {warningCount === 0 ? 'All Primer QC Clean' : `${warningCount} QC warning${warningCount === 1 ? '' : 's'}`}
        </span>
      </div>

      <div className="space-y-2">
        {primers.map(p => {
          const hairpinOk = p.qc.max_hairpin_stem === null || p.qc.max_hairpin_stem <= 4;
          const selfOk = p.qc.max_self_complement === null || p.qc.max_self_complement < 6;
          const threePrimeOk = p.qc.three_prime_self_complement === null || p.qc.three_prime_self_complement < 4;
          const combined = `${p.clamp}${p.recognition_site}${p.spacer}${p.fusion}${p.annealing_sequence}`;
          const matchesStructured = combined.toUpperCase() === p.full_sequence.toUpperCase();
          const allWarnings = [...p.tm.warnings, ...p.qc.warnings];

          return (
            <div
              key={p.id}
              data-gg-primer-card={p.id}
              className="space-y-1.5 rounded-lg border border-slate-700/80 bg-slate-950/85 px-3 py-2.5"
            >
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="font-semibold text-slate-100">{p.id}</span>
                  <span className="font-mono text-[11px] text-slate-400">({p.full_sequence.length} nt)</span>
                  <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-300">
                    {p.direction}
                  </span>
                </div>
                <div className="flex flex-wrap items-center gap-2 text-[11px] text-slate-400">
                  <span>
                    Tm_NN{' '}
                    <strong className="font-mono text-cyan-200">
                      {p.tm.tm !== null ? `${p.tm.tm.toFixed(1)}°C` : 'n/a'}
                    </strong>
                  </span>
                  <span>·</span>
                  <span>
                    Hairpin{' '}
                    <strong className={`font-mono ${hairpinOk ? 'text-emerald-300' : 'text-amber-300'}`}>
                      {p.qc.max_hairpin_stem !== null ? `${p.qc.max_hairpin_stem} bp` : 'n/a'}
                    </strong>
                  </span>
                  <span>·</span>
                  <span>
                    Self{' '}
                    <strong className={`font-mono ${selfOk ? 'text-emerald-300' : 'text-amber-300'}`}>
                      {p.qc.max_self_complement !== null ? `${p.qc.max_self_complement} bp` : 'n/a'}
                    </strong>
                  </span>
                  <span>·</span>
                  <span>
                    3′{' '}
                    <strong className={`font-mono ${threePrimeOk ? 'text-emerald-300' : 'text-amber-300'}`}>
                      {p.qc.three_prime_self_complement !== null ? `${p.qc.three_prime_self_complement} bp` : 'n/a'}
                    </strong>
                  </span>
                  <button
                    type="button"
                    className={ggBtnSm}
                    onClick={() => {
                      copyText(p.full_sequence);
                      setCopiedId(p.id);
                      window.setTimeout(() => setCopiedId(cur => (cur === p.id ? null : cur)), 1500);
                    }}
                  >
                    {copiedId === p.id ? 'Copied' : 'Copy'}
                  </button>
                </div>
              </div>

              <div
                className="break-all rounded bg-slate-900/75 px-2.5 py-1.5 font-mono text-xs leading-relaxed tracking-wide"
                title={p.full_sequence}
              >
                {matchesStructured ? (
                  <>
                    {p.clamp && <span className="text-slate-400">{p.clamp}</span>}
                    {p.recognition_site && (
                      <span
                        data-primer-segment="recognition"
                        title="Type IIS recognition motif"
                        className="font-bold text-amber-300"
                      >
                        {p.recognition_site}
                      </span>
                    )}
                    {p.spacer && <span className="text-slate-400">{p.spacer}</span>}
                    {p.fusion && (
                      <span
                        data-primer-segment="overhang"
                        title="Overhang / fusion junction"
                        className="mx-0.5 rounded bg-cyan-500/20 px-1 py-0.5 font-bold text-cyan-300"
                      >
                        {p.fusion}
                      </span>
                    )}
                    {p.annealing_sequence && (
                      <span
                        data-primer-segment="anneal"
                        title="Template annealing sequence"
                        className="text-slate-100"
                      >
                        {p.annealing_sequence}
                      </span>
                    )}
                  </>
                ) : (
                  <span className="text-slate-100">{p.full_sequence}</span>
                )}
              </div>

              {allWarnings.length > 0 && (
                <div className="flex flex-wrap gap-1.5 pt-0.5">
                  {allWarnings.map((w, idx) => (
                    <span
                      key={idx}
                      className="rounded border border-amber-500/40 bg-amber-500/10 px-2 py-0.5 text-[10px] text-amber-200"
                    >
                      {w}
                    </span>
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>

      <div className="flex flex-wrap items-center gap-3 border-t border-slate-800/80 pt-2 text-[11px] text-slate-400">
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block h-2 w-2 rounded-sm bg-amber-300" />
          Type IIS motif
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block h-2 w-2 rounded-sm bg-cyan-300" />
          Overhang junction
        </span>
        <span className="inline-flex items-center gap-1.5">
          <span className="inline-block h-2 w-2 rounded-sm bg-slate-100" />
          Annealing sequence
        </span>
      </div>
    </section>
  );
}

export interface GoldenGateDesignResultsProps {
  result: GoldenGateDesignResult;
  selectedSolutionId: string | null;
  onSelect: (id: string) => void;
  onLoadProduct?: (product: Solution) => void;
  /** Bind the existing shared sequence view at its lazy render boundary. */
  renderSequence?: (product: Solution) => ReactNode;
  fidelity?: FidelityResult | null;
}

export function GoldenGateDesignResults({
  result: r,
  selectedSolutionId,
  onSelect,
  onLoadProduct,
  renderSequence,
  fidelity,
}: GoldenGateDesignResultsProps) {
  const selected = r.solutions.find(s => s.id === selectedSolutionId);

  const primerTms = r.primers.map(p => p.tm.tm).filter((v): v is number => v !== null && Number.isFinite(v));
  const primerHint = primerTms.length
    ? `Tm ${Math.min(...primerTms).toFixed(1)}–${Math.max(...primerTms).toFixed(1)}°C`
    : r.primers.length === 0
      ? 'Donor / synthesis'
      : `${r.primers.length} amplification oligos`;

  const cdsFeatures = selected?.features.filter(f => f.type.toUpperCase() === 'CDS') ?? [];
  const brokenCdsCount = cdsFeatures.filter(f => f.frame_preserved === false).length;
  const intactCdsCount = cdsFeatures.filter(f => f.frame_preserved === true).length;
  const statusHint = selected
    ? brokenCdsCount > 0
      ? `${brokenCdsCount} CDS frame disrupted`
      : intactCdsCount > 0
        ? `CDS frame preserved (${intactCdsCount})`
        : selected.occurrences.length === 0
          ? 'No residual sites'
          : 'Product sites present'
    : 'No candidate selected';

  const fSet = fidelity?.status === 'available' ? fidelity.f_set : null;

  return (
    <section aria-label="Golden Gate design results" className="space-y-4 text-xs text-slate-200">
      <GoldenGateKpiStrip
        productBp={selected ? selected.sequence.length : null}
        productTopology={selected ? `${selected.topology} · origin ${selected.display_origin}` : null}
        primerCount={r.primers.length}
        primerHint={primerHint}
        fSet={fSet}
        fSetHint={fidelity?.dataset_id ?? 'Unscored'}
        residualSites={selected ? selected.occurrences.length : null}
        enzymeName={r.enzyme.enzyme_id}
        statusHint={statusHint}
      />

      <GoldenGateFidelityResults result={fidelity ?? null} />

      <GoldenGatePrimerCards
        primers={r.primers}
        algorithmLabel={r.primers[0]?.tm.algorithm_label || r.primer_settings.algorithm}
      />

      <div className={ggCard}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div>
            <h3 className="text-xs font-semibold uppercase tracking-wider text-slate-300">Raw design results</h3>
            <p className="mt-0.5 text-[11px] text-slate-400">
              Scope: {r.search_scope}. Physical preparation/digest/ligation, not kinetics or exhaustive competing-product enumeration.
            </p>
          </div>
          <label className="inline-flex flex-wrap items-center gap-2 text-xs font-medium text-slate-300">
            <span>Selected candidate</span>
            <select
              aria-label="Selected candidate"
              className={`${ggSelect} min-w-[170px]`}
              value={selectedSolutionId ?? ''}
              onChange={e => onSelect(e.target.value)}
            >
              <option value="">Select candidate</option>
              {r.solutions.map(s => (
                <option key={s.id} value={s.id}>
                  {s.id}: {s.sequence.length} bp, {s.topology}
                </option>
              ))}
            </select>
          </label>
        </div>

        <p className="font-mono text-[11px] text-slate-400">
          Derived geometry: {r.geometry.site}; top/bottom offsets {r.geometry.top_offset}/{r.geometry.bottom_offset}; spacer {r.geometry.spacer_length} bp; {r.geometry.overhang_length}-base {r.geometry.polarity} ends.
        </p>
        <Messages values={[...r.diagnostics, ...r.limitations]} />

        {!r.solutions.length && (
          <p className="rounded-lg border border-slate-700/80 bg-slate-950/60 px-3 py-2 text-xs text-slate-400">
            No intended product returned. Digest outcomes and diagnostics remain available.
          </p>
        )}

        {selected && (
          <section className="space-y-3 border-t border-slate-800 pt-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h4 className="text-sm font-semibold text-slate-100">{selected.id}</h4>
                <p className="text-[11px] text-slate-400">
                  {selected.sequence.length.toLocaleString()} bp · {selected.topology} · display origin {selected.display_origin}. Exact target:{' '}
                  {selected.exact_target_match === null ? 'not requested' : String(selected.exact_target_match)}.
                </p>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                {onLoadProduct && (
                  <button
                    type="button"
                    className={ggBtnPrimary}
                    onClick={() => onLoadProduct(structuredClone(selected))}
                  >
                    Load selected product with annotations
                  </button>
                )}
              </div>
            </div>

            <Messages values={selected.warnings} />

            <textarea
              aria-label="Selected product DNA"
              readOnly
              value={selected.sequence}
              rows={4}
              className="w-full rounded-lg border border-slate-700 bg-slate-950/90 p-2.5 font-mono text-[11px] text-slate-200 focus:outline-none"
            />

            {renderSequence && <Reveal label="sequence view">{() => renderSequence(selected)}</Reveal>}

            {selected.junctions.length > 0 && (
              <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-2">
                <table className={ggTable}>
                  <caption className="pb-1.5 text-left text-[11px] font-semibold text-slate-300">
                    Physical junctions
                  </caption>
                  <thead>
                    <tr>
                      <th className={ggTh}>Join</th>
                      <th className={ggTh}>End types</th>
                      <th className={ggTh}>Overhang</th>
                      <th className={ggTh}>Junction DNA</th>
                      <th className={ggTh}>Validation</th>
                    </tr>
                  </thead>
                  <tbody>
                    {selected.junctions.map((j, i) => (
                      <tr key={i} className="hover:bg-slate-800/35">
                        <td className={`${ggTd} font-medium text-slate-100`}>
                          {j.left_fragment_id} → {j.right_fragment_id}
                        </td>
                        <td className={ggTd}>
                          {j.left_end_type} / {j.right_end_type}
                        </td>
                        <td className={ggTd}>
                          <span className="rounded border border-cyan-500/40 bg-cyan-500/15 px-1.5 py-0.5 font-mono font-bold text-cyan-200">
                            {j.overhang_sequence ?? '—'}
                          </span>
                        </td>
                        <td className={`${ggTd} font-mono text-[11px] text-slate-300`}>{j.junction_sequence}</td>
                        <td className={ggTd}>
                          <span className="font-medium text-emerald-300">{j.validation}</span>
                          <Messages values={j.notes} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}

            <div className="rounded-lg border border-slate-800 bg-slate-950/60 p-2.5 space-y-1">
              <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                Residual / recreated recognition sites
              </h4>
              <p className={`text-xs ${selected.occurrences.length ? 'text-amber-200' : 'text-emerald-300'}`}>
                {selected.occurrences.length
                  ? 'Product sites are present; ligatable does not mean stable or resistant to recutting.'
                  : 'No sites reported by the native scan; activity and yield remain unmodeled.'}
              </p>
              {selected.occurrences.map(o => (
                <p key={o.occurrence_id} className="font-mono text-[11px] text-amber-200">
                  {o.canonical_name}: {o.site_start}–{o.site_end_unwrapped}, {o.orientation}, {o.certainty}
                  {o.wraps_origin ? ', wraps origin' : ''}
                </p>
              ))}
            </div>

            <Features features={selected.features} />

            <Reveal label="product lineage">
              {() => (
                <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-2">
                  <table className={ggTable}>
                    <caption className="pb-1.5 text-left text-[11px] text-slate-400">
                      Actual parent mappings, not fabricated original-source slices
                    </caption>
                    <tbody>
                      {selected.mappings.map((m, i) => (
                        <tr key={i}>
                          <td className={`${ggTd} font-mono`}>
                            {m.output_start}–{m.output_end}
                          </td>
                          <td className={`${ggTd} font-mono`}>
                            {m.parent_id}: {m.parent_start}–{m.parent_end}
                          </td>
                          <td className={ggTd}>strand {m.strand}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              )}
            </Reveal>
          </section>
        )}

        <div className="flex flex-wrap gap-2 border-t border-slate-800 pt-3">
          <Reveal label="effective primer chemistry">
            {() => (
              <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-2">
                <table className={ggTable}>
                  <caption className="pb-1.5 text-left text-[11px] text-slate-400">
                    Native effective Tm settings (units in parameter names)
                  </caption>
                  <tbody>
                    {Object.entries(r.primer_settings).map(([key, value]) => (
                      <tr key={key}>
                        <th className={`${ggTd} font-mono text-slate-400`}>{key}</th>
                        <td className={`${ggTd} font-mono`}>{String(value)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </Reveal>

          <Reveal label="primers and PCR verification">
            {() => (
              <div className="space-y-3">
                <p className="text-[11px] text-slate-400">
                  Tm is on the annealing footprint; QC is on the complete oligo. Saved chemistry: {r.primer_settings.algorithm},{' '}
                  {r.primer_settings.salt_correction}.
                </p>
                {r.preparations.map(p => (
                  <section key={p.part_id} className={ggFieldset}>
                    <h4 className="font-semibold text-slate-100">
                      {p.part_id}: PCR {p.pcr_verification}
                    </h4>
                    <p className="font-mono text-[11px] text-slate-400">
                      {p.source_material_id} → {p.prepared_material_id} → {p.retained_material_id ?? 'no retained fragment'}
                    </p>
                    <Messages values={p.pcr_diagnostics} />
                    {p.pair_qc && (
                      <div className="text-xs text-slate-300">
                        Pair heterodimer / 3′ complement: {p.pair_qc.heterodimer_complement ?? 'unavailable'} /{' '}
                        {p.pair_qc.three_prime_heterodimer ?? 'unavailable'}
                        <Messages values={p.pair_qc.warnings} />
                      </div>
                    )}
                  </section>
                ))}
                {r.primers.map(p => (
                  <fieldset key={p.id} className={ggFieldset}>
                    <legend className={ggLegend}>
                      {p.id}: {p.part_id} {p.direction}
                    </legend>
                    <label className="block text-xs text-slate-300">
                      Full orderable 5′→3′
                      <textarea
                        readOnly
                        aria-label={`${p.id} full primer`}
                        value={p.full_sequence}
                        className="mt-1 w-full rounded border border-slate-700 bg-slate-950 p-2 font-mono text-[11px] text-slate-100"
                      />
                    </label>
                    <dl className="grid grid-cols-1 gap-x-4 gap-y-1 text-[11px] sm:grid-cols-2">
                      <div>
                        <dt className="text-slate-400">Clamp</dt>
                        <dd className="font-mono text-slate-200">{p.clamp || '(empty)'}</dd>
                      </div>
                      <div>
                        <dt className="text-slate-400">Recognition site / orientation</dt>
                        <dd className="font-mono text-amber-300">
                          {p.recognition_site} / {p.recognition_orientation}
                        </dd>
                      </div>
                      <div>
                        <dt className="text-slate-400">Spacer</dt>
                        <dd className="font-mono text-slate-200">{p.spacer}</dd>
                      </div>
                      <div>
                        <dt className="text-slate-400">Fusion</dt>
                        <dd className="font-mono text-cyan-300">{p.fusion}</dd>
                      </div>
                      <div className="sm:col-span-2">
                        <dt className="text-slate-400">Annealing footprint</dt>
                        <dd className="break-all font-mono text-slate-100">{p.annealing_sequence}</dd>
                      </div>
                      <div className="sm:col-span-2">
                        <dt className="text-slate-400">Annealing Tm (°C)</dt>
                        <dd className="text-slate-200">
                          {p.tm.tm ?? 'unavailable'} · {p.tm.algorithm_label} · {p.tm.salt_correction_label}
                        </dd>
                      </div>
                      <div className="sm:col-span-2">
                        <dt className="text-slate-400">Full-primer QC</dt>
                        <dd className="text-slate-300">
                          Self / 3′ / hairpin: {p.qc.max_self_complement ?? 'unavailable'} /{' '}
                          {p.qc.three_prime_self_complement ?? 'unavailable'} / {p.qc.max_hairpin_stem ?? 'unavailable'}; binding sites{' '}
                          {p.qc.binding_site_count ?? 'unknown'}; off-target sites {p.qc.off_target_site_count ?? 'unknown'}; template{' '}
                          {p.qc_template_orientation}
                        </dd>
                      </div>
                    </dl>
                    <Messages values={[...p.tm.warnings, ...p.qc.warnings]} />
                    {p.footprint_mappings.map((m, i) => (
                      <p key={i} className="font-mono text-[11px] text-slate-400">
                        Footprint {m.parent_id}: {m.parent_start}–{m.parent_end}, strand {m.strand}
                      </p>
                    ))}
                  </fieldset>
                ))}
              </div>
            )}
          </Reveal>

          <Reveal label="all digest outcomes and background">
            {() => (
              <div className="space-y-2.5">
                {r.digests.map(d => (
                  <section key={d.part_id} className={ggFieldset}>
                    <h4 className="font-semibold text-slate-100">
                      {d.part_id} from {d.input_material_id}
                    </h4>
                    <Messages values={d.warnings} />
                    {d.fragments.map((f, i) => (
                      <fieldset key={i} className={ggFieldset}>
                        <legend className={ggLegend}>
                          Fragment {f.fragment_index} · {d.fragment_material_ids[i]}
                        </legend>
                        <p className="text-xs text-slate-300">
                          {d.retained_fragment_index === i ? 'Retained in intended construct' : 'Dropout / other fragment'} ·{' '}
                          {d.removed_fragment_indices.includes(i)
                            ? 'Removed from reaction'
                            : d.background_fragment_indices.includes(i)
                              ? 'Reactive background remains'
                              : 'Not listed as background'}
                        </p>
                        <p className="font-mono text-[11px] text-slate-400">
                          {f.topology}, span {f.reference_span_bp} bp; top {f.top_start_boundary}–{f.top_end_boundary}, bottom{' '}
                          {f.bottom_start_boundary}–{f.bottom_end_boundary}
                          {f.wraps_origin ? '; wraps origin' : ''}
                        </p>
                        <p className="font-mono text-[11px] text-slate-300">
                          Left: {f.left_end.kind} {f.left_end.protruding_strand} {f.left_end.overhang_sequence_5to3}; right:{' '}
                          {f.right_end.kind} {f.right_end.protruding_strand} {f.right_end.overhang_sequence_5to3} (physical 5′→3′)
                        </p>
                        <textarea
                          aria-label={`${d.part_id} digest ${i} DNA`}
                          readOnly
                          value={f.top_strand_sequence}
                          className="w-full rounded border border-slate-700 bg-slate-950 p-2 font-mono text-[11px] text-slate-200"
                        />
                      </fieldset>
                    ))}
                  </section>
                ))}
              </div>
            )}
          </Reveal>

          <Reveal label="source screens and intermediates">
            {() => (
              <div className="space-y-2.5">
                {r.source_screens.map(s => (
                  <section key={s.source_material_id} className={ggFieldset}>
                    <h4 className="font-semibold text-slate-100">{s.source_material_id}</h4>
                    <Messages values={s.warnings} />
                    {s.occurrences.map(o => (
                      <p key={o.occurrence_id} className="font-mono text-[11px] text-amber-200">
                        {o.canonical_name} {o.site_start}–{o.site_end_unwrapped}: {o.orientation}, {o.certainty}
                        {o.wraps_origin ? ', wraps' : ''}
                      </p>
                    ))}
                  </section>
                ))}
                {r.materials.map(m => (
                  <section key={m.id} className={ggFieldset}>
                    <h4 className="font-semibold text-slate-100">
                      {m.id}: {m.stage} / {m.transformation}
                    </h4>
                    <p className="text-[11px] text-slate-400">
                      Parent {m.parent_id ?? 'source'} · {m.topology}
                    </p>
                    <textarea
                      aria-label={`${m.id} material DNA`}
                      readOnly
                      value={m.sequence}
                      className="w-full rounded border border-slate-700 bg-slate-950 p-2 font-mono text-[11px] text-slate-200"
                    />
                    <Features features={m.features} />
                  </section>
                ))}
              </div>
            )}
          </Reveal>
        </div>
      </div>
    </section>
  );
}

function fidelityProbabilityCellClass(probability: number | null): string {
  if (probability === null) return 'bg-slate-800/60 text-slate-400';
  if (probability >= 0.95) return 'bg-emerald-600/45 text-emerald-50 font-semibold';
  if (probability >= 0.85) return 'bg-emerald-500/30 text-emerald-100 font-medium';
  if (probability >= 0.65) return 'bg-amber-500/25 text-amber-100 font-medium';
  return 'bg-rose-500/35 text-rose-100 font-semibold';
}

function fidelityMatrixCellStyle(
  observations: number,
  watsonCrick: boolean,
  rowTotal: number,
): { className: string; kind: 'diagonal' | 'off-diagonal'; intensity: 'high' | 'medium' | 'low' | 'zero' } {
  const ratio = rowTotal > 0 ? observations / rowTotal : 0;
  if (watsonCrick) {
    if (observations === 0) {
      return { className: 'border-rose-500/50 bg-rose-500/35 text-rose-100 font-semibold', kind: 'diagonal', intensity: 'zero' };
    }
    if (ratio >= 0.9) {
      return { className: 'border-emerald-400/65 bg-emerald-600/45 text-emerald-50 font-semibold', kind: 'diagonal', intensity: 'high' };
    }
    if (ratio >= 0.7) {
      return { className: 'border-emerald-500/50 bg-emerald-500/35 text-emerald-100 font-medium', kind: 'diagonal', intensity: 'medium' };
    }
    return { className: 'border-emerald-500/40 bg-emerald-500/20 text-emerald-200', kind: 'diagonal', intensity: 'low' };
  }
  if (observations === 0) {
    return { className: 'border-slate-800/90 bg-slate-950/75 text-slate-500', kind: 'off-diagonal', intensity: 'zero' };
  }
  if (ratio >= 0.05 || observations >= 50) {
    return { className: 'border-rose-400/60 bg-rose-500/35 text-rose-100 font-semibold', kind: 'off-diagonal', intensity: 'high' };
  }
  return { className: 'border-dashed border-amber-400/60 bg-amber-500/20 text-amber-100 font-medium', kind: 'off-diagonal', intensity: 'medium' };
}

function PryorFidelityHeatmap({
  observations,
  datasetLabel,
  enzymeVariant,
  metricVersion,
  fSet,
}: {
  observations: NonNullable<FidelityResult['pair_observations']>;
  datasetLabel?: string | null;
  enzymeVariant?: string | null;
  metricVersion?: string | null;
  fSet?: number | null;
}) {
  const [selectedCell, setSelectedCell] = useState<{ row: string; col: string } | null>(null);
  if (!observations.length) return null;

  const rows: string[] = [];
  const rowSet = new Set<string>();
  const wcPartner = new Map<string, string>();
  const rowTotals = new Map<string, number>();
  const lookup = new Map<string, { observations: number; watson_crick: boolean }>();

  for (const item of observations) {
    if (!rowSet.has(item.a)) {
      rowSet.add(item.a);
      rows.push(item.a);
    }
    if (item.watson_crick && !wcPartner.has(item.a)) {
      wcPartner.set(item.a, item.b);
    }
    rowTotals.set(item.a, (rowTotals.get(item.a) ?? 0) + item.observations);
    lookup.set(`${item.a}\u0000${item.b}`, { observations: item.observations, watson_crick: item.watson_crick });
  }

  // Order columns so cognate Watson-Crick pairs lie along the main diagonal.
  const cols: string[] = [];
  const colSet = new Set<string>();
  for (const row of rows) {
    const partner = wcPartner.get(row);
    if (partner && !colSet.has(partner)) {
      colSet.add(partner);
      cols.push(partner);
    }
  }
  for (const item of observations) {
    if (!colSet.has(item.b)) {
      colSet.add(item.b);
      cols.push(item.b);
    }
  }

  const inspected = selectedCell ?? (rows[0] && cols[0] ? { row: rows[0], col: cols[0] } : null);
  const inspectedEntry = inspected ? lookup.get(`${inspected.row}\u0000${inspected.col}`) : null;
  const inspectedTotal = inspected ? rowTotals.get(inspected.row) ?? 0 : 0;
  const inspectedCount = inspectedEntry?.observations ?? 0;
  const inspectedWc = inspectedEntry?.watson_crick ?? false;
  const inspectedPct = inspectedTotal > 0 ? `${((inspectedCount / inspectedTotal) * 100).toFixed(1)}%` : 'n/a';

  return (
    <div
      data-gg-fidelity-matrix="true"
      className="space-y-2.5 rounded-xl border border-slate-700/85 bg-slate-950/75 p-3"
    >
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <div className="text-[11px] font-semibold uppercase tracking-wider text-slate-200">
            Pryor 2020 Empirical Ligation Matrix{enzymeVariant ? ` (${enzymeVariant})` : ''}
          </div>
          <div className="mt-0.5 text-[11px] text-slate-400">
            Pooled empirical counts{metricVersion ? ` (${metricVersion})` : ''} · idealized junction correctness, not yield
          </div>
        </div>
        {fSet !== undefined && (
          <div className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-2.5 py-1 text-right">
            <div className="text-[9px] font-semibold uppercase tracking-wider text-slate-400">Empirical f_set</div>
            <div
              className={`font-mono text-base font-bold tabular-nums ${
                fSet === null
                  ? 'text-slate-300'
                  : fSet >= 0.95
                    ? 'text-emerald-300'
                    : fSet >= 0.7
                      ? 'text-amber-300'
                      : 'text-rose-300'
              }`}
            >
              {fSet !== null ? `${(fSet * 100).toFixed(1)}%` : 'Unscored'}
            </div>
          </div>
        )}
      </div>

      <div className="overflow-x-auto">
        <table className="w-full border-separate border-spacing-1.5 text-[11px]">
          <caption className="sr-only">Pryor 2020 empirical ligation observation matrix</caption>
          <thead>
            <tr>
              <th className="px-1.5 py-1 text-left font-mono text-slate-400">5′ \ 3′</th>
              {cols.map(col => (
                <th key={col} className="px-1.5 py-1 text-center font-mono font-semibold text-slate-200">
                  {col}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map(row => {
              const total = rowTotals.get(row) ?? 0;
              return (
                <tr key={row}>
                  <th className="px-1.5 py-1 text-left font-mono font-semibold text-slate-200">{row}</th>
                  {cols.map(col => {
                    const entry = lookup.get(`${row}\u0000${col}`);
                    const count = entry?.observations ?? 0;
                    const isWc = entry?.watson_crick ?? false;
                    const styled = fidelityMatrixCellStyle(count, isWc, total);
                    const pct = total > 0 ? `${((count / total) * 100).toFixed(1)}%` : 'n/a';
                    const isSelected = inspected?.row === row && inspected?.col === col;
                    return (
                      <td
                        key={col}
                        data-fidelity-cell={styled.kind}
                        data-fidelity-intensity={styled.intensity}
                        onClick={() => setSelectedCell({ row, col })}
                        title={`${row} × ${col}: ${count} observations (${pct}; ${isWc ? 'Watson–Crick cognate' : 'off-diagonal cross-talk'})`}
                        className={`cursor-pointer rounded-md border px-2 py-2 text-center font-mono tabular-nums transition-shadow hover:ring-1 hover:ring-slate-200/70 ${styled.className} ${
                          isSelected ? 'ring-2 ring-white/80' : ''
                        }`}
                      >
                        {isWc && count > 0 ? `✓ ${count}` : count}
                      </td>
                    );
                  })}
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      {inspected && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-900/75 px-2.5 py-1.5 text-[11px]">
          <span className="text-slate-300">
            Cell <strong className="font-mono text-slate-100">{inspected.row} × {inspected.col}</strong>:{' '}
            <strong className="font-mono text-slate-100">{inspectedCount}</strong> pooled observations ({inspectedPct})
          </span>
          <span
            className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${
              inspectedWc
                ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                : inspectedCount === 0
                  ? 'border-slate-700 bg-slate-800 text-slate-300'
                  : 'border-amber-400/55 bg-amber-500/15 text-amber-200'
            }`}
          >
            {inspectedWc ? 'Cognate W-C' : inspectedCount === 0 ? 'Zero cross-talk' : 'Cross-talk'}
          </span>
        </div>
      )}

      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-400">
        <div className="flex flex-wrap items-center gap-3">
          <span className="inline-flex items-center gap-1">
            <span className="inline-block h-2 w-2 rounded-sm bg-emerald-500/80" />
            Cognate W-C
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="inline-block h-2 w-2 rounded-sm bg-amber-500/80" />
            Low cross-talk
          </span>
          <span className="inline-flex items-center gap-1">
            <span className="inline-block h-2 w-2 rounded-sm bg-rose-500/80" />
            High risk
          </span>
        </div>
        {datasetLabel && (
          <span className="font-mono text-[10px] text-cyan-300/90">Dataset: {datasetLabel}</span>
        )}
      </div>
    </div>
  );
}

export function GoldenGateFidelityResults({ result: r }: { result: FidelityResult | null }) {
  const rowTotals = new Map<string, number>();
  for (const obs of r?.pair_observations ?? []) {
    rowTotals.set(obs.a, (rowTotals.get(obs.a) ?? 0) + obs.observations);
  }
  const fSet = r?.status === 'available' ? r.f_set : null;

  return (
    <section aria-label="Empirical fidelity" className={`${ggCard} text-xs text-slate-200`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div>
          <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-300">
            Estimated junction-set correctness (empirical ligation model)
          </h4>
          <p className="mt-0.5 text-xs text-slate-300">
            <strong className="font-mono text-slate-100">
              {fSet !== null ? `${(fSet * 100).toFixed(1)}% (${String(fSet)})` : 'Unavailable / unscored'}
            </strong>{' '}
            · not yield or colony success; does not restrict Save.
          </p>
        </div>
      </div>

      {r && (
        <div className="space-y-2.5">
          {Boolean(r.pair_observations?.length) && (
            <PryorFidelityHeatmap
              observations={r.pair_observations!}
              datasetLabel={r.dataset_id}
              enzymeVariant={r.dataset?.restriction_enzyme_variant}
              metricVersion={r.metric_version}
              fSet={fSet}
            />
          )}

          <p className="font-mono text-[11px] text-slate-400">
            {r.metric_version} · {r.dataset_id ?? 'no dataset'} · {r.condition_use} · {r.scope}
          </p>
          {r.dataset && (
            <p className="rounded-md border border-slate-800 bg-slate-950/60 px-2.5 py-1.5 text-[11px] text-slate-300">
              Reference assay: {r.dataset.restriction_enzyme_variant} / {r.dataset.ligation_enzyme},{' '}
              {r.dataset.end_length}-base ends, {r.dataset.thermal_profile}, {r.dataset.buffer}. DOI {r.dataset.doi} ·{' '}
              <span className="font-mono text-slate-400">{r.dataset.sha256}</span>
            </p>
          )}
          <Messages values={[...r.reasons, ...r.caveats]} />
          <p className="text-[11px] text-slate-400">
            Log set score: {r.log_f_set ?? 'unavailable'}; exact-zero observed correct event:{' '}
            {String(r.exact_zero_observed_correct ?? 'not reported')}.
          </p>

          {Boolean(r.pair_observations?.length) && (
            <Reveal label="pair observations">
              {() => (
                <table className="border-separate border-spacing-y-0.5 text-xs">
                  <caption className="pb-1 text-left text-[11px] text-slate-400">
                    Reported observation counts, not kinetic constants
                  </caption>
                  <tbody>
                    {r.pair_observations?.map((p, i) => {
                      const cell = fidelityMatrixCellStyle(p.observations, p.watson_crick, rowTotals.get(p.a) ?? 0);
                      return (
                        <tr key={i}>
                          <td className="px-2 py-1 font-mono">
                            {p.a} / {p.b}
                          </td>
                          <td className={`rounded border px-2 py-1 font-mono tabular-nums ${cell.className}`}>
                            {p.observations}
                          </td>
                          <td className="px-2 py-1 text-slate-300">{p.watson_crick ? 'Watson–Crick' : 'mispair'}</td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
            </Reveal>
          )}

          <p className="text-[11px] text-slate-400">
            Inventory {r.inventory_complete ? 'declared complete' : 'incomplete'}; unmodeled instances:{' '}
            {r.unmodeled_inventory_instance_ids.join(', ') || 'none listed'}.
          </p>
          <p className="text-[11px] text-slate-400">
            Repeated classes: {r.repeated_classes?.join(', ') || 'none reported'}; palindromes:{' '}
            {r.palindromes?.join(', ') || 'none reported'}
          </p>

          {Boolean(r.per_junction?.length) && (
            <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-2">
              <table className="w-full border-separate border-spacing-1 text-xs">
                <caption className="pb-1 text-left text-[11px] text-slate-400">
                  Per-junction estimates and joining bias (separate diagnostics)
                </caption>
                <tbody>
                  {r.per_junction?.map(j => (
                    <tr key={j.representative}>
                      <td className="px-2 py-1 font-mono text-slate-100">
                        {j.representative} / {j.complement}
                      </td>
                      <td className={`rounded px-2 py-1 font-mono tabular-nums ${fidelityProbabilityCellClass(j.probability)}`}>
                        {j.probability !== null ? `${(j.probability * 100).toFixed(1)}% (${j.probability})` : 'unavailable'}
                      </td>
                      <td className="px-2 py-1 text-slate-300">
                        {j.correct_observations}/{j.total_observations} observations
                      </td>
                      <td className="px-2 py-1 text-slate-400">
                        Relative joining bias:{' '}
                        {r.joining_bias?.find(b => b.representative === j.representative)?.relative_to_dataset_max_pooled_wc ??
                          'unknown'}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}

          {r.inventory.map(end => (
            <p key={end.instance_id} className="font-mono text-[11px] text-slate-400">
              {end.instance_id}: {end.sequence ?? 'unknown'} · {end.role} · {end.removed ? 'removed' : 'present'} ·{' '}
              {end.phosphorylation ?? 'unknown chemistry'}
            </p>
          ))}
        </div>
      )}
    </section>
  );
}

export function GoldenGateDomesticationResults({
  result,
  onAccept,
}: {
  result: DomesticationResult;
  onAccept?: (proposal: DomesticationResult) => void;
}) {
  return (
    <section aria-label="Domestication proposal" className={`${ggCard} text-xs text-slate-200`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="font-semibold text-slate-100">Domestication · {result.status}</h4>
        <span className="rounded-full border border-slate-700 bg-slate-950 px-2 py-0.5 font-mono text-[10px] text-slate-300">
          {result.edits.length} edit{result.edits.length === 1 ? '' : 's'}
        </span>
      </div>
      <p className="text-[11px] text-slate-400">
        {result.engine}; evaluated {result.candidates_evaluated}; search complete {String(result.search_complete)}; minimal edits proven{' '}
        {String(result.minimal_edits_proven)}.
      </p>
      <Messages values={result.diagnostics} />
      {result.edits.length > 0 && (
        <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-2">
          <table className={ggTable}>
            <caption className="pb-1 text-left text-[11px] text-slate-400">
              Proposed substitutions (source unchanged)
            </caption>
            <tbody>
              {result.edits.map(e => (
                <tr key={e.position}>
                  <td className={`${ggTd} font-mono`}>{e.position}</td>
                  <td className={`${ggTd} font-mono text-amber-200`}>
                    {e.original} → {e.proposed}
                  </td>
                  <td className={ggTd}>{e.affected_feature_ids.join(', ')}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {result.translations.map(t => (
        <p key={t.feature_id} className="font-mono text-[11px] text-slate-300">
          {t.feature_id}: {t.original} → {t.proposed ?? 'no proposal'}; start {t.original_start_codon ?? 'ordinary'} →{' '}
          {t.proposed_start_codon ?? 'unknown'}
        </p>
      ))}
      {result.proposed_sequence && (
        <textarea
          aria-label="Proposed DNA"
          readOnly
          value={result.proposed_sequence}
          rows={3}
          className="w-full rounded-lg border border-slate-700 bg-slate-950 p-2 font-mono text-[11px] text-slate-200"
        />
      )}
      {onAccept && result.status === 'proposal' && (
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            className={ggBtnPrimary}
            onClick={() => onAccept(structuredClone(result))}
          >
            Accept this proposal as derived material
          </button>
        </div>
      )}
      <p className="text-[11px] text-slate-400">
        Acceptance must create derived lineage and recalculate primers/digest/scores. It must not relabel an edited sequence as the original immutable revision.
      </p>
    </section>
  );
}

const rowColumns: [keyof ReactionRow, string][] = [
  ['requested_mass_ng', 'Requested ng'],
  ['requested_pmol', 'Requested pmol'],
  ['stock_ng_per_uL', 'Stock ng/uL'],
  ['stock_pmol_per_uL', 'Stock pmol/uL'],
  ['diluted_stock_ng_per_uL', 'Diluted ng/uL'],
  ['diluted_stock_pmol_per_uL', 'Diluted pmol/uL'],
  ['exact_volume_uL', 'Exact uL'],
  ['transfer_volume_uL', 'Transfer uL'],
  ['delivered_mass_ng', 'Delivered ng'],
  ['delivered_pmol', 'Delivered pmol'],
  ['delivered_ratio_to_reference', 'Delivered ratio'],
  ['dilution_stock_uL', 'Dilution stock uL'],
  ['dilution_diluent_uL', 'Dilution diluent uL'],
  ['batch_volume_uL', 'Batch uL'],
  ['mastermix_volume_uL', 'Mastermix uL'],
];

export function GoldenGateReactionResults({ result: r }: { result: ReactionResult }) {
  return (
    <section aria-label="Reaction worksheet" className="space-y-2.5 text-xs text-slate-200">
      <h4 className="font-semibold text-slate-100">Reaction worksheet</h4>
      <p className="text-[11px] text-slate-400">
        {r.mass_basis_description} Basis {r.request.settings.mass_basis_g_per_mol_bp} g/mol/bp.
      </p>
      <p className="font-mono text-[11px] text-slate-300">
        Known subtotal: {r.known_transfer_subtotal_uL} uL; full total: {r.total_transfer_uL ?? 'unknown'} uL; exact water:{' '}
        {r.water_exact_uL ?? 'unknown'} uL; mastermix total: {r.mastermix_total_uL ?? 'unknown'} uL.
      </p>
      <Messages values={r.diagnostics.map(d => `${d.component_id ?? 'reaction'}: ${d.code} — ${d.message}`)} />
      <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-950/60 p-2">
        <table className={ggTable}>
          <thead>
            <tr>
              <th className={ggTh}>Component</th>
              {rowColumns.map(([key, label]) => (
                <th key={key} className={ggTh}>
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {r.rows.map(row => (
              <tr key={row.component_id} className="hover:bg-slate-800/35">
                <th className={`${ggTd} font-medium text-slate-100`}>{row.component_id}</th>
                {rowColumns.map(([key]) => (
                  <td key={key} className={`${ggTd} font-mono tabular-nums`}>
                    {row[key] ?? 'unknown'}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}
