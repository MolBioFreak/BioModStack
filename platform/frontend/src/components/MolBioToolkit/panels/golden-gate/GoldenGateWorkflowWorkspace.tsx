import { useEffect, useRef, useState } from 'react';
import { useInfiniteQuery, useQuery, useQueryClient } from '@tanstack/react-query';
import {
  createUserTemplate,
  fetchGoldenGateAssemblyOptions,
  fetchNucleotideSequence,
  fetchPrimerTmOptions,
  fetchSavedGibsonWorkups,
  fetchUserTemplate,
  fetchUserTemplates,
  type GoldenGateAssemblyOptionsResponse,
} from '../../../../lib/api';
import {
  cloneGoldenGateRequest,
  designGoldenGate,
  exportGoldenGateDesign,
  freezeGoldenGateSelection,
  importGoldenGateDesign,
  readGoldenGateDesign,
  saveGoldenGateDesign,
} from '../../../../lib/goldenGateWorkflow';
import type { AssembleTask, SavedDesign, WorkflowRequest, WorkflowResult } from '../../../../lib/goldenGateWorkflowTypes';
import { reusableDigestChoices } from '../../../../lib/goldenGateDesign';
import type {
  FidelityResult,
  GoldenGateDesignRequest,
  GoldenGateDesignResult,
  SearchResult,
  Solution,
  SourceChoice,
} from '../../../../lib/goldenGateDesign';
import * as defaults from '../../../../lib/goldenGateWorkflowDefaults';
import { thermodynamicsDefaults } from '../../../../lib/goldenGateWorkflowDefaults';
import type { SequenceData } from '../../types';
import { SequenceViewer } from '../../SequenceViewer';
import { DEFAULT_VISIBILITY } from '../../sequenceViewerConstants';
import { GoldenGateWorkflowControls, initialWorkflow } from './GoldenGateWorkflowControls';
import {
  GoldenGateDesignResults,
  GoldenGateDomesticationResults,
  GoldenGateFidelityResults,
  GoldenGateKpiStrip,
  GoldenGateReactionResults,
} from './GoldenGateDesignResults';
import { GoldenGateSearchResults } from './GoldenGateSearchResults';
import {
  Choice,
  Text,
  ggBtn,
  ggBtnCyan,
  ggBtnDanger,
  ggBtnPrimary,
  ggBtnSm,
  ggCard,
  ggDetails,
  ggSummary,
} from './Fields';
import { GoldenGateBatchPanel } from './GoldenGateBatchPanel';
import { findTypeIisRecognitionSite } from './GoldenGateEnzymeCards';
import { GoldenGatePartsStairs, buildWorkflowStairParts } from './GoldenGatePartsStairs';
import type { BatchRequest, BatchScope, BatchSlot } from '../../../../lib/goldenGateBatch';

export function workflowProduct(product: Solution, design: GoldenGateDesignResult, name: string): SequenceData {
  const features = product.features.map(f => ({
    ...f,
    start: f.segments[0]?.start ?? 0,
    end: f.segments.at(-1)?.end ?? 0,
    strand: (f.strand === -1 ? -1 : 1) as 1 | -1,
    qualifiers: {
      ...f.qualifiers,
      bms_strand: f.strand,
      codon_start: f.codon_start,
      bms_status: f.status,
      bms_frame_preserved: f.frame_preserved,
    },
  }));
  return {
    name,
    sequence: product.sequence,
    circular: product.topology === 'circular',
    sequenceType: 'dna',
    features,
    primers: design.primers.flatMap(p => {
      const f = features.find(feat => feat.id === `${p.part_id}:${p.id}:binding` || feat.id === `${p.id}:binding`);
      return f
        ? [
            {
              id: p.id,
              name: p.id,
              sequence: p.full_sequence,
              start: f.start,
              end: f.end,
              strand: f.strand,
              tm: p.tm.tm ?? undefined,
              tm_settings: design.primer_settings,
              notes: { annealing_sequence: p.annealing_sequence, footprint_mappings: p.footprint_mappings },
            },
          ]
        : [];
    }),
  };
}

