import { useState, type ReactNode } from 'react';
import { fetchRestrictionCatalogBrowse } from '../../../../lib/restrictionAnalysis';
import { useQuery } from '@tanstack/react-query';
import { fetchNucleotideSequences, fetchMolBioSequenceRevisions, type PrimerTmOptionsResponse } from '../../../../lib/api';
import type { WorkflowRequest, AssembleTask, PrimerSelectionSettings } from '../../../../lib/goldenGateWorkflowTypes';
import type {
  CDSConstraint,
  DatasetChoice,
  DigestOutcome,
  GoldenGateDesignRequest,
  PreparationChoices,
  ReactionPart,
  ReactionReagent,
  SourceChoice,
} from '../../../../lib/goldenGateDesign';
import * as defaults from '../../../../lib/goldenGateWorkflowDefaults';
import { GoldenGatePartsEditor } from './GoldenGatePartsEditor';
import { GoldenGateFidelityEditor, GoldenGateOverhangSearchEditor, GoldenGateWindowSearchEditor } from './GoldenGateFidelityEditor';
import { GoldenGateDomesticationEditor } from './GoldenGateDomesticationEditor';
import { GoldenGateReactionEditor } from './GoldenGateReactionEditor';
import { GoldenGateEnzymeCards } from './GoldenGateEnzymeCards';
import { GoldenGatePartsStairs, buildWorkflowStairParts } from './GoldenGatePartsStairs';
import {
  Check,
  Choice,
  Num,
  Text,
  ggBtn,
  ggBtnDanger,
  ggBtnSm,
  ggDetails,
  ggFieldset,
  ggLegend,
  ggSummary,
} from './Fields';

export const preparationChoices: PreparationChoices = {
  donor: { kind: 'donor', retained_fragment_index: 0, removed_fragment_indices: [] },
  prepared: {
    kind: 'prepared',
    left_end: { type: 'blunt', overhang: '', label: null, protruding_strand: null },
    right_end: { type: 'blunt', overhang: '', label: null, protruding_strand: null },
  },
  synthesis: {
    kind: 'synthesis',
    region: { start: 0, end: 0, wraps_origin: false },
    left: { clamp: '', spacer: '', fusion: '' },
    right: { clamp: '', spacer: '', fusion: '' },
    removed_fragment_indices: [],
  },
  pcr: {
    kind: 'pcr',
    region: { start: 0, end: 0, wraps_origin: false },
    left: { clamp: '', spacer: '', fusion: '' },
    right: { clamp: '', spacer: '', fusion: '' },
    forward_anneal_length: 20,
    reverse_anneal_length: 20,
    qc_min_binding_anneal_length: 12,
    removed_fragment_indices: [],
  },
};

export function initialWorkflow(task: WorkflowRequest['task'], core: GoldenGateDesignRequest): WorkflowRequest {
  const common = { schema_version: 'bms.golden-gate-design.v1' as const, fidelity: { ...defaults.fidelitySettingsDefaults } };
  if (task === 'assemble_parts') return { ...core, ...common, task, automatic_primers: [], domestication: [], reaction: null };
  if (task === 'evaluate_overhangs') return { ...common, task, junctions: [], inventory: [], inventory_complete: false };
  if (task === 'optimize_overhangs') {
    return {
      ...common,
      task,
      candidate_domain: [],
      junction_count: 2,
      end_length: 4,
      fixed: [],
      required: [],
      excluded: [],
      search: { ...defaults.searchControlsDefaults },
    };
  }
  return {
    ...common,
    task,
    target: structuredClone(core.sources[0] ?? { id: 'target', source: { kind: 'inline', sequence: '', topology: 'linear', features: [] } }),
    enzyme: core.enzyme,
    windows: [],
    fixed_positions: [],
    fixed_overhangs: [],
    required: [],
    excluded: [],
    protected_regions: [],
    frame_constraints: [],
    min_fragment_length: 1,
    max_fragment_length: null,
    target_fragment_length: null,
    display_origin: 0,
    preparation: {
      kind: 'synthesis',
      clamp: '',
      spacer: '',
      forward_anneal_length: 20,
      reverse_anneal_length: 20,
      qc_min_binding_anneal_length: 12,
    },
    terminal_right_fusion: null,
    primer_settings: core.primer_settings,
    search: { ...defaults.searchControlsDefaults },
    reaction: null,
  };
}

