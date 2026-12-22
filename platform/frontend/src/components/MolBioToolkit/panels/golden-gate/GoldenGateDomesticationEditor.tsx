import type { DomesticationSettings, CDSConstraint, UnwantedSite } from '../../../../lib/goldenGateDesign';
import {
  Check,
  Choice,
  Indices,
  Num,
  RegionFields,
  RegionList,
  Text,
  Words,
  ggBtn,
  ggBtnDanger,
  ggFieldset,
  ggLegend,
  ggSelect,
} from './Fields';

export function GoldenGateDomesticationEditor({
  value,
  onChange,
  featureIds,
  siteChoices,
  cdsTemplate,
}: {
  value: DomesticationSettings;
  onChange: (v: DomesticationSettings) => void;
  featureIds: string[];
  siteChoices: UnwantedSite[];
  cdsTemplate: CDSConstraint;
}) {
  const set = (patch: Partial<DomesticationSettings>) => onChange({ ...value, ...patch });
  return (
    <section aria-label="Domestication settings" className="space-y-3 text-xs text-slate-200">
      <p className="text-[11px] leading-relaxed text-slate-400">
        {value.schema_version}. Proposals only: original sources never change. Applying a proposal is a separate explicit action. Partial boundary codons are preserved; compound/spliced CDS are not supported by this leaf.
      </p>
      <Check label="Request domestication proposals" value={value.enabled} onChange={enabled => set({ enabled })} />
      <p className="text-[11px] text-slate-400">
        Algorithm: <span className="font-mono text-slate-300">{value.algorithm}</span> (deterministic minimal substitutions; no random seed).
      </p>
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Num
          label="Domestication candidate budget"
          integer
          min={1}
          value={value.candidate_budget}
          onChange={v => set({ candidate_budget: v ?? NaN })}
        />
        <Num
          label="Maximum substitutions (optional)"
          integer
          min={0}
          value={value.max_edits}
          onChange={max_edits => set({ max_edits })}
        />
      </div>
      <RegionList label="Editable regions" value={value.editable_regions} onChange={editable_regions => set({ editable_regions })} />
      <RegionList label="Protected regions" value={value.protected_regions} onChange={protected_regions => set({ protected_regions })} />

      <div className="space-y-2">
        <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">Requested unwanted sites</h4>
        {value.unwanted_sites.map((site, i) => (
          <fieldset key={i} className={ggFieldset}>
            <legend className={ggLegend}>{site.enzyme_id || `Unwanted site ${i + 1}`}</legend>
            <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
              <Text
                label={`Unwanted enzyme ${i + 1} identity`}
                value={site.enzyme_id}
                onChange={enzyme_id =>
                  set({ unwanted_sites: value.unwanted_sites.map((x, j) => (i === j ? { ...site, enzyme_id } : x)) })
                }
              />
              <Text
                label={`Unwanted enzyme ${i + 1} recognition sequence`}
                value={site.recognition_sequence}
                onChange={recognition_sequence =>
                  set({ unwanted_sites: value.unwanted_sites.map((x, j) => (i === j ? { ...site, recognition_sequence } : x)) })
                }
              />
            </div>
            <Check
              label={`${site.enzyme_id} remove all occurrences`}
              value={site.starts === null}
              onChange={all =>
                set({ unwanted_sites: value.unwanted_sites.map((x, j) => (i === j ? { ...site, starts: all ? null : [] } : x)) })
              }
            />
            {site.starts !== null && (
              <Indices
                label={`${site.enzyme_id} selected site starts (0-based)`}
                value={site.starts}
                onChange={starts =>
                  set({ unwanted_sites: value.unwanted_sites.map((x, j) => (i === j ? { ...site, starts } : x)) })
                }
              />
            )}
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <button
                type="button"
                className={ggBtnDanger}
                onClick={() => set({ unwanted_sites: value.unwanted_sites.filter((_, j) => i !== j) })}
              >
                Remove unwanted enzyme {site.enzyme_id}
              </button>
            </div>
          </fieldset>
        ))}

        <div className="flex flex-wrap items-center gap-2">
          <label className="inline-flex flex-wrap items-center gap-2 text-xs font-medium text-slate-300">
            <span>Add catalog enzyme</span>
            <select
              aria-label="Add unwanted catalog enzyme"
              className={`${ggSelect} min-w-[150px]`}
              value=""
              onChange={e => {
                const site = siteChoices.find(s => s.enzyme_id === e.target.value);
                if (site) set({ unwanted_sites: [...value.unwanted_sites, structuredClone(site)] });
              }}
            >
              <option value="">Select enzyme</option>
              {siteChoices.map(s => (
                <option key={s.enzyme_id} value={s.enzyme_id}>
                  {s.enzyme_id}
                </option>
              ))}
            </select>
          </label>
          <button
            type="button"
            className={ggBtn}
            onClick={() => set({ unwanted_sites: [...value.unwanted_sites, { enzyme_id: '', recognition_sequence: '', starts: null }] })}
          >
            Add explicit unwanted motif
          </button>
        </div>
      </div>

      <div className="space-y-2">
        <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">CDS constraints</h4>
        {value.cds.map((c, i) => {
          const update = (patch: Partial<CDSConstraint>) => set({ cds: value.cds.map((x, j) => (i === j ? { ...c, ...patch } : x)) });
          const label = `CDS ${i + 1}`;
          return (
            <fieldset key={i} className={ggFieldset}>
              <legend className={ggLegend}>{label}</legend>
              <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
                <Text label={`${label} feature ID`} value={c.feature_id} onChange={feature_id => update({ feature_id })} />
                <Choice label={`${label} feature`} value={c.feature_id} values={featureIds} onChange={feature_id => update({ feature_id })} />
              </div>
              <RegionFields label={`${label} region`} value={c.region} onChange={region => update({ region })} />
              <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
                <Choice label={`${label} strand`} value={String(c.strand)} values={['1', '-1']} onChange={v => update({ strand: Number(v) as 1 | -1 })} />
                <Choice
                  label={`${label} frame (5-prime skipped bases)`}
                  value={String(c.frame)}
                  values={['0', '1', '2']}
                  onChange={v => update({ frame: Number(v) as 0 | 1 | 2 })}
                />
                <Num label={`${label} NCBI genetic code`} integer value={c.genetic_code} onChange={v => update({ genetic_code: v ?? NaN })} />
                <Choice
                  label={`${label} initiation policy`}
                  value={c.initiation}
                  values={['ordinary', 'preserve', 'allowed']}
                  onChange={initiation => update({ initiation })}
                />
                <Choice
                  label={`${label} stop policy`}
                  value={c.stop_policy}
                  values={['preserve', 'synonymous']}
                  onChange={stop_policy => update({ stop_policy })}
                />
              </div>
              <Words label={`${label} allowed start codons`} value={c.allowed_start_codons} onChange={allowed_start_codons => update({ allowed_start_codons })} />
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <button type="button" className={ggBtnDanger} onClick={() => set({ cds: value.cds.filter((_, j) => i !== j) })}>
                  Remove {label}
                </button>
              </div>
            </fieldset>
          );
        })}
        <div className="flex flex-wrap items-center gap-2">
          <button type="button" className={ggBtn} onClick={() => set({ cds: [...value.cds, structuredClone(cdsTemplate)] })}>
            Add CDS constraint
          </button>
        </div>
      </div>

      <Text label="Edit objective" value="Minimum substitutions; no codon optimization" readOnly />
    </section>
  );
}
