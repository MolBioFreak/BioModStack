import { useState } from 'react';
import type {
  DatasetChoice,
  DigestOutcome,
  Feature,
  FragmentEnd,
  GoldenGateDesignRequest,
  Part,
  PreparationChoices,
  SourceChoice,
  Tail,
} from '../../../../lib/goldenGateDesign';
import type { PrimerTmOptionsResponse } from '../../../../lib/api';
import { PrimerTmSettingsPanel } from '../../PrimerTmSettingsPanel';
import {
  Check,
  Choice,
  Indices,
  Num,
  RegionFields,
  RegionList,
  Text,
  ggBtn,
  ggBtnDanger,
  ggBtnPrimary,
  ggBtnSm,
  ggDetails,
  ggFieldset,
  ggLegend,
  ggSelect,
  ggSummary,
} from './Fields';
import { GoldenGateEnzymeCards } from './GoldenGateEnzymeCards';

function EndFields({ label, value, onChange }: { label: string; value: FragmentEnd; onChange: (v: FragmentEnd) => void }) {
  return (
    <fieldset className={ggFieldset}>
      <legend className={ggLegend}>{label}: physical protruding strand 5′→3′</legend>
      <Choice label={`${label} type`} value={value.type} values={['blunt', 'sticky_5', 'sticky_3']} onChange={type => onChange({ ...value, type })} />
      <Text label={`${label} overhang`} value={value.overhang} onChange={overhang => onChange({ ...value, overhang })} />
      <Text label={`${label} label`} value={value.label ?? ''} onChange={lbl => onChange({ ...value, label: lbl || null })} />
      <Choice label={`${label} protruding strand`} value={value.protruding_strand ?? ''} values={['', 'top', 'bottom']} onChange={v => onChange({ ...value, protruding_strand: v || null })} />
    </fieldset>
  );
}

function TailFields({ label, value, onChange }: { label: string; value: Tail; onChange: (v: Tail) => void }) {
  return (
    <fieldset className={ggFieldset}>
      <legend className={ggLegend}>{label}</legend>
      <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-3">
        {(['clamp', 'spacer', 'fusion'] as const).map(k => (
          <Text key={k} label={`${label} ${k}`} value={value[k]} onChange={v => onChange({ ...value, [k]: v })} />
        ))}
      </div>
    </fieldset>
  );
}

function FeatureFields({ value, onChange }: { value: Feature[]; onChange: (v: Feature[]) => void }) {
  return (
    <details className={ggDetails}>
      <summary className={ggSummary}>Source features ({value.length})</summary>
      <div className="mt-2 space-y-2.5">
        {value.map((f, i) => {
          const set = (v: Feature) => onChange(value.map((x, j) => (i === j ? v : x)));
          return (
            <fieldset key={i} className={ggFieldset}>
              <legend className={ggLegend}>Feature {i + 1}</legend>
              <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-3">
                <Text label={`Feature ${i + 1} ID`} value={f.id} onChange={id => set({ ...f, id })} />
                <Text label={`Feature ${i + 1} type`} value={f.type} onChange={type => set({ ...f, type })} />
                <Text label={`Feature ${i + 1} name`} value={f.name} onChange={name => set({ ...f, name })} />
              </div>
              <RegionList label={`Feature ${i + 1} segments`} value={f.segments} onChange={segments => set({ ...f, segments })} />
              <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
                <Choice label={`Feature ${i + 1} strand`} value={String(f.strand)} values={['-1', '0', '1']} onChange={v => set({ ...f, strand: Number(v) as -1 | 0 | 1 })} />
                <Choice label={`Feature ${i + 1} codon start`} value={f.codon_start === null ? '' : String(f.codon_start)} values={['', '1', '2', '3']} onChange={v => set({ ...f, codon_start: v ? (Number(v) as 1 | 2 | 3) : null })} />
              </div>
              <p className="text-[11px] text-slate-400">
                Status: {f.status}; frame preserved: {String(f.frame_preserved ?? 'unknown')}. Imported qualifiers are retained unchanged.
              </p>
              <div className="flex flex-wrap items-center gap-2 pt-1">
                <button type="button" className={ggBtnDanger} onClick={() => onChange(value.filter((_, j) => j !== i))}>
                  Remove feature {i + 1}
                </button>
              </div>
            </fieldset>
          );
        })}
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <button
            type="button"
            className={ggBtnSm}
            onClick={() =>
              onChange([
                ...value,
                { id: '', type: '', name: '', segments: [], strand: 1, qualifiers: {}, codon_start: null, status: 'intact', frame_preserved: null },
              ])
            }
          >
            Add feature
          </button>
        </div>
      </div>
    </details>
  );
}

