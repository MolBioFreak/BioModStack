import type { ReactNode } from 'react';
import type { DomesticationResult, SearchResult } from '../../../../lib/goldenGateDesign';
import type { WorkflowCandidate, WorkflowRequest, WorkflowResult } from '../../../../lib/goldenGateWorkflowTypes';
import { ggBtnAmber, ggCard } from './Fields';
import { findTypeIisRecognitionSite, shortEnzymeName } from './GoldenGateEnzymeCards';

const STAIR_COLORS = [
  { badge: 'bg-blue-400 text-slate-950', bar: 'bg-blue-400' },
  { badge: 'bg-amber-400 text-slate-950', bar: 'bg-amber-400' },
  { badge: 'bg-emerald-400 text-slate-950', bar: 'bg-emerald-400' },
  { badge: 'bg-violet-400 text-slate-950', bar: 'bg-violet-400' },
  { badge: 'bg-cyan-400 text-slate-950', bar: 'bg-cyan-400' },
  { badge: 'bg-rose-400 text-slate-950', bar: 'bg-rose-400' },
] as const;

const RC_MAP: Record<string, string> = {
  A: 'T',
  T: 'A',
  C: 'G',
  G: 'C',
  U: 'A',
  R: 'Y',
  Y: 'R',
  S: 'S',
  W: 'W',
  K: 'M',
  M: 'K',
  B: 'V',
  V: 'B',
  D: 'H',
  H: 'D',
  N: 'N',
};

function reverseComplement(seq: string): string {
  let out = '';
  for (let i = seq.length - 1; i >= 0; i -= 1) {
    out += RC_MAP[seq[i]] ?? 'N';
  }
  return out;
}

/** Exact motif scan (forward + reverse complement) on an inline DNA string. Advisory only. */
export function findInternalSitePositions(sequence: string, recognitionSite: string): number[] {
  const dna = sequence.toUpperCase().replace(/[^A-Z]/g, '');
  const site = recognitionSite.toUpperCase().replace(/[^A-Z]/g, '');
  if (!dna || !site || dna.length < site.length) return [];
  const rc = reverseComplement(site);
  const positions: number[] = [];
  for (let i = 0; i <= dna.length - site.length; i += 1) {
    const sub = dna.slice(i, i + site.length);
    if (sub === site || (rc !== site && sub === rc)) {
      positions.push(i);
    }
  }
  return positions;
}

export interface GoldenGateStairPart {
  id: string;
  name: string;
  lengthBp: number | null;
  subtitle: string;
  leftOverhang?: string | null;
  rightOverhang?: string | null;
  internalSiteCount: number | null;
  sitePositions?: number[];
  sourceId?: string;
}

export interface GoldenGateDomesticationSummary {
  totalInternalSites: number;
  affectedPartNames: string[];
  proposals?: DomesticationResult[];
  acceptedCount?: number;
  queuedCount?: number;
  onQueueDomestication?: () => void;
  actionLabel?: string;
}

export interface GoldenGatePartsStairsProps {
  parts: GoldenGateStairPart[];
  topology?: 'circular' | 'linear';
  enzymeName?: string | null;
  domestication?: GoldenGateDomesticationSummary | null;
  headerActions?: ReactNode;
  emptyMessage?: string;
}

function sliceRegion(
  sequence: string,
  region: { start: number; end: number; wraps_origin: boolean },
): string {
  if (!sequence) return '';
  if (!Number.isInteger(region.start) || !Number.isInteger(region.end)) return sequence;
  if (region.start < 0 || region.end < 0 || region.start >= sequence.length || region.end > sequence.length) {
    return sequence;
  }
  if (region.wraps_origin) {
    return sequence.slice(region.start) + sequence.slice(0, region.end);
  }
  if (region.end > region.start) {
    return sequence.slice(region.start, region.end);
  }
  return sequence;
}

