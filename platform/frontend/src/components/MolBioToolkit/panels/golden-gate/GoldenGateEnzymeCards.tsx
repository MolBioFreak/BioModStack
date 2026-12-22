import type { DatasetChoice, EnzymeBinding } from '../../../../lib/goldenGateDesign';
import { ggCard, ggSelect } from './Fields';

export interface TypeIisEnzymeCardSpec {
  key: string;
  preferredIds: readonly string[];
  fallbackLabel: string;
  aliasHint: string;
  site: string;
  motif: string;
  overhangLength: 3 | 4;
  datasetMatchTokens: readonly string[];
  optionalIfAbsent?: boolean;
}

export const TOP_TYPE_IIS_ENZYMES: readonly TypeIisEnzymeCardSpec[] = [
  {
    key: 'bsai',
    preferredIds: ['BsaI-HFv2', 'BsaI'],
    fallbackLabel: 'BsaI',
    aliasHint: 'BsaI-HFv2',
    site: 'GGTCTC',
    motif: 'GGTCTC (1/5)',
    overhangLength: 4,
    datasetMatchTokens: ['s001', 'bsai'],
  },
  {
    key: 'bsmbi',
    preferredIds: ['BsmBI-v2', 'BsmBI'],
    fallbackLabel: 'BsmBI',
    aliasHint: 'BsmBI-v2',
    site: 'CGTCTC',
    motif: 'CGTCTC (1/5)',
    overhangLength: 4,
    datasetMatchTokens: ['s002', 'bsmbi'],
  },
  {
    key: 'bbsi',
    preferredIds: ['BbsI-HF', 'BbsI'],
    fallbackLabel: 'BbsI',
    aliasHint: 'BbsI-HF',
    site: 'GAAGAC',
    motif: 'GAAGAC (2/6)',
    overhangLength: 4,
    datasetMatchTokens: ['s004', 'bbsi'],
  },
  {
    key: 'esp3i',
    preferredIds: ['Esp3I'],
    fallbackLabel: 'Esp3I',
    aliasHint: 'Esp3I',
    site: 'CGTCTC',
    motif: 'CGTCTC (1/5)',
    overhangLength: 4,
    datasetMatchTokens: ['s003', 'esp3i'],
    optionalIfAbsent: true,
  },
  {
    key: 'sapi',
    preferredIds: ['SapI'],
    fallbackLabel: 'SapI',
    aliasHint: 'SapI',
    site: 'GCTCTTC',
    motif: 'GCTCTTC (1/4)',
    overhangLength: 3,
    datasetMatchTokens: ['s005', 'sapi'],
  },
] as const;

export function findTypeIisSpec(enzymeId: string | null | undefined): TypeIisEnzymeCardSpec | null {
  if (!enzymeId) return null;
  const normalized = enzymeId.trim().toLowerCase();
  if (!normalized) return null;
  return (
    TOP_TYPE_IIS_ENZYMES.find(
      spec =>
        spec.preferredIds.some(id => id.toLowerCase() === normalized) ||
        normalized.startsWith(spec.fallbackLabel.toLowerCase()),
    ) ?? null
  );
}

export function findTypeIisRecognitionSite(enzymeId: string | null | undefined): string | null {
  return findTypeIisSpec(enzymeId)?.site ?? null;
}

export function shortEnzymeName(enzymeId: string | null | undefined): string {
  if (!enzymeId) return '';
  const spec = findTypeIisSpec(enzymeId);
  return spec ? spec.fallbackLabel : enzymeId;
}

export function matchPryorDataset(
  spec: TypeIisEnzymeCardSpec,
  datasets: readonly DatasetChoice[],
): { dataset: DatasetChoice; shortBadge: string; thermalHint: string | null } | null {
  if (!datasets.length) return null;
  const matched = datasets.find(d => {
    const haystack = `${d.id} ${d.label} ${d.description}`.toLowerCase();
    return spec.datasetMatchTokens.some(token => haystack.includes(token));
  });
  if (!matched) return null;
  const tableMatch = matched.id.match(/s0*(\d+)/i);
  const tableLabel = tableMatch ? `Pryor S${tableMatch[1].padStart(3, '0')}` : matched.label;
  const tempMatch = matched.description.match(/(\d+)\s*°?c/i);
  const thermalHint = tempMatch ? `${tempMatch[1]}°C` : null;
  const shortBadge = thermalHint ? `${tableLabel} · ${thermalHint}` : tableLabel;
  return { dataset: matched, shortBadge, thermalHint };
}