export interface GoldenGatePartsEditorProps {
  value: GoldenGateDesignRequest;
  onChange: (value: GoldenGateDesignRequest) => void;
  sourceChoices: SourceChoice[];
  preparationChoices: PreparationChoices;
  enzymeChoices: GoldenGateDesignRequest['enzyme'][];
  datasets?: DatasetChoice[];
  tmOptions: PrimerTmOptionsResponse | null;
  /** Only current-request digests; the parent must not pass stale preview data. */
  digests?: DigestOutcome[];
  targetOnly?: boolean;
  /** Suppresses the enzyme selector block when already rendered by the parent workflow header. */
  hideEnzymeSelector?: boolean;
}

export function GoldenGatePartsEditor({
  value,
  onChange,
  sourceChoices,
  preparationChoices,
  enzymeChoices,
  datasets = [],
  tmOptions,
  digests = [],
  targetOnly = false,
  hideEnzymeSelector = false,
}: GoldenGatePartsEditorProps) {
  const [sourceChoice, setSourceChoice] = useState('');
  const [newSourceId, setNewSourceId] = useState('');
  const [partSource, setPartSource] = useState('');
  const [newPartId, setNewPartId] = useState('');
  const [newKind, setNewKind] = useState<Part['preparation']['kind']>('donor');

  const setPart = (i: number, part: Part) => onChange({ ...value, parts: value.parts.map((p, j) => (i === j ? part : p)) });
  const move = (i: number, delta: number) => {
    const parts = [...value.parts];
    const j = i + delta;
    if (j < 0 || j >= parts.length) return;
    [parts[i], parts[j]] = [parts[j], parts[i]];
    onChange({ ...value, parts });
  };

  return (
    <section aria-label="Raw parts design" className="space-y-4 text-xs text-slate-200">
      <p className="text-[11px] leading-relaxed text-slate-400">
        Explicit raw preparation · {value.schema_version}. Existing manual/prepared assembly remains a separate mode. No automatic design or source save.
      </p>

      {!hideEnzymeSelector && (
        <GoldenGateEnzymeCards
          selectedEnzyme={value.enzyme}
          enzymeChoices={enzymeChoices}
          datasets={datasets}
          onSelect={enzyme => onChange({ ...value, enzyme })}
        />
      )}

      {!targetOnly && (
        <div className={ggFieldset}>
          <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
            <Choice
              label="Product topology"
              value={value.target.topology}
              values={['linear', 'circular']}
              onChange={topology => onChange({ ...value, target: { ...value.target, topology } })}
            />
            <Num
              label="Product display origin (bp)"
              integer
              min={0}
              value={value.target.display_origin}
              onChange={v => onChange({ ...value, target: { ...value.target, display_origin: v ?? NaN } })}
            />
          </div>
          <Text
            label="Exact target DNA (optional)"
            multiline
            value={value.target.exact_sequence ?? ''}
            onChange={v => onChange({ ...value, target: { ...value.target, exact_sequence: v || null } })}
          />
        </div>
      )}

      <div className="space-y-2.5">
        <h3 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          Source material ({value.sources.length})
        </h3>
        {value.sources.map((s, i) => (
          <fieldset key={s.id} className={ggFieldset}>
            <legend className={ggLegend}>{s.id}</legend>
            {s.source.kind === 'molecular_revision' ? (
              <p className="text-xs text-slate-300">
                Immutable revision: <span className="font-mono text-cyan-300">{s.source.revision_id}</span>. Material and annotations are resolved by the native owner; not an editable sequence projection.
              </p>
            ) : (
              <>
                <Text
                  label={`${s.id} DNA`}
                  multiline
                  value={s.source.sequence}
                  onChange={sequence => {
                    if (s.source.kind === 'inline') {
                      onChange({
                        ...value,
                        sources: value.sources.map((x, j) => (i === j ? { ...s, source: { ...s.source, sequence } } : x)),
                      });
                    }
                  }}
                />
                <Choice
                  label={`${s.id} source topology`}
                  value={s.source.topology}
                  values={['linear', 'circular']}
                  onChange={topology => {
                    if (s.source.kind === 'inline') {
                      onChange({
                        ...value,
                        sources: value.sources.map((x, j) => (i === j ? { ...s, source: { ...s.source, topology } } : x)),
                      });
                    }
                  }}
                />
                <FeatureFields
                  value={s.source.features}
                  onChange={features => {
                    if (s.source.kind === 'inline') {
                      onChange({
                        ...value,
                        sources: value.sources.map((x, j) => (i === j ? { ...s, source: { ...s.source, features } } : x)),
                      });
                    }
                  }}
                />
              </>
            )}
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <button
                type="button"
                className={ggBtnDanger}
                onClick={() => onChange({ ...value, sources: value.sources.filter((_, j) => j !== i) })}
              >
                Remove source {s.id}
              </button>
            </div>
          </fieldset>
        ))}

        <fieldset className={ggFieldset}>
          <legend className={ggLegend}>Add source explicitly</legend>
          <Text label="New source ID" value={newSourceId} onChange={setNewSourceId} />
          <label className="my-1.5 flex flex-wrap items-center justify-between gap-2 text-xs font-medium text-slate-300">
            <span>Saved revision or editor snapshot</span>
            <select
              aria-label="Source choice"
              className={`${ggSelect} min-w-[180px] max-w-full flex-1`}
              value={sourceChoice}
              onChange={e => setSourceChoice(e.target.value)}
            >
              <option value="">Select source</option>
              {sourceChoices.map((c, i) => (
                <option key={i} value={String(i)}>
                  {c.label} ({c.source.source.kind})
                </option>
              ))}
            </select>
          </label>
          <div className="flex flex-wrap items-center gap-2 pt-1">
            <button
              type="button"
              className={ggBtnPrimary}
              disabled={!newSourceId || sourceChoice === ''}
              onClick={() => {
                const c = sourceChoices[Number(sourceChoice)];
                if (c) onChange({ ...value, sources: [...value.sources, { ...structuredClone(c.source), id: newSourceId }] });
              }}
            >
              Add selected source
            </button>
            <button
              type="button"
              className={ggBtn}
              disabled={!newSourceId}
              onClick={() =>
                onChange({
                  ...value,
                  sources: [...value.sources, { id: newSourceId, source: { kind: 'inline', sequence: '', topology: 'linear', features: [] } }],
                })
              }
            >
              Add inline DNA source
            </button>
          </div>
        </fieldset>
      </div>

      {!targetOnly && (
        <div className="space-y-2.5">
          <h3 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Ordered part instances ({value.parts.length})
          </h3>
          {value.parts.map((p, i) => {
            const prep = p.preparation;
            const setPrep = (preparation: Part['preparation']) => setPart(i, { ...p, preparation });
            const digest = digests.find(d => d.part_id === p.id);
            return (
              <fieldset key={p.id} className={ggFieldset}>
                <legend className={ggLegend}>
                  {i + 1}. {p.id}
                </legend>
                <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
                  <Text label={`${p.id} name`} value={p.name} onChange={name => setPart(i, { ...p, name })} />
                  <Choice label={`${p.id} source`} value={p.source_id} values={value.sources.map(s => s.id)} onChange={source_id => setPart(i, { ...p, source_id })} />
                  <Text label={`${p.id} role`} value={p.role ?? ''} onChange={role => setPart(i, { ...p, role: role || null })} />
                  <Text label={`${p.id} slot`} value={p.slot ?? ''} onChange={slot => setPart(i, { ...p, slot: slot || null })} />
                  <Choice label={`${p.id} orientation`} value={p.orientation} values={['forward', 'reverse']} onChange={orientation => setPart(i, { ...p, orientation })} />
                  <Choice label={`${p.id} preparation`} value={prep.kind} values={['donor', 'pcr', 'synthesis', 'prepared']} onChange={kind => setPrep(structuredClone(preparationChoices[kind]))} />
                </div>

                {prep.kind === 'donor' && (
                  <Num
                    label={`${p.id} retained fragment index`}
                    min={0}
                    integer
                    value={prep.retained_fragment_index}
                    onChange={v => setPrep({ ...prep, retained_fragment_index: v ?? NaN })}
                  />
                )}

                {(prep.kind === 'pcr' || prep.kind === 'synthesis') && (
                  <div className="space-y-2">
                    <RegionFields label={`${p.id} payload region`} value={prep.region} onChange={region => setPrep({ ...prep, region })} />
                    <p className="text-[11px] leading-relaxed text-slate-400">
                      Payload excludes the supplied fusion bases. Fusion strings use the final top-reference axis; right physical protrusion is its reverse complement. Clamps/spacers are explicit choices, not vendor activity guarantees.
                    </p>
                    <TailFields label={`${p.id} left`} value={prep.left} onChange={left => setPrep({ ...prep, left })} />
                    <TailFields label={`${p.id} right`} value={prep.right} onChange={right => setPrep({ ...prep, right })} />
                    {prep.kind === 'pcr' && (
                      <div className="space-y-1">
                        <Num label={`${p.id} forward anneal length`} integer min={8} value={prep.forward_anneal_length} onChange={v => setPrep({ ...prep, forward_anneal_length: v ?? NaN })} />
                        <Num label={`${p.id} reverse anneal length`} integer min={8} value={prep.reverse_anneal_length} onChange={v => setPrep({ ...prep, reverse_anneal_length: v ?? NaN })} />
                        <Num label={`${p.id} QC minimum binding length`} integer min={1} value={prep.qc_min_binding_anneal_length} onChange={v => setPrep({ ...prep, qc_min_binding_anneal_length: v ?? NaN })} />
                        <p className="text-[11px] text-slate-400">Explicit frozen footprints. Automatic footprint search is not implemented by this core leaf.</p>
                      </div>
                    )}
                  </div>
                )}

                {prep.kind === 'prepared' ? (
                  <div className="space-y-2">
                    <EndFields label={`${p.id} left end`} value={prep.left_end} onChange={left_end => setPrep({ ...prep, left_end })} />
                    <EndFields label={`${p.id} right end`} value={prep.right_end} onChange={right_end => setPrep({ ...prep, right_end })} />
                  </div>
                ) : (
                  <div className="space-y-2">
                    <Indices
                      label={`${p.id} removed fragment indices`}
                      value={prep.removed_fragment_indices}
                      onChange={removed_fragment_indices => setPrep({ ...prep, removed_fragment_indices })}
                    />
                    <p className="text-[11px] text-slate-400">
                      Unremoved dropout fragments remain reactive background; no purification is inferred.
                    </p>
                    {digest?.fragments.map((f, n) => (
                      <div key={n} className="space-y-1.5 rounded-md border border-slate-800 bg-slate-900/70 p-2">
                        <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                          <span className="font-medium text-slate-200">
                            Fragment {n}: {f.top_strand_sequence.length} bp
                          </span>
                          {prep.kind === 'donor' && (
                            <button
                              type="button"
                              className={ggBtnSm}
                              onClick={() => setPrep({ ...prep, retained_fragment_index: n })}
                            >
                              Retain {p.id} fragment {n}
                            </button>
                          )}
                        </div>
                        <code className="block max-h-16 overflow-auto break-all rounded bg-slate-950 p-1.5 font-mono text-[11px] text-slate-300">
                          {f.top_strand_sequence}
                        </code>
                        <Check
                          label={`Remove ${p.id} fragment ${n} from reaction`}
                          value={prep.removed_fragment_indices.includes(n)}
                          onChange={remove =>
                            setPrep({
                              ...prep,
                              removed_fragment_indices: remove
                                ? [...new Set([...prep.removed_fragment_indices, n])]
                                : prep.removed_fragment_indices.filter(x => x !== n),
                            })
                          }
                        />
                      </div>
                    ))}
                  </div>
                )}

                <div className="flex flex-wrap items-center gap-2 border-t border-slate-800/80 pt-2">
                  <button type="button" className={ggBtnSm} disabled={i === 0} onClick={() => move(i, -1)}>
                    Move {p.id} earlier
                  </button>
                  <button type="button" className={ggBtnSm} disabled={i === value.parts.length - 1} onClick={() => move(i, 1)}>
                    Move {p.id} later
                  </button>
                  <button
                    type="button"
                    className={ggBtnDanger}
                    onClick={() => onChange({ ...value, parts: value.parts.filter((_, j) => j !== i) })}
                  >
                    Remove part {p.id}
                  </button>
                </div>
              </fieldset>
            );
          })}

          <fieldset className={ggFieldset}>
            <legend className={ggLegend}>Add a part instance (sources may be reused)</legend>
            <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-3">
              <Text label="New part ID" value={newPartId} onChange={setNewPartId} />
              <Choice label="New part source" value={partSource} values={value.sources.map(s => s.id)} onChange={setPartSource} />
              <Choice label="New part preparation" value={newKind} values={['donor', 'pcr', 'synthesis', 'prepared']} onChange={setNewKind} />
            </div>
            <div className="flex flex-wrap items-center gap-2 pt-1">
              <button
                type="button"
                className={ggBtnPrimary}
                disabled={!newPartId || !partSource}
                onClick={() =>
                  onChange({
                    ...value,
                    parts: [
                      ...value.parts,
                      {
                        id: newPartId,
                        name: newPartId,
                        source_id: partSource,
                        role: null,
                        slot: null,
                        orientation: 'forward',
                        preparation: structuredClone(preparationChoices[newKind]),
                      },
                    ],
                  })
                }
              >
                Add part
              </button>
            </div>
            <p className="text-[11px] text-slate-400">
              Preparation templates are caller-supplied recommendations; inspect every explicit value before design.
            </p>
          </fieldset>
        </div>
      )}

      <details className={ggDetails}>
        <summary className={ggSummary}>Shared primer thermodynamics</summary>
        <div className="mt-2 space-y-2">
          <p className="text-[11px] text-slate-400">
            Requested algorithm: {value.primer_settings.algorithm}; salt correction: {value.primer_settings.salt_correction}. Discovery never replaces these values.
          </p>
          <PrimerTmSettingsPanel
            sequenceType="dna"
            settings={value.primer_settings}
            options={tmOptions}
            onChange={primer_settings => onChange({ ...value, primer_settings })}
          />
        </div>
      </details>
    </section>
  );
}