/** Build ordered visual stair parts from the live Golden Gate workflow state and any computed result. */
export function buildWorkflowStairParts(
  draft: WorkflowRequest,
  candidate: WorkflowCandidate | undefined,
  result: WorkflowResult | undefined,
): {
  parts: GoldenGateStairPart[];
  topology: 'circular' | 'linear';
  enzymeName: string | null;
  domestication: GoldenGateDomesticationSummary | null;
} {
  const enzymeId =
    candidate?.design.enzyme.enzyme_id ||
    (draft.task === 'assemble_parts' || draft.task === 'split_target' ? draft.enzyme.enzyme_id : '') ||
    null;
  const enzymeLabel = shortEnzymeName(enzymeId) || enzymeId;
  const recognitionSite =
    candidate?.design.geometry.site || findTypeIisRecognitionSite(enzymeId);

  const selectedSolution = candidate?.design.solutions.find(
    s => s.id === candidate.design.selected_solution_id,
  );

  if (draft.task === 'assemble_parts') {
    const parts: GoldenGateStairPart[] = draft.parts.map((part, idx) => {
      const sourceEntry = draft.sources.find(s => s.id === part.source_id);
      const inlineSource = sourceEntry?.source.kind === 'inline' ? sourceEntry.source : null;
      const digest = candidate?.design.digests.find(d => d.part_id === part.id);
      const retainedFrag =
        digest && digest.retained_fragment_index !== null
          ? digest.fragments[digest.retained_fragment_index]
          : digest?.fragments[0];
      const prep = part.preparation;
      const orientSymbol = part.orientation === 'reverse' ? '−' : '+';
      const prepLabel =
        prep.kind === 'pcr'
          ? 'PCR + Flanks'
          : prep.kind === 'synthesis'
            ? 'Synthesis'
            : prep.kind === 'donor'
              ? 'Donor Digest'
              : 'Prepared';

      let lengthBp: number | null = retainedFrag?.reference_span_bp ?? null;
      let payloadSeq = '';
      if (inlineSource) {
        if (prep.kind === 'pcr' || prep.kind === 'synthesis') {
          payloadSeq = sliceRegion(inlineSource.sequence, prep.region);
          if (lengthBp === null) lengthBp = payloadSeq.length || inlineSource.sequence.length;
        } else {
          payloadSeq = inlineSource.sequence;
          if (lengthBp === null) lengthBp = inlineSource.sequence.length;
        }
      }

      const leftOverhang =
        retainedFrag?.left_end.overhang_sequence_5to3 ||
        (prep.kind === 'pcr' || prep.kind === 'synthesis'
          ? prep.left.fusion || null
          : prep.kind === 'prepared'
            ? prep.left_end.overhang || null
            : selectedSolution?.junctions[
                (idx - 1 + draft.parts.length) % Math.max(1, draft.parts.length)
              ]?.overhang_sequence || null);

      const rightOverhang =
        retainedFrag?.right_end.overhang_sequence_5to3 ||
        (prep.kind === 'pcr' || prep.kind === 'synthesis'
          ? prep.right.fusion || null
          : prep.kind === 'prepared'
            ? prep.right_end.overhang || null
            : selectedSolution?.junctions[idx]?.overhang_sequence || null);

      let internalSiteCount: number | null = null;
      let sitePositions: number[] = [];
      const screen = candidate?.design.source_screens.find(
        s => s.source_material_id === `source:${part.source_id}`,
      );
      if (screen && (prep.kind === 'pcr' || prep.kind === 'synthesis')) {
        const reg = prep.region;
        const internalOcc = screen.occurrences.filter(o => {
          if (reg.end <= reg.start && !reg.wraps_origin) return true;
          if (reg.wraps_origin) return o.site_start >= reg.start || o.site_end_unwrapped <= reg.end;
          return o.site_start >= reg.start && o.site_end_unwrapped <= reg.end;
        });
        internalSiteCount = internalOcc.length;
        sitePositions = internalOcc.map(o => o.site_start);
      } else if (screen && prep.kind === 'donor') {
        // For donor vectors, flanking sites are expected; report residual sites inside retained fragment if digest available.
        if (retainedFrag && recognitionSite) {
          sitePositions = findInternalSitePositions(retainedFrag.top_strand_sequence, recognitionSite);
          internalSiteCount = sitePositions.length;
        } else {
          internalSiteCount = Math.max(0, screen.occurrences.length - 2);
        }
      } else if (inlineSource && recognitionSite) {
        const scanSeq = payloadSeq || inlineSource.sequence;
        sitePositions = findInternalSitePositions(scanSeq, recognitionSite);
        internalSiteCount =
          prep.kind === 'donor' ? Math.max(0, sitePositions.length - 2) : sitePositions.length;
      }

      return {
        id: part.id,
        name: part.name || part.id,
        lengthBp,
        subtitle: `${lengthBp != null ? `${lengthBp.toLocaleString()} bp` : 'Rev length'} · ${prepLabel} · ${orientSymbol}`,
        leftOverhang,
        rightOverhang,
        internalSiteCount,
        sitePositions,
        sourceId: part.source_id,
      };
    });

    const affected = parts.filter(p => (p.internalSiteCount ?? 0) > 0);
    const totalInternalSites = affected.reduce((sum, p) => sum + (p.internalSiteCount ?? 0), 0);
    const proposals = result?.edits.map(e => e.proposal) ?? [];
    const acceptedCount = draft.domestication.filter(d => Boolean(d.accepted_sequence)).length;
    const queuedCount = draft.domestication.filter(d => d.settings.enabled).length;

    return {
      parts,
      topology: draft.target.topology,
      enzymeName: enzymeLabel,
      domestication:
        totalInternalSites > 0 || proposals.length > 0 || acceptedCount > 0
          ? {
              totalInternalSites,
              affectedPartNames: affected.map(p => p.name),
              proposals,
              acceptedCount,
              queuedCount,
            }
          : null,
    };
  }

  if (draft.task === 'split_target') {
    const topology =
      draft.target.source.kind === 'inline' ? draft.target.source.topology : 'linear';
    const targetSeq = draft.target.source.kind === 'inline' ? draft.target.source.sequence : '';
    const searchResult = result?.search_result as unknown as SearchResult | null | undefined;
    const bestSearch = searchResult?.solutions?.[0];

    let parts: GoldenGateStairPart[] = [];
    if (candidate?.design.digests.length) {
      parts = candidate.design.digests.map((d, idx) => {
        const frag =
          d.retained_fragment_index !== null
            ? d.fragments[d.retained_fragment_index]
            : d.fragments[0];
        const seq = frag?.top_strand_sequence ?? '';
        const sitePositions = recognitionSite ? findInternalSitePositions(seq, recognitionSite) : [];
        return {
          id: d.part_id,
          name: d.part_id,
          lengthBp: frag?.reference_span_bp ?? (seq.length || null),
          subtitle: `${(frag?.reference_span_bp ?? seq.length).toLocaleString()} bp · ${draft.preparation.kind === 'pcr' ? 'PCR + Flanks' : 'Synthesis'} · +`,
          leftOverhang:
            frag?.left_end.overhang_sequence_5to3 ||
            selectedSolution?.junctions[idx]?.overhang_sequence ||
            null,
          rightOverhang: frag?.right_end.overhang_sequence_5to3 || null,
          internalSiteCount: recognitionSite ? sitePositions.length : null,
          sitePositions,
        };
      });
    } else if (bestSearch?.cuts?.length) {
      const cuts = bestSearch.cuts;
      const fragLens = bestSearch.fragment_lengths ?? [];
      parts = cuts.map((cut, idx) => {
        const len = fragLens[idx] ?? null;
        return {
          id: `split-${idx + 1}`,
          name: `Fragment ${idx + 1}`,
          lengthBp: len,
          subtitle: `${len != null ? `${len.toLocaleString()} bp` : 'Planned'} · Cut @ ${cut.position}`,
          leftOverhang: cut.sequence,
          rightOverhang: cuts[(idx + 1) % cuts.length]?.sequence ?? null,
          internalSiteCount: null,
        };
      });
    } else if (draft.windows.length > 0) {
      const pieceCount = draft.windows.length + (topology === 'circular' ? 0 : 1);
      const totalLen = targetSeq.length;
      const approxLen = totalLen > 0 ? Math.round(totalLen / pieceCount) : null;
      parts = Array.from({ length: pieceCount }, (_, idx) => {
        const win = draft.windows[idx];
        const fixedOh = draft.fixed_overhangs[idx] || null;
        const winLabel = win ? `Window ${win.start}–${win.end}` : 'Terminal piece';
        return {
          id: `part-${idx + 1}`,
          name: `Part ${idx + 1}`,
          lengthBp: approxLen,
          subtitle: `${approxLen != null ? `~${approxLen.toLocaleString()} bp` : 'Pending split'} · ${winLabel}`,
          leftOverhang: fixedOh,
          internalSiteCount: null,
        };
      });
    } else if (targetSeq) {
      const sitePositions = recognitionSite ? findInternalSitePositions(targetSeq, recognitionSite) : [];
      parts = [
        {
          id: draft.target.id || 'target',
          name: draft.target.id || 'Split target',
          lengthBp: targetSeq.length,
          subtitle: `${targetSeq.length.toLocaleString()} bp · Full target (${topology})`,
          internalSiteCount: recognitionSite ? sitePositions.length : null,
          sitePositions,
        },
      ];
    }

    const affected = parts.filter(p => (p.internalSiteCount ?? 0) > 0);
    const totalInternalSites = affected.reduce((sum, p) => sum + (p.internalSiteCount ?? 0), 0);
    return {
      parts,
      topology,
      enzymeName: enzymeLabel,
      domestication:
        totalInternalSites > 0
          ? {
              totalInternalSites,
              affectedPartNames: affected.map(p => p.name),
            }
          : null,
    };
  }

  return {
    parts: [],
    topology: 'circular',
    enzymeName: enzymeLabel,
    domestication: null,
  };
}