export default function GoldenGateWorkflowWorkspace({
  sequenceData,
  options: suppliedOptions,
  onLoadProduct,
  operationId,
  suggested,
}: {
  sequenceData: SequenceData;
  options: GoldenGateAssemblyOptionsResponse | null;
  onLoadProduct: (v: SequenceData, id?: string | null) => void;
  operationId?: string;
  suggested?: { request: WorkflowRequest } | null;
}) {
  const discovery = useQuery({
    queryKey: ['molbio-golden-gate-options'],
    queryFn: async ({ signal }) => (await fetchGoldenGateAssemblyOptions(signal)).data,
    enabled: !suppliedOptions,
    staleTime: 300000,
  });
  const options = suppliedOptions ?? discovery.data ?? null;
  const source: SourceChoice = {
    label: `Editor snapshot: ${sequenceData.name}`,
    source: {
      id: 'source',
      source: {
        kind: 'inline',
        sequence: sequenceData.sequence,
        topology: sequenceData.circular ? 'circular' : 'linear',
        features: sequenceData.features.map(f => ({
          id: f.id,
          name: f.name,
          type: f.type,
          segments: (f.segments ?? [{ start: f.start, end: f.end }]).map(s => ({ ...s, wraps_origin: s.start > s.end })),
          strand: f.strand,
          qualifiers: f.qualifiers ?? f.notes ?? {},
          codon_start: (f.qualifiers?.codon_start as 1 | 2 | 3) ?? null,
          status: 'intact',
          frame_preserved: null,
        })),
      },
    },
  };
  const enzymes = options?.catalog
    ? options.enzymes
        .filter(e => !options.raw_design || options.raw_design.raw_enzyme_adapters.includes(e.canonical_name))
        .map(e => ({ enzyme_id: e.enzyme_id, ...options.catalog! }))
    : [];
  const datasets = (options?.raw_design?.datasets ?? []).map(d => ({
    id: d.id,
    label: d.id,
    description: `${d.restriction_enzyme_variant} · ${d.thermal_profile} · ${d.buffer}`,
  }));
  const core: GoldenGateDesignRequest = {
    schema_version: 'bms.golden-gate-design.v1',
    task: 'assemble_parts',
    sources: [source.source],
    parts: [],
    target: { topology: 'circular', display_origin: 0, exact_sequence: null },
    enzyme: { enzyme_id: '', catalog_id: '', catalog_sha256: '' },
    primer_settings: { ...thermodynamicsDefaults },
  };
  const [draft, setDraft] = useState<WorkflowRequest>(() => initialWorkflow('assemble_parts', core));
  const [receipt, setReceipt] = useState<{ owner: WorkflowRequest; result: WorkflowResult; saved?: SavedDesign; frozen: boolean } | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [name, setName] = useState('Golden Gate design');
  const [description, setDescription] = useState('');
  const [presetsOpen, setPresetsOpen] = useState(false);
  const [batchSlots, setBatchSlots] = useState<BatchSlot[]>([]);
  const [batchScope, setBatchScope] = useState<BatchScope>({ mode: 'full' });
  const configuration: WorkflowRequest | BatchRequest =
    draft.task === 'assemble_parts' && batchSlots.length
      ? { schema_version: 'bms.golden-gate-batch.v1', base: draft, slots: batchSlots, scope: batchScope }
      : draft;
  const presets = useQuery({
    queryKey: ['user-templates', 'golden_gate_design'],
    queryFn: async () => (await fetchUserTemplates(undefined, undefined, 'golden_gate_design')).data,
    enabled: presetsOpen,
    staleTime: 300000,
  });
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [shelf, setShelf] = useState(false);
  const [openSections, setOpenSections] = useState<{ reaction: boolean; batch: boolean; provenance: boolean }>({
    reaction: false,
    batch: false,
    provenance: false,
  });
  const toggleSection = (section: 'reaction' | 'batch' | 'provenance') => {
    setOpenSections(prev => ({ ...prev, [section]: !prev[section] }));
  };
  const current = useRef(draft);
  current.current = draft;
  const active = useRef<AbortController | null>(null);
  const generation = useRef(0);
  const selectedRef = useRef(selected);
  selectedRef.current = selected;
  // A Save acknowledgement replaces the receipt wrapper, not the result or save intent.
  const saveKey = useRef<{ result: WorkflowResult; selected: string; name: string; description: string; key: string } | null>(null);
  const qc = useQueryClient();
  const tm = useQuery({
    queryKey: ['molbio-primer-tm-options'],
    queryFn: async ({ signal }) => (await fetchPrimerTmOptions(signal)).data,
    staleTime: 300000,
  });
  const workups = useInfiniteQuery({
    queryKey: ['molbio-saved-gibson-workups'],
    queryFn: async ({ pageParam, signal }) => (await fetchSavedGibsonWorkups({ limit: 50, offset: pageParam }, signal)).data,
    initialPageParam: 0,
    getNextPageParam: (p, ps) => (p.length === 50 ? ps.reduce((n, page) => n + page.length, 0) : undefined),
    enabled: shelf,
    staleTime: Infinity,
    gcTime: 1800000,
  });

  const visible = receipt?.owner === draft ? receipt : null;
  const result = visible?.result;
  const candidate = result?.solutions.find(s => s.id === selected);
  const reaction =
    candidate?.reaction !== undefined ? candidate.reaction : selected === result?.selected_solution_id ? result?.reaction : null;

  const edit = (v: WorkflowRequest) => {
    active.current?.abort();
    generation.current++;
    setBusy(false);
    current.current = v;
    setDraft(v);
    setMessage('');
  };

  useEffect(
    () => () => {
      active.current?.abort();
      generation.current++;
    },
    [],
  );

  // Suggest plan "Use this plan": load the proposal's split request into the controls (no run).
  useEffect(() => {
    if (suggested) {
      setBatchSlots([]);
      setReceipt(null);
      const next = structuredClone(suggested.request);
      if (next.fidelity && next.fidelity.dataset_id) {
        next.fidelity = { ...next.fidelity, include_pair_observations: true };
      }
      edit(next);
    }
  }, [suggested]);

  const receive = (r: WorkflowResult, saved?: SavedDesign) => {
    const request = structuredClone(r.requested);
    current.current = request;
    setDraft(request);
    setReceipt({ owner: request, result: r, saved, frozen: true });
    setSelected(r.selected_solution_id);
  };

  useEffect(() => {
    if (!operationId) return;
    const controller = new AbortController();
    const g = ++generation.current;
    active.current?.abort();
    active.current = controller;
    void readGoldenGateDesign(operationId, controller.signal)
      .then(({ data }) => {
        if (g === generation.current && !controller.signal.aborted) receive(data.result, data);
      })
      .catch(e => {
        if (!controller.signal.aborted) setMessage(String(e));
      });
    return () => controller.abort();
  }, [operationId]);

  const run = async () => {
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    const owner = draft;
    const g = ++generation.current;
    setBusy(true);
    setReceipt(null);
    setMessage('');
    try {
      const { data } = await designGoldenGate(structuredClone(owner), controller.signal);
      if (current.current === owner && g === generation.current && !controller.signal.aborted) {
        setReceipt({ owner, result: data, frozen: false });
        setSelected(data.selected_solution_id);
      }
    } catch (e) {
      if (g === generation.current && !controller.signal.aborted) setMessage(String(e));
    } finally {
      if (g === generation.current) setBusy(false);
    }
  };

  const save = async () => {
    if (!visible || !selected) return;
    const owner = draft;
    const sel = selected;
    const g = generation.current;
    if (
      !saveKey.current ||
      saveKey.current.result !== visible.result ||
      saveKey.current.selected !== sel ||
      saveKey.current.name !== name ||
      saveKey.current.description !== description
    ) {
      saveKey.current = { result: visible.result, selected: sel, name, description, key: crypto.randomUUID() };
    }
    try {
      const { data } = await saveGoldenGateDesign({
        schema_version: 'bms.golden-gate-save.v1',
        selection: freezeGoldenGateSelection(visible.result, sel),
        name,
        description: description || null,
        idempotency_key: saveKey.current.key,
      });
      void qc.invalidateQueries({ queryKey: ['molbio-saved-gibson-workups'] });
      if (current.current === owner && selectedRef.current === sel && g === generation.current) {
        setReceipt({ ...visible, saved: data });
        setMessage(`Saved operation ${data.operation_id}`);
      }
    } catch (e) {
      if (current.current === owner && g === generation.current) setMessage(String(e));
    }
  };

  const open = async (id: string) => {
    const g = ++generation.current;
    active.current?.abort();
    const controller = new AbortController();
    active.current = controller;
    try {
      const seq = (await fetchNucleotideSequence(id)).data;
      const op = seq.operation_params?.operation_id;
      if (typeof op !== 'string') throw new Error('This workup uses the historical Assembly viewer.');
      const { data } = await readGoldenGateDesign(op, controller.signal);
      if (g === generation.current) receive(data.result, data);
    } catch (e) {
      if (g === generation.current) setMessage(String(e));
    }
  };

  const download = async () => {
    if (!result) return;
    const displayed = { ...result, selected_solution_id: selected };
    try {
      const saved = visible?.saved;
      const { data } = await exportGoldenGateDesign(
        displayed,
        saved?.selection.solution_id === selected ? saved.operation_id : undefined,
      );
      const url = URL.createObjectURL(data);
      const a = document.createElement('a');
      a.href = url;
      a.download = 'golden-gate.zip';
      a.click();
      URL.revokeObjectURL(url);
    } catch (e) {
      setMessage(String(e));
    }
  };

  const load = (p: Solution) => {
    if (!candidate) return;
    const data = workflowProduct(p, candidate.design, name);
    const saved = visible?.saved?.selection.solution_id === selected ? visible.saved : undefined;
    if (saved) {
      data.operation = 'golden_gate_design';
      data.operationParams = { operation_id: saved.operation_id };
    }
    onLoadProduct(data, saved?.product_document_id);
  };

  const stairModel = buildWorkflowStairParts(draft, candidate, result);
  const queueDomesticationForAffectedSources = () => {
    if (draft.task !== 'assemble_parts' || visible?.frozen) return;
    const affectedSourceIds = Array.from(
      new Set(stairModel.parts.filter(p => (p.internalSiteCount ?? 0) > 0 && p.sourceId).map(p => p.sourceId!)),
    );
    if (!affectedSourceIds.length) return;
    const recognitionSite =
      candidate?.design.geometry.site || findTypeIisRecognitionSite(draft.enzyme.enzyme_id) || '';
    const nextDomestication = [...draft.domestication];
    for (const sourceId of affectedSourceIds) {
      const idx = nextDomestication.findIndex(entry => entry.source_id === sourceId);
      const baseSettings = structuredClone(
        defaults.domesticationSettingsDefaults,
      ) as unknown as AssembleTask['domestication'][number]['settings'];
      const unwantedSites =
        draft.enzyme.enzyme_id && recognitionSite
          ? [{ enzyme_id: draft.enzyme.enzyme_id, recognition_sequence: recognitionSite, starts: null }]
          : [];
      if (idx === -1) {
        nextDomestication.push({
          source_id: sourceId,
          settings: { ...baseSettings, enabled: true, unwanted_sites: unwantedSites },
          accepted_sequence: null,
        });
      } else {
        const existing = nextDomestication[idx];
        const hasSite =
          !recognitionSite ||
          existing.settings.unwanted_sites.some(
            u => u.recognition_sequence.toUpperCase() === recognitionSite.toUpperCase(),
          );
        nextDomestication[idx] = {
          ...existing,
          settings: {
            ...existing.settings,
            enabled: true,
            unwanted_sites: hasSite ? existing.settings.unwanted_sites : [...existing.settings.unwanted_sites, ...unwantedSites],
          },
          accepted_sequence: null,
        };
      }
    }
    edit({ ...draft, domestication: nextDomestication });
    setMessage(
      'Queued explicit domestication request for affected source(s). Run Golden Gate task to compute minimal silent substitutions (original sources remain unchanged).',
    );
  };

  const partsStairsNode =
    draft.task === 'assemble_parts' || draft.task === 'split_target' ? (
      <GoldenGatePartsStairs
        parts={stairModel.parts}
        topology={stairModel.topology}
        enzymeName={stairModel.enzymeName}
        domestication={
          stairModel.domestication
            ? {
                ...stairModel.domestication,
                onQueueDomestication:
                  draft.task === 'assemble_parts' && !visible?.frozen
                    ? queueDomesticationForAffectedSources
                    : undefined,
              }
            : null
        }
      />
    ) : null;

  const activeEnzymeId =
    draft.task === 'assemble_parts' || draft.task === 'split_target' ? draft.enzyme.enzyme_id : '';
  const evalResult = result?.evaluation as unknown as FidelityResult | null | undefined;

  return (
    <section aria-label="Golden Gate native workflow" className="@container space-y-4 text-xs text-slate-200">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-slate-700/80 bg-slate-900/70 px-3.5 py-2.5">
        <div>
          <h3 className="text-sm font-bold text-slate-100">Golden Gate design and workup</h3>
          <p className="mt-0.5 text-[11px] text-slate-400">
            Local planning. No automatic DNA edits, third-party uploads or design on field changes.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {visible?.saved && (
            <span className="inline-flex items-center rounded-full border border-emerald-500/45 bg-emerald-500/15 px-2.5 py-0.5 font-mono text-[10px] font-semibold text-emerald-200">
              Saved · {visible.saved.operation_id}
            </span>
          )}
          {visible?.frozen ? (
            <button
              type="button"
              className={ggBtnPrimary}
              onClick={() => {
                const request = cloneGoldenGateRequest({ ...visible.result, selected_solution_id: selected });
                edit(request);
                setReceipt(null);
              }}
            >
              Clone retained settings into editable design
            </button>
          ) : (
            <>
              <button type="button" className={ggBtnPrimary} onClick={() => void run()}>
                {busy ? 'Restart Golden Gate design' : 'Run Golden Gate task'}
              </button>
              {busy && (
                <button
                  type="button"
                  className={ggBtnDanger}
                  onClick={() => {
                    active.current?.abort();
                    generation.current++;
                    setBusy(false);
                  }}
                >
                  Cancel preview
                </button>
              )}
            </>
          )}
        </div>
      </div>

      {message && (
        <p
          role="status"
          ref={el => el?.scrollIntoView?.({ block: 'nearest' })}
          className="rounded-lg border border-cyan-500/40 bg-cyan-500/10 px-3 py-2 text-xs text-cyan-100"
        >
          {message}
        </p>
      )}

      <div
        data-gg-studio-grid="true"
        className="grid grid-cols-1 items-start gap-4 @4xl:grid-cols-[minmax(0,1.15fr)_minmax(360px,1fr)]"
      >
        {/* LEFT COLUMN: Task, 3-step header, Enzyme Cards, Ordered Parts Stairs, Editors & Secondary Drawers */}
        <div className="min-w-0 space-y-4">
          <fieldset disabled={visible?.frozen} className="m-0 min-w-0 space-y-3 border-0 p-0">
            <div className="rounded-xl border border-slate-700/80 bg-slate-900/60 px-3.5 py-2">
              <Choice
                label="Golden Gate task"
                value={draft.task}
                values={['assemble_parts', 'split_target', 'evaluate_overhangs', 'optimize_overhangs']}
                onChange={task => edit(initialWorkflow(task, draft.task === 'assemble_parts' ? draft : core))}
              />
            </div>
            <GoldenGateWorkflowControls
              value={draft}
              onChange={edit}
              digests={
                receipt?.result.requested.task === 'assemble_parts' && draft.task === 'assemble_parts'
                  ? reusableDigestChoices(
                      receipt.result.requested,
                      draft,
                      receipt.result.solutions.find(s => s.id === selected)?.design.digests ?? [],
                    )
                  : []
              }
              sourceChoices={[source]}
              enzymes={enzymes}
              datasets={datasets}
              tmOptions={tm.data ?? null}
              partsStairs={partsStairsNode}
            />
          </fieldset>

          {/* Collapsible Secondary Footer Chips (Reaction, Batch, Provenance) */}
          <div className="space-y-3">
            <div
              role="group"
              aria-label="Secondary Golden Gate sections"
              data-gg-secondary-chips="true"
              className="flex flex-wrap items-center gap-2"
            >
              <button
                type="button"
                aria-expanded={openSections.reaction}
                data-gg-chip="reaction"
                onClick={() => toggleSection('reaction')}
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                  openSections.reaction
                    ? 'border-indigo-400/70 bg-indigo-500/20 text-indigo-100'
                    : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:bg-slate-700/80'
                }`}
              >
                <span>Reaction</span>
                {reaction && <span className="h-1.5 w-1.5 rounded-full bg-emerald-400" aria-hidden="true" />}
              </button>
              <button
                type="button"
                aria-expanded={openSections.batch}
                data-gg-chip="batch"
                disabled={draft.task !== 'assemble_parts'}
                onClick={() => toggleSection('batch')}
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-45 ${
                  openSections.batch
                    ? 'border-indigo-400/70 bg-indigo-500/20 text-indigo-100'
                    : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:bg-slate-700/80'
                }`}
              >
                <span>Batch</span>
                {batchSlots.length > 0 && (
                  <span className="rounded-full bg-black/30 px-1.5 font-mono text-[10px]">{batchSlots.length}</span>
                )}
              </button>
              <button
                type="button"
                aria-expanded={openSections.provenance}
                data-gg-chip="provenance"
                onClick={() => toggleSection('provenance')}
                className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                  openSections.provenance
                    ? 'border-indigo-400/70 bg-indigo-500/20 text-indigo-100'
                    : 'border-slate-700 bg-slate-800/80 text-slate-300 hover:bg-slate-700/80'
                }`}
              >
                <span>Provenance</span>
                {visible?.saved && <span className="h-1.5 w-1.5 rounded-full bg-cyan-400" aria-hidden="true" />}
              </button>
            </div>

            {openSections.provenance && (
              <section
                aria-label="Provenance and saved configurations"
                data-gg-section="provenance"
                className="space-y-3 rounded-xl border border-slate-700/80 bg-slate-900/55 p-3"
              >
                <details onToggle={e => setPresetsOpen(e.currentTarget.open)} className={ggDetails}>
                  <summary className={ggSummary}>User-defined standards / saved configurations</summary>
                  <div className="mt-2 space-y-2">
                    <p className="text-[11px] text-slate-400">
                      A named configuration retains this versioned request, exact slots, enzyme and scientific settings. Loading is explicit; it does not run science or apply a shipped standard.
                    </p>
                    <Text
                      label="Configuration name"
                      value={name}
                      onChange={v => {
                        generation.current++;
                        setName(v);
                      }}
                    />
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        className={ggBtnPrimary}
                        onClick={async () => {
                          try {
                            const { data } = await createUserTemplate({
                              name,
                              description,
                              icon: 'bookmark',
                              color: '#6B7280',
                              base_template_id: null,
                              model_id: null,
                              mode: 'golden_gate_design',
                              params: structuredClone(configuration),
                            });
                            const read = (await fetchUserTemplate(data.id)).data;
                            if (JSON.stringify(read.params) !== JSON.stringify(configuration)) {
                              throw new Error('Saved configuration differs; inspect retained settings.');
                            }
                            void qc.invalidateQueries({ queryKey: ['user-templates', 'golden_gate_design'] });
                            setMessage(`Saved configuration ${read.name}`);
                          } catch (e) {
                            setMessage(String(e));
                          }
                        }}
                      >
                        Save named configuration
                      </button>
                      {presets.data?.map(p => (
                        <button
                          type="button"
                          key={p.id}
                          className={ggBtnSm}
                          onClick={async () => {
                            try {
                              const { data } = await fetchUserTemplate(p.id);
                              if (data.mode !== 'golden_gate_design') throw new Error('Unsupported configuration mode');
                              if (data.params.schema_version === 'bms.golden-gate-batch.v1') {
                                const batch = structuredClone(data.params) as BatchRequest;
                                setBatchSlots(batch.slots);
                                setBatchScope(batch.scope);
                                edit(batch.base);
                              } else if (data.params.schema_version === 'bms.golden-gate-design.v1') {
                                setBatchSlots([]);
                                edit(structuredClone(data.params) as WorkflowRequest);
                              } else {
                                throw new Error('Unsupported configuration version');
                              }
                            } catch (e) {
                              setMessage(String(e));
                            }
                          }}
                        >
                          Load configuration {p.name}
                        </button>
                      ))}
                    </div>
                  </div>
                </details>

                <div className="space-y-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <button type="button" className={ggBtn} onClick={() => setShelf(!shelf)}>
                      Saved Golden Gate workups
                      {workups.data ? ` (${workups.data.pages.flat().length} assembly records loaded)` : ' (not loaded)'}
                    </button>
                    {shelf && (
                      <button type="button" className={ggBtnSm} onClick={() => void workups.refetch()}>
                        Refresh workups
                      </button>
                    )}
                  </div>
                  {shelf && (
                    <div className="space-y-1.5 rounded-lg border border-slate-800 bg-slate-950/60 p-2.5">
                      {workups.data?.pages.flat().map(w => (
                        <div key={w.id} className="flex flex-wrap items-center justify-between gap-2 text-xs">
                          <span className="text-slate-200">
                            {w.name} · <span className="text-slate-400">{w.engine}</span>
                          </span>
                          <button type="button" className={ggBtnSm} onClick={() => void open(w.id)}>
                            Open {w.name}
                          </button>
                        </div>
                      ))}
                      {workups.hasNextPage && (
                        <button type="button" className={ggBtnSm} onClick={() => void workups.fetchNextPage()}>
                          Load more workups
                        </button>
                      )}
                      {workups.error && <p className="text-xs text-rose-300">{String(workups.error)}</p>}
                    </div>
                  )}
                </div>

                <label className="block space-y-1 text-xs font-medium text-slate-300">
                  <span>Import frozen workflow.json</span>
                  <input
                    aria-label="Import frozen workflow.json"
                    type="file"
                    accept=".json,application/json"
                    className="block w-full rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-200 file:mr-2.5 file:rounded file:border-0 file:bg-slate-800 file:px-2.5 file:py-1 file:text-xs file:font-medium file:text-slate-200 hover:file:bg-slate-700"
                    onChange={async e => {
                      const file = e.target.files?.[0];
                      if (!file) return;
                      const g = ++generation.current;
                      active.current?.abort();
                      try {
                        const document = JSON.parse(await file.text());
                        const { data } = await importGoldenGateDesign(document);
                        if (g === generation.current) receive(data);
                      } catch (error) {
                        if (g === generation.current) setMessage(String(error));
                      }
                    }}
                  />
                </label>

                {result && (
                  <details className={ggDetails}>
                    <summary className={ggSummary}>Compare externally (copy only)</summary>
                    <div className="mt-2 space-y-1.5">
                      <p className="text-[11px] text-slate-400">No sequence is uploaded. Empirical reference is not yield.</p>
                      <textarea
                        readOnly
                        aria-label="External comparison"
                        rows={3}
                        className="w-full rounded border border-slate-700 bg-slate-950 p-2 font-mono text-[11px] text-slate-200"
                        value={
                          candidate
                            ? candidate.design.solutions.flatMap(s => s.junctions.map(j => j.overhang_sequence ?? '')).join(' ')
                            : JSON.stringify(result.evaluation ?? result.search_result)
                        }
                      />
                    </div>
                  </details>
                )}

                <p className="text-[11px] text-slate-400">
                  Repeated stages use saved immutable product revisions. Named configurations retain exact user settings and any authored batch slots; loading never executes science.
                </p>
              </section>
            )}

            {openSections.batch && draft.task === 'assemble_parts' && (
              <section
                aria-label="Combinatorial batch assembly"
                data-gg-section="batch"
                className="rounded-xl border border-slate-700/80 bg-slate-900/55 p-3"
              >
                <GoldenGateBatchPanel
                  base={draft}
                  slots={batchSlots}
                  scope={batchScope}
                  onSlots={setBatchSlots}
                  onScope={setBatchScope}
                  onEdit={edit}
                  onResult={r => {
                    active.current?.abort();
                    generation.current++;
                    setBusy(false);
                    receive(r);
                  }}
                />
              </section>
            )}

            {openSections.reaction && (
              <section
                aria-label="Reaction worksheet disclosure"
                data-gg-section="reaction"
                className="space-y-2 rounded-xl border border-slate-700/80 bg-slate-900/55 p-3"
              >
                {reaction ? (
                  <GoldenGateReactionResults result={reaction} />
                ) : (
                  <p className="text-xs text-slate-400">
                    No reaction worksheet computed yet. Enable “Optional reaction worksheet” in the workflow controls above and run the Golden Gate task to calculate pipetting volumes.
                  </p>
                )}
              </section>
            )}
          </div>
        </div>

        {/* RIGHT COLUMN: Live Pryor 2020 Matrix, 4-KPI Summary Strip, Styled Primer Cards & Retention */}
        <div className="min-w-0 space-y-4">
          {!result && (
            <>
              <GoldenGateKpiStrip
                productBp={null}
                productTopology={draft.task === 'assemble_parts' ? draft.target.topology : null}
                primerCount={null}
                primerHint={activeEnzymeId || 'Select enzyme'}
                fSet={null}
                fSetHint={draft.fidelity.dataset_id ?? 'Unscored'}
                residualSites={null}
                enzymeName={activeEnzymeId}
                statusHint={busy ? 'Running backend design…' : 'Ready to run'}
              />
              <div className={ggCard}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-300">
                      Pryor 2020 Empirical Ligation Matrix
                    </h4>
                    <p className="mt-0.5 text-[11px] text-slate-400">
                      Live empirical ligation counts, 4-KPI summary, and primer thermodynamics populate after running the task.
                    </p>
                  </div>
                  <span className="rounded-full border border-slate-700 bg-slate-950 px-2.5 py-0.5 font-mono text-[10px] text-cyan-200">
                    {draft.fidelity.dataset_id ?? 'Unscored'}
                  </span>
                </div>
                <div className="rounded-lg border border-dashed border-slate-700/80 bg-slate-950/50 px-3.5 py-5 text-center text-xs text-slate-400">
                  Configure your Type IIS enzyme and parts on the left, then click{' '}
                  <strong className="text-slate-200">Run Golden Gate task</strong> to compute physical junctions, Pryor 2020 empirical fidelity, and amplification primers.
                </div>
              </div>
            </>
          )}

          {result && (
            <>
              {result.diagnostics.length > 0 && (
                <ul className="list-disc space-y-1 rounded-xl border border-amber-500/40 bg-amber-500/10 py-2.5 pr-3 pl-7 text-xs text-amber-100">
                  {result.diagnostics.map((d, i) => (
                    <li key={i}>{d}</li>
                  ))}
                </ul>
              )}

              {result.solutions.length > 0 && (
                <div className="rounded-xl border border-slate-700/80 bg-slate-900/65 px-3.5 py-2">
                  <Choice
                    label="Selected workflow candidate"
                    value={selected ?? ''}
                    values={result.solutions.map(s => s.id)}
                    onChange={v => {
                      generation.current++;
                      selectedRef.current = v;
                      setSelected(v);
                      setMessage('');
                    }}
                  />
                </div>
              )}

              {!candidate && evalResult && (
                <GoldenGateKpiStrip
                  productBp={null}
                  productTopology="Overhang evaluation"
                  primerCount={null}
                  primerHint={`${evalResult.junctions.length} junction(s)`}
                  fSet={evalResult.status === 'available' ? evalResult.f_set : null}
                  fSetHint={evalResult.dataset_id ?? 'Unscored'}
                  residualSites={null}
                  enzymeName={evalResult.dataset?.restriction_enzyme_variant ?? activeEnzymeId}
                  statusHint={evalResult.status}
                />
              )}

              {evalResult && <GoldenGateFidelityResults result={evalResult} />}

              {result.search_result && (
                <GoldenGateSearchResults
                  result={result.search_result as unknown as SearchResult}
                  selectedIndex={null}
                  onSelect={(_i, s) => {
                    if (draft.task === 'optimize_overhangs') {
                      edit({
                        ...initialWorkflow('evaluate_overhangs', core),
                        task: 'evaluate_overhangs',
                        fidelity: draft.fidelity,
                        junctions: s.junctions,
                        inventory: [],
                        inventory_complete: false,
                      });
                    }
                  }}
                />
              )}

              {candidate && (
                <GoldenGateDesignResults
                  result={candidate.design}
                  selectedSolutionId={candidate.design.selected_solution_id}
                  onSelect={() => {}}
                  fidelity={candidate.fidelity as unknown as FidelityResult}
                  onLoadProduct={load}
                  renderSequence={p => (
                    <SequenceViewer sequenceData={workflowProduct(p, candidate.design, name)} visibility={DEFAULT_VISIBILITY} />
                  )}
                />
              )}

              {result.edits.map(e => (
                <GoldenGateDomesticationResults
                  key={e.source_id}
                  result={e.proposal}
                  onAccept={
                    !visible?.frozen && draft.task === 'assemble_parts'
                      ? proposal =>
                          edit({
                            ...draft,
                            domestication: draft.domestication.map(x =>
                              x.source_id === e.source_id ? { ...x, accepted_sequence: proposal.proposed_sequence } : x,
                            ),
                          })
                      : undefined
                  }
                />
              ))}

              <div className={ggCard}>
                <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
                  Save &amp; Export Immutable Workup
                </h4>
                <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
                  <Text
                    label="Workup name"
                    value={name}
                    onChange={v => {
                      generation.current++;
                      setName(v);
                    }}
                  />
                  <Text
                    label="Workup description"
                    value={description}
                    onChange={v => {
                      generation.current++;
                      setDescription(v);
                    }}
                  />
                </div>
                <div className="flex flex-wrap items-center gap-2 pt-1">
                  {candidate && (
                    <button type="button" className={ggBtnPrimary} onClick={() => void save()}>
                      Save fixed selected candidate
                    </button>
                  )}
                  <button type="button" className={ggBtn} onClick={() => void download()}>
                    Export frozen workup ZIP
                  </button>
                  {visible?.saved && (
                    <button
                      type="button"
                      className={ggBtn}
                      onClick={() => {
                        const id = visible.saved!.operation_id;
                        const g = ++generation.current;
                        void readGoldenGateDesign(id)
                          .then(({ data }) => {
                            if (g === generation.current) receive(data.result, data);
                          })
                          .catch(e => {
                            if (g === generation.current) setMessage(String(e));
                          });
                      }}
                    >
                      Reopen retained workup
                    </button>
                  )}
                </div>
              </div>
            </>
          )}

          {visible?.saved && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-emerald-500/40 bg-emerald-500/10 p-3">
              <span className="text-xs text-emerald-100">
                Immutable Revision Receipt Ready · next-stage cloning chains directly from saved product revision.
              </span>
              <button
                type="button"
                className={ggBtnCyan}
                onClick={() => {
                  const saved = visible.saved!;
                  const request = initialWorkflow('assemble_parts', {
                    ...core,
                    sources: [
                      {
                        id: 'previous-stage-product',
                        source: { kind: 'molecular_revision', revision_id: saved.product_revision_id },
                      },
                    ],
                    enzyme: candidate?.fixed_request.enzyme ?? core.enzyme,
                    primer_settings: candidate?.fixed_request.primer_settings ?? core.primer_settings,
                  });
                  edit(request);
                  setBatchSlots([]);
                  setReceipt(null);
                  setMessage(
                    'Next stage uses the saved immutable product revision. Select its preparation and this stage’s enzyme/settings independently; the previous stage is unchanged.',
                  );
                }}
              >
                Start next stage from saved immutable product
              </button>
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