export function GoldenGateWorkflowControls({
  value: r,
  onChange,
  sourceChoices,
  enzymes,
  datasets,
  tmOptions,
  digests = [],
  partsStairs,
}: {
  digests?: DigestOutcome[];
  value: WorkflowRequest;
  onChange: (v: WorkflowRequest) => void;
  sourceChoices: SourceChoice[];
  enzymes: GoldenGateDesignRequest['enzyme'][];
  datasets: DatasetChoice[];
  tmOptions: PrimerTmOptionsResponse | null;
  partsStairs?: ReactNode;
}) {
  const [editOpen, setEditOpen] = useState(false);
  const catalog = useQuery({
    queryKey: ['molbio-restriction-catalog'],
    queryFn: ({ signal }) => fetchRestrictionCatalogBrowse({ signal }),
    enabled: editOpen,
    staleTime: 300000,
  });
  const [browse, setBrowse] = useState(false);
  const [search, setSearch] = useState('');
  const [page, setPage] = useState(0);
  const [sequenceId, setSequenceId] = useState('');
  const sequences = useQuery({
    queryKey: ['nucleotide-sequences', 'gg-source', search, page],
    queryFn: async () => (await fetchNucleotideSequences({ search, limit: 50, offset: page * 50 })).data,
    enabled: browse,
    staleTime: 300000,
  });
  const revisions = useQuery({
    queryKey: ['molbio-sequence-revisions', sequenceId],
    queryFn: async () => (await fetchMolBioSequenceRevisions(sequenceId)).data,
    enabled: !!sequenceId,
    staleTime: 300000,
  });
  const choices: SourceChoice[] = [
    ...sourceChoices,
    ...(revisions.data ?? []).map(rev => ({
      label: `${sequenceId} revision ${rev.revision_number} (${rev.content_length} bp)`,
      source: { id: rev.revision_id, source: { kind: 'molecular_revision' as const, revision_id: rev.revision_id } },
    })),
  ];
  const fidelity = {
    ...r.fidelity,
    junctions: r.task === 'evaluate_overhangs' ? r.junctions : [],
    inventory: r.task === 'evaluate_overhangs' ? r.inventory : [],
    inventory_complete: r.task === 'evaluate_overhangs' && r.inventory_complete,
  };
  const setPhysical = (patch: { reaction: AssembleTask['reaction'] }) => onChange({ ...r, ...patch } as WorkflowRequest);

  const step1Ready =
    r.task === 'assemble_parts'
      ? Boolean(r.enzyme.enzyme_id) && r.sources.length > 0
      : r.task === 'split_target'
        ? Boolean(r.enzyme.enzyme_id) && Boolean(r.target)
        : r.task === 'evaluate_overhangs'
          ? r.junctions.length > 0
          : r.candidate_domain.length > 0;
  const step2Ready =
    r.task === 'assemble_parts'
      ? r.parts.length > 0 || r.domestication.length > 0 || digests.length > 0
      : r.task === 'split_target'
        ? r.windows.length > 0 || r.fixed_positions.length > 0 || r.fixed_overhangs.length > 0
        : Boolean(r.fidelity.dataset_id);
  const step3Ready =
    r.task === 'assemble_parts'
      ? r.automatic_primers.length > 0 || Boolean(r.reaction) || digests.length > 0
      : r.task === 'split_target'
        ? Boolean(r.reaction) || r.preparation.kind === 'pcr'
        : step1Ready && step2Ready;

  const workflowSteps = [
    { id: 'target-enzyme', label: '1. Target & Enzyme', done: step1Ready, active: !step1Ready },
    { id: 'cuts-domestication', label: '2. Cuts & Domestication', done: step1Ready && step2Ready, active: step1Ready && !step2Ready },
    { id: 'primers-save', label: '3. Primers & Save', done: step1Ready && step2Ready && step3Ready, active: step1Ready && step2Ready && !step3Ready },
  ];

  const sourceUI = (
    <details onToggle={e => setBrowse(e.currentTarget.open)} className={ggDetails}>
      <summary className={ggSummary}>Browse saved source revisions / next-stage products</summary>
      <div className="mt-2 space-y-2">
        <Text
          label="Source library search"
          value={search}
          onChange={v => {
            setSearch(v);
            setPage(0);
          }}
        />
        <Choice
          label="Saved source sequence"
          value={sequenceId}
          values={['', ...(sequences.data ?? []).map(s => s.id)]}
          onChange={setSequenceId}
        />
        {sequences.data?.map(s => (
          <p key={s.id} className="font-mono text-[11px] text-slate-300">
            {s.id}: {s.name}
          </p>
        ))}
        <div className="flex flex-wrap items-center gap-2 pt-1">
          <button type="button" className={ggBtnSm} disabled={!page} onClick={() => setPage(page - 1)}>
            Previous sources
          </button>
          <button type="button" className={ggBtnSm} disabled={sequences.data?.length !== 50} onClick={() => setPage(page + 1)}>
            More sources
          </button>
        </div>
        {(sequences.error || revisions.error) && (
          <p role="alert" className="text-xs text-rose-300">
            Could not read sources: {String(sequences.error || revisions.error)}
          </p>
        )}
      </div>
    </details>
  );

  const fallbackStairs =
    partsStairs === undefined && (r.task === 'assemble_parts' || r.task === 'split_target')
      ? (() => {
          const model = buildWorkflowStairParts(r, undefined, undefined);
          return (
            <GoldenGatePartsStairs
              parts={model.parts}
              topology={model.topology}
              enzymeName={model.enzymeName}
              domestication={model.domestication}
            />
          );
        })()
      : partsStairs;

  return (
    <div className="space-y-3">
      <ol
        aria-label="Golden Gate workflow progress"
        data-gg-workflow-steps="true"
        className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-700/80 bg-slate-900/70 px-3 py-2 text-xs"
      >
        {workflowSteps.map((step, index) => (
          <li key={step.id} className="inline-flex items-center gap-2">
            <span
              data-gg-step={step.id}
              data-gg-step-state={step.done ? 'complete' : step.active ? 'active' : 'upcoming'}
              className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 transition-colors ${
                step.done
                  ? 'border-emerald-500/45 bg-emerald-500/15 text-emerald-200'
                  : step.active
                    ? 'border-cyan-400/55 bg-cyan-500/15 font-medium text-cyan-100'
                    : 'border-slate-700 bg-slate-800/70 text-slate-400'
              }`}
            >
              {step.label}
            </span>
            {index < workflowSteps.length - 1 && (
              <span aria-hidden="true" className="text-slate-500">
                →
              </span>
            )}
          </li>
        ))}
      </ol>

      {(r.task === 'assemble_parts' || r.task === 'split_target') && (
        <GoldenGateEnzymeCards
          selectedEnzyme={r.enzyme}
          enzymeChoices={enzymes}
          datasets={datasets}
          onSelect={enzyme => onChange({ ...r, enzyme })}
        />
      )}

      {fallbackStairs}

      {(r.task === 'assemble_parts' || r.task === 'split_target') && sourceUI}

      {r.task === 'assemble_parts' && (
        <GoldenGatePartsEditor
          hideEnzymeSelector
          digests={digests}
          value={r}
          onChange={core => onChange({ ...r, ...core })}
          sourceChoices={choices}
          enzymeChoices={enzymes}
          datasets={datasets}
          preparationChoices={preparationChoices}
          tmOptions={tmOptions}
        />
      )}

      {r.task === 'split_target' && (
        <div className="space-y-3">
          <GoldenGatePartsEditor
            hideEnzymeSelector
            targetOnly
            value={{
              schema_version: r.schema_version,
              task: 'assemble_parts',
              sources: [r.target],
              parts: [],
              enzyme: r.enzyme,
              target: {
                topology: r.target.source.kind === 'inline' ? r.target.source.topology : 'linear',
                display_origin: r.display_origin,
                exact_sequence: null,
              },
              primer_settings: r.primer_settings,
            }}
            onChange={core =>
              onChange({
                ...r,
                target: core.sources.at(-1) ?? r.target,
                enzyme: core.enzyme,
                display_origin: core.target.display_origin,
                primer_settings: core.primer_settings,
              })
            }
            sourceChoices={choices}
            enzymeChoices={enzymes}
            datasets={datasets}
            preparationChoices={preparationChoices}
            tmOptions={tmOptions}
          />
          <p className="text-[11px] leading-relaxed text-slate-400">
            The split target is the last explicitly selected source. Its own topology is authoritative; immutable revisions retain their topology. Fragment preparation is set below.
          </p>
          <div className={ggFieldset}>
            <Num label="Split display origin" min={0} integer value={r.display_origin} onChange={v => onChange({ ...r, display_origin: v ?? NaN })} />
            <GoldenGateWindowSearchEditor
              nativeWorkflow
              value={{
                sequence: r.target.source.kind === 'inline' ? r.target.source.sequence : '',
                topology: r.target.source.kind === 'inline' ? r.target.source.topology : 'linear',
                end_length: 4,
                windows: r.windows.map(w => [w.start, w.end]),
                fixed_positions: r.fixed_positions,
                fixed_overhangs: r.fixed_overhangs,
                required: r.required,
                excluded: r.excluded,
                protected_regions: r.protected_regions.map(w => [w.start, w.end]),
                frame_constraints: r.frame_constraints.map(w => [w.start, w.end, w.origin, w.phase]),
                min_fragment_length: r.min_fragment_length,
                max_fragment_length: r.max_fragment_length,
                target_fragment_length: r.target_fragment_length,
                settings: r.search,
              }}
              onChange={v =>
                onChange({
                  ...r,
                  target:
                    r.target.source.kind === 'inline'
                      ? { ...r.target, source: { ...r.target.source, sequence: v.sequence, topology: v.topology } }
                      : r.target,
                  windows: v.windows.map(([start, end]) => ({ start, end })),
                  fixed_positions: v.fixed_positions,
                  fixed_overhangs: v.fixed_overhangs,
                  required: v.required,
                  excluded: v.excluded,
                  protected_regions: v.protected_regions.map(([start, end]) => ({ start, end })),
                  frame_constraints: v.frame_constraints.map(([start, end, origin, phase]) => ({
                    start,
                    end,
                    origin,
                    phase: phase as 0 | 1 | 2,
                  })),
                  min_fragment_length: v.min_fragment_length,
                  max_fragment_length: v.max_fragment_length,
                  target_fragment_length: v.target_fragment_length,
                  search: v.settings,
                })
              }
            />
            <Choice
              label="Split preparation"
              value={r.preparation.kind}
              values={['pcr', 'synthesis']}
              onChange={kind => onChange({ ...r, preparation: { ...r.preparation, kind } })}
            />
            <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
              {(['clamp', 'spacer'] as const).map(k => (
                <Text
                  key={k}
                  label={`Split ${k}`}
                  value={r.preparation[k]}
                  onChange={v => onChange({ ...r, preparation: { ...r.preparation, [k]: v } })}
                />
              ))}
              {(['forward_anneal_length', 'reverse_anneal_length', 'qc_min_binding_anneal_length'] as const).map(k => (
                <Num
                  key={k}
                  label={`Split ${k}`}
                  value={r.preparation[k]}
                  integer
                  min={k === 'qc_min_binding_anneal_length' ? 1 : 8}
                  onChange={v => onChange({ ...r, preparation: { ...r.preparation, [k]: v ?? NaN } })}
                />
              ))}
            </div>
            <Text
              label="Linear terminal right fusion"
              value={r.terminal_right_fusion ?? ''}
              onChange={v => onChange({ ...r, terminal_right_fusion: v || null })}
            />
          </div>
        </div>
      )}

      <details className={ggDetails}>
        <summary className={ggSummary}>Empirical reference / evaluation</summary>
        <div className="mt-2">
          <GoldenGateFidelityEditor
            evaluation={r.task === 'evaluate_overhangs'}
            value={fidelity}
            datasets={datasets}
            onChange={v => {
              const f = {
                dataset_id: v.dataset_id,
                condition_use: v.condition_use,
                include_pair_observations: v.include_pair_observations,
              };
              onChange(
                r.task === 'evaluate_overhangs'
                  ? { ...r, fidelity: f, junctions: v.junctions, inventory: v.inventory, inventory_complete: v.inventory_complete }
                  : { ...r, fidelity: f },
              );
            }}
          />
        </div>
      </details>

      {r.task === 'optimize_overhangs' && (
        <div className={ggFieldset}>
          <GoldenGateOverhangSearchEditor
            value={{ ...r, settings: r.search }}
            onChange={v =>
              onChange({
                ...r,
                candidate_domain: v.candidate_domain,
                junction_count: v.junction_count,
                end_length: v.end_length as 3 | 4,
                fixed: v.fixed,
                required: v.required,
                excluded: v.excluded,
                search: v.settings,
              })
            }
          />
        </div>
      )}

      {r.task === 'assemble_parts' && (
        <details className={ggDetails}>
          <summary className={ggSummary}>Automatic primer selection</summary>
          <div className="mt-2 space-y-2">
            <p className="text-[11px] text-slate-400">
              Uses the shared native designer; requested ranges remain separate from effective fixed footprints.
            </p>
            {r.parts
              .filter(p => p.preparation.kind === 'pcr')
              .map(p => {
                const a = r.automatic_primers.find(x => x.part_id === p.id);
                return (
                  <fieldset key={p.id} className={ggFieldset}>
                    <legend className={ggLegend}>{p.id}</legend>
                    <Check
                      label={`Automatic primers ${p.id}`}
                      value={!!a}
                      onChange={yes =>
                        onChange({
                          ...r,
                          automatic_primers: yes
                            ? [...r.automatic_primers, { part_id: p.id, pair_rank: 1, settings: { ...defaults.primerSelectionSettingsDefaults } }]
                            : r.automatic_primers.filter(x => x.part_id !== p.id),
                        })
                      }
                    />
                    {a && (
                      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
                        <Num
                          label={`${p.id} pair rank`}
                          min={1}
                          integer
                          value={a.pair_rank}
                          onChange={v =>
                            onChange({
                              ...r,
                              automatic_primers: r.automatic_primers.map(x => (x === a ? { ...a, pair_rank: v ?? NaN } : x)),
                            })
                          }
                        />
                        {(Object.keys(defaults.primerSelectionSettingsDefaults) as (keyof PrimerSelectionSettings)[]).map(k => (
                          <Num
                            key={k}
                            label={`${p.id} ${k}`}
                            value={a.settings[k]}
                            onChange={v =>
                              onChange({
                                ...r,
                                automatic_primers: r.automatic_primers.map(x =>
                                  x === a ? { ...a, settings: { ...a.settings, [k]: v ?? NaN } } : x,
                                ),
                              })
                            }
                          />
                        ))}
                      </div>
                    )}
                  </fieldset>
                );
              })}
          </div>
        </details>
      )}

      {r.task === 'assemble_parts' && (
        <details onToggle={e => setEditOpen(e.currentTarget.open)} className={ggDetails}>
          <summary className={ggSummary}>Explicit domestication proposals</summary>
          <div className="mt-2 space-y-2.5">
            {catalog.isFetching && <p className="text-[11px] text-slate-400">Loading complete compact enzyme inventory…</p>}
            {catalog.error && (
              <p role="alert" className="text-xs text-rose-300">
                Could not load the complete catalog: {String(catalog.error)}
              </p>
            )}
            {catalog.data && (
              <p className="text-[11px] text-slate-400">
                Complete catalog: {catalog.data.items.length} enzymes. Shared catalog identity: {catalog.data.catalog.catalog_id}.
              </p>
            )}
            {r.sources.map(s => {
              const e = r.domestication.find(x => x.source_id === s.id);
              return (
                <fieldset key={s.id} className={ggFieldset}>
                  <legend className={ggLegend}>{s.id}</legend>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      className={e ? ggBtnDanger : ggBtn}
                      onClick={() =>
                        onChange({
                          ...r,
                          domestication: e
                            ? r.domestication.filter(x => x !== e)
                            : [
                                ...r.domestication,
                                {
                                  source_id: s.id,
                                  settings: structuredClone(defaults.domesticationSettingsDefaults) as unknown as AssembleTask['domestication'][number]['settings'],
                                  accepted_sequence: null,
                                },
                              ],
                        })
                      }
                    >
                      {e ? 'Remove' : 'Add'} edit request {s.id}
                    </button>
                  </div>
                  {e && (
                    <GoldenGateDomesticationEditor
                      value={e.settings}
                      onChange={settings =>
                        onChange({
                          ...r,
                          domestication: r.domestication.map(x => (x === e ? { ...e, settings, accepted_sequence: null } : x)),
                        })
                      }
                      featureIds={s.source.kind === 'inline' ? s.source.features.map(f => f.id) : e.settings.cds.map(c => c.feature_id)}
                      siteChoices={(catalog.data?.items ?? []).map(item => ({
                        enzyme_id: item.enzyme_id,
                        recognition_sequence: item.site_iupac,
                        starts: null,
                      }))}
                      cdsTemplate={
                        {
                          ...defaults.cDSConstraintDefaults,
                          feature_id: '',
                          region: { start: 0, end: 0, wraps_origin: false },
                        } as unknown as CDSConstraint
                      }
                    />
                  )}
                </fieldset>
              );
            })}
          </div>
        </details>
      )}

      {(r.task === 'assemble_parts' || r.task === 'split_target') && (
        <details className={ggDetails}>
          <summary className={ggSummary}>Optional reaction worksheet</summary>
          <div className="mt-2 space-y-2">
            <Check
              label="Calculate reaction worksheet"
              value={!!r.reaction}
              onChange={v => setPhysical({ reaction: v ? { settings: { ...defaults.reactionSettingsDefaults }, parts: [], reagents: [] } : null })}
            />
            {r.reaction && (
              <GoldenGateReactionEditor
                value={r.reaction}
                onChange={reaction => setPhysical({ reaction })}
                partIds={
                  r.task === 'assemble_parts'
                    ? r.parts.map(p => p.id)
                    : Array.from(
                        { length: r.windows.length + (r.target.source.kind === 'inline' && r.target.source.topology === 'circular' ? 0 : 1) },
                        (_, i) => `part-${i + 1}`,
                      )
                }
                templates={{
                  part: { ...defaults.reactionPartDefaults, part_id: '' } as ReactionPart,
                  reagent: { ...defaults.reactionReagentDefaults, reagent_id: '', name: '', role: 'other' } as ReactionReagent,
                  cycling: { name: '', provenance: null, blocks: [] },
                }}
              />
            )}
          </div>
        </details>
      )}
    </div>
  );
}