export interface GoldenGateEnzymeCardsProps {
  selectedEnzyme: EnzymeBinding;
  enzymeChoices: EnzymeBinding[];
  datasets?: DatasetChoice[];
  onSelect: (binding: EnzymeBinding) => void;
  showCatalogSelect?: boolean;
  title?: string;
}

export function GoldenGateEnzymeCards({
  selectedEnzyme,
  enzymeChoices,
  datasets = [],
  onSelect,
  showCatalogSelect = true,
  title = 'Type IIS Enzyme & Empirical Dataset',
}: GoldenGateEnzymeCardsProps) {
  const cards = TOP_TYPE_IIS_ENZYMES.map(spec => {
    const matchedBinding = spec.preferredIds
      .map(candidateId =>
        enzymeChoices.find(choice => choice.enzyme_id.toLowerCase() === candidateId.toLowerCase()),
      )
      .find((binding): binding is EnzymeBinding => Boolean(binding));
    const pryor = matchPryorDataset(spec, datasets);
    return { spec, matchedBinding, pryor };
  }).filter(item => !item.spec.optionalIfAbsent || Boolean(item.matchedBinding));

  const gridCols =
    cards.length >= 5
      ? 'grid-cols-2 sm:grid-cols-3 @2xl:grid-cols-5'
      : 'grid-cols-2 sm:grid-cols-4';

  const hasPryorDatasets = datasets.length > 0;

  return (
    <div className={ggCard}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h4 className="text-[11px] font-semibold uppercase tracking-wider text-slate-400">
          {title}
        </h4>
        <div className="flex flex-wrap items-center gap-1.5">
          {hasPryorDatasets && (
            <span className="inline-flex items-center rounded-full border border-indigo-400/40 bg-indigo-500/15 px-2.5 py-0.5 text-[10px] font-semibold text-indigo-200">
              SHA-256 Verified Pryor 2020 Tables
            </span>
          )}
          {selectedEnzyme.enzyme_id && (
            <span className="inline-flex items-center rounded-full border border-cyan-500/40 bg-cyan-500/10 px-2 py-0.5 font-mono text-[10px] font-semibold text-cyan-200">
              {selectedEnzyme.enzyme_id}
            </span>
          )}
        </div>
      </div>

      <div
        role="group"
        aria-label="Quick Type IIS enzyme selection"
        data-gg-enzyme-cards="true"
        className={`grid gap-2 ${gridCols}`}
      >
        {cards.map(({ spec, matchedBinding, pryor }) => {
          const displayName = matchedBinding?.enzyme_id ?? spec.fallbackLabel;
          const isSelected = Boolean(
            selectedEnzyme.enzyme_id &&
              spec.preferredIds.some(
                candidateId => candidateId.toLowerCase() === selectedEnzyme.enzyme_id.toLowerCase(),
              ),
          );
          const showAlias = spec.aliasHint.toLowerCase() !== displayName.toLowerCase();
          return (
            <button
              key={spec.key}
              type="button"
              disabled={!matchedBinding}
              aria-pressed={isSelected}
              data-gg-enzyme-card={displayName}
              onClick={() => {
                if (matchedBinding) onSelect({ ...matchedBinding });
              }}
              title={
                matchedBinding
                  ? `Select ${displayName} (${spec.motif}, ${spec.overhangLength} nt overhang${pryor ? `, ${pryor.dataset.id}` : ''})`
                  : `${displayName} is not in the loaded enzyme catalog`
              }
              className={`flex min-w-0 flex-col items-start rounded-lg border px-2.5 py-2 text-left transition-all disabled:cursor-not-allowed disabled:opacity-45 ${
                isSelected
                  ? 'border-blue-400 bg-blue-500/20 text-blue-50 shadow-[0_0_0_1px_rgba(96,165,250,0.35)]'
                  : 'border-slate-700/90 bg-slate-950/70 text-slate-200 hover:border-slate-500 hover:bg-slate-800/80'
              }`}
            >
              <div className="flex w-full items-center justify-between gap-1">
                <span className="truncate text-xs font-bold tracking-tight">{displayName}</span>
                <span
                  className={`shrink-0 rounded px-1.5 py-0.5 font-mono text-[10px] font-semibold ${
                    isSelected
                      ? 'bg-blue-400/20 text-cyan-200'
                      : 'bg-slate-900 text-cyan-300'
                  }`}
                >
                  {spec.overhangLength} nt
                </span>
              </div>
              <span className="mt-1 truncate font-mono text-[11px] text-slate-300">
                {spec.motif}
              </span>
              {pryor ? (
                <span
                  data-gg-pryor-badge={pryor.dataset.id}
                  className={`mt-1.5 inline-flex max-w-full truncate rounded border px-1.5 py-0.5 text-[10px] font-medium ${
                    isSelected
                      ? 'border-emerald-400/45 bg-emerald-500/15 text-emerald-200'
                      : 'border-slate-700 bg-slate-900/90 text-emerald-300/90'
                  }`}
                >
                  {pryor.shortBadge}
                </span>
              ) : (
                showAlias && (
                  <span className="mt-1 truncate text-[10px] text-slate-400">{spec.aliasHint}</span>
                )
              )}
            </button>
          );
        })}
      </div>

      {showCatalogSelect && (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-slate-800/90 pt-2.5 text-xs">
          <label className="inline-flex flex-wrap items-center gap-2 font-medium text-slate-300">
            <span>Catalog enzyme</span>
            <select
              aria-label="Catalog enzyme"
              className={`${ggSelect} min-w-[160px]`}
              value={selectedEnzyme.enzyme_id}
              onChange={e => {
                const binding = enzymeChoices.find(x => x.enzyme_id === e.target.value);
                if (binding) onSelect({ ...binding });
              }}
            >
              <option value={selectedEnzyme.enzyme_id}>
                {selectedEnzyme.enzyme_id || 'Select enzyme'}
              </option>
              {enzymeChoices
                .filter(e => e.enzyme_id !== selectedEnzyme.enzyme_id)
                .map(e => (
                  <option key={e.enzyme_id} value={e.enzyme_id}>
                    {e.enzyme_id}
                  </option>
                ))}
            </select>
          </label>
          <p className="font-mono text-[11px] text-slate-400">
            Catalog: {selectedEnzyme.catalog_id || 'not bound'}
            {selectedEnzyme.catalog_sha256 ? ` · ${selectedEnzyme.catalog_sha256}` : ''}
          </p>
        </div>
      )}
    </div>
  );
}