export function GoldenGatePartsStairs({
  parts,
  topology = 'circular',
  enzymeName,
  domestication,
  headerActions,
  emptyMessage = 'No parts configured yet. Add ordered parts below to preview proportional stairs, overhang junctions, and internal Type IIS site checks.',
}: GoldenGatePartsStairsProps) {
  const shortEnzyme = shortEnzymeName(enzymeName) || enzymeName || 'site';

  const rawWeights = parts.map(p => Math.max(1, p.lengthBp ?? 100));
  const rawTotal = rawWeights.reduce((sum, w) => sum + w, 0) || 1;
  const minShare = parts.length > 0 ? Math.min(8, 100 / parts.length) : 0;
  const floored = rawWeights.map(w => Math.max(minShare, (w / rawTotal) * 100));
  const flooredSum = floored.reduce((sum, w) => sum + w, 0) || 100;
  const widths = floored.map(w => (w / flooredSum) * 100);

  let cumulative = 0;
  const offsets = widths.map(w => {
    const start = cumulative;
    cumulative += w;
    return start;
  });

  const totalBp = parts.reduce((sum, p) => sum + (p.lengthBp ?? 0), 0);

  return (
    <section
      aria-label="Ordered parts and visual stairs"
      data-gg-parts-stairs="true"
      className={ggCard}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
            Ordered Parts &amp; Visual Stairs ({parts.length} {parts.length === 1 ? 'Part' : 'Parts'} ·{' '}
            {topology})
          </h4>
          {totalBp > 0 && (
            <span className="rounded-full border border-slate-700 bg-slate-950/80 px-2 py-0.5 font-mono text-[10px] text-slate-300">
              {totalBp.toLocaleString()} bp
            </span>
          )}
        </div>
        {headerActions && <div className="flex flex-wrap items-center gap-2">{headerActions}</div>}
      </div>

      {parts.length === 0 ? (
        <div className="rounded-lg border border-dashed border-slate-700/80 bg-slate-950/40 px-3 py-4 text-xs text-slate-400">
          {emptyMessage}
        </div>
      ) : (
        <div className="space-y-2">
          {parts.map((part, idx) => {
            const palette = STAIR_COLORS[idx % STAIR_COLORS.length];
            const ohPrimary = part.leftOverhang || part.rightOverhang || null;
            const ohTitle =
              part.leftOverhang || part.rightOverhang
                ? `5' overhang: ${part.leftOverhang ?? '—'} · 3' overhang: ${part.rightOverhang ?? '—'}`
                : 'No overhang assigned yet';
            const siteCount = part.internalSiteCount;
            const hasSites = siteCount !== null && siteCount > 0;
            const cleanSites = siteCount === 0;

            return (
              <div
                key={part.id}
                data-gg-stair-row={part.id}
                className="grid grid-cols-1 gap-2 rounded-lg border border-slate-700/80 bg-slate-950/75 px-2.5 py-2 @lg:grid-cols-[24px_minmax(130px,175px)_minmax(0,1fr)_auto_auto] @lg:items-center"
              >
                <div className="flex items-center gap-2 @lg:contents">
                  <span
                    className={`inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-xs font-bold ${palette.badge}`}
                  >
                    {idx + 1}
                  </span>
                  <div className="min-w-0">
                    <div className="truncate text-xs font-semibold text-slate-100" title={part.name}>
                      {part.name}
                    </div>
                    <div className="truncate text-[11px] text-slate-400" title={part.subtitle}>
                      {part.subtitle}
                    </div>
                  </div>
                </div>

                <div
                  className="relative h-4 w-full overflow-hidden rounded bg-slate-800/90"
                  title={`${part.name}: ${part.lengthBp != null ? `${part.lengthBp.toLocaleString()} bp` : 'length pending'}`}
                >
                  <div
                    data-gg-stair-bar="true"
                    className={`absolute top-0 bottom-0 rounded ${palette.bar}`}
                    style={{
                      left: `${offsets[idx].toFixed(2)}%`,
                      width: `${widths[idx].toFixed(2)}%`,
                    }}
                  />
                </div>

                <div className="flex items-center justify-between gap-2 @lg:contents">
                  <span
                    data-gg-stair-overhang="true"
                    title={ohTitle}
                    className={`inline-flex min-w-[58px] items-center justify-center rounded-md border px-2 py-0.5 font-mono text-[11px] font-bold ${
                      ohPrimary
                        ? 'border-cyan-500/45 bg-cyan-500/15 text-cyan-200'
                        : 'border-slate-700/80 bg-slate-900/80 text-slate-500'
                    }`}
                  >
                    {ohPrimary ?? '—'}
                  </span>

                  <span
                    data-gg-stair-sites={siteCount === null ? 'unknown' : String(siteCount)}
                    title={
                      part.sitePositions?.length
                        ? `Internal ${shortEnzyme} site position(s): ${part.sitePositions.join(', ')}`
                        : cleanSites
                          ? `No internal ${shortEnzyme} sites detected`
                          : 'Internal sites not screened yet'
                    }
                    className={`inline-flex min-w-[74px] items-center justify-end rounded-md border px-2 py-0.5 text-[11px] font-semibold ${
                      hasSites
                        ? 'border-amber-400/55 bg-amber-500/15 text-amber-200'
                        : cleanSites
                          ? 'border-emerald-500/35 bg-emerald-500/10 text-emerald-300'
                          : 'border-slate-700/80 bg-slate-900/70 text-slate-400'
                    }`}
                  >
                    {hasSites
                      ? `${siteCount} ${shortEnzyme}!`
                      : cleanSites
                        ? '0 sites'
                        : 'Unscreened'}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {domestication && (
        <div
          data-gg-domestication-banner="true"
          className={`flex flex-wrap items-center justify-between gap-3 rounded-lg border px-3 py-2.5 text-xs ${
            domestication.totalInternalSites === 0 && (domestication.acceptedCount ?? 0) > 0
              ? 'border-emerald-500/45 bg-emerald-500/10 text-emerald-100'
              : 'border-amber-500/50 bg-amber-500/10 text-amber-100'
          }`}
        >
          <div className="min-w-0 flex-1 leading-relaxed">
            {domestication.totalInternalSites > 0 ? (
              <>
                <strong className="font-semibold text-amber-200">
                  DNA Chisel Domestication Ready:
                </strong>{' '}
                {domestication.totalInternalSites} internal {shortEnzyme}{' '}
                {domestication.totalInternalSites === 1 ? 'site' : 'sites'} in{' '}
                {domestication.affectedPartNames.join(', ') || 'configured parts'}.
                {domestication.proposals?.some(p => p.status === 'proposal')
                  ? ` Proposal computed (${domestication.proposals
                      .filter(p => p.status === 'proposal')
                      .reduce((n, p) => n + p.edits.length, 0)} minimal substitution(s)); inspect and accept explicitly.`
                  : ' Explicit domestication proposes minimal silent substitutions preserving CDS translation.'}
              </>
            ) : (
              <>
                <strong className="font-semibold text-emerald-200">
                  DNA Chisel Domestication Applied:
                </strong>{' '}
                {domestication.acceptedCount} derived domesticated source sequence
                {domestication.acceptedCount === 1 ? '' : 's'} active with zero internal{' '}
                {shortEnzyme} sites detected.
              </>
            )}
          </div>
          {domestication.onQueueDomestication && domestication.totalInternalSites > 0 && (
            <button
              type="button"
              className={ggBtnAmber}
              onClick={domestication.onQueueDomestication}
            >
              {domestication.actionLabel ??
                ((domestication.queuedCount ?? 0) > 0
                  ? 'Domestication Queued'
                  : 'Queue Domestication')}
            </button>
          )}
        </div>
      )}
    </section>
  );
}