export interface MultiEnzymeOption {
  enzyme_id: string;
  canonical_name: string;
  overhang_length: number;
}

export function GoldenGateMultiEnzymeCards({
  enzymes,
  selectedIds,
  onToggle,
}: {
  enzymes: MultiEnzymeOption[];
  selectedIds: string[];
  onToggle: (enzymeId: string, nextChecked: boolean) => void;
}) {
  const cards = TOP_TYPE_IIS_ENZYMES.map(spec => {
    const matched = spec.preferredIds
      .map(id =>
        enzymes.find(
          e =>
            e.enzyme_id.toLowerCase() === id.toLowerCase() ||
            e.canonical_name.toLowerCase() === id.toLowerCase(),
        ),
      )
      .find((e): e is MultiEnzymeOption => Boolean(e));
    return { spec, matched };
  }).filter(item => !item.spec.optionalIfAbsent || Boolean(item.matched));

  const gridCols =
    cards.length >= 5
      ? 'grid-cols-2 sm:grid-cols-3 @2xl:grid-cols-5'
      : 'grid-cols-2 sm:grid-cols-4';

  return (
    <div
      role="group"
      aria-label="Quick Type IIS enzyme cards"
      data-gg-enzyme-cards="true"
      className={`grid gap-2 ${gridCols}`}
    >
      {cards.map(({ spec, matched }) => {
        const displayName = matched?.canonical_name ?? spec.fallbackLabel;
        const isSelected = matched ? selectedIds.includes(matched.enzyme_id) : false;
        return (
          <button
            key={spec.key}
            type="button"
            disabled={!matched}
            aria-pressed={isSelected}
            data-gg-enzyme-card={displayName}
            onClick={() => {
              if (matched) onToggle(matched.enzyme_id, !isSelected);
            }}
            className={`flex min-w-0 flex-col items-start rounded-lg border px-2.5 py-2 text-left transition-all disabled:cursor-not-allowed disabled:opacity-45 ${
              isSelected
                ? 'border-blue-400 bg-blue-500/20 text-blue-50 shadow-[0_0_0_1px_rgba(96,165,250,0.35)]'
                : 'border-slate-700/90 bg-slate-950/70 text-slate-200 hover:border-slate-500 hover:bg-slate-800/80'
            }`}
          >
            <div className="flex w-full items-center justify-between gap-1">
              <span className="truncate text-xs font-bold">{displayName}</span>
              <span className="shrink-0 rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan-300">
                {matched?.overhang_length ?? spec.overhangLength} nt
              </span>
            </div>
            <span className="mt-1 truncate font-mono text-[11px] text-slate-300">
              {spec.motif}
            </span>
          </button>
        );
      })}
    </div>
  );
}
