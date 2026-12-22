import { useEffect, useRef, useState } from 'react';
import type { Region } from '../../../../lib/goldenGateDesign';

export const ggBtn =
  'inline-flex items-center justify-center gap-1.5 rounded-md border border-slate-600/90 bg-slate-800/90 px-2.5 py-1.5 text-xs font-medium text-slate-100 transition-colors hover:border-slate-500 hover:bg-slate-700/90 disabled:cursor-not-allowed disabled:opacity-45';
export const ggBtnSm =
  'inline-flex items-center justify-center gap-1 rounded-md border border-slate-600/90 bg-slate-800/90 px-2 py-1 text-[11px] font-medium text-slate-200 transition-colors hover:border-slate-500 hover:bg-slate-700/90 disabled:cursor-not-allowed disabled:opacity-45';
export const ggBtnPrimary =
  'inline-flex items-center justify-center gap-1.5 rounded-md border border-indigo-400/70 bg-indigo-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-indigo-500 disabled:cursor-not-allowed disabled:opacity-45';
export const ggBtnCyan =
  'inline-flex items-center justify-center gap-1.5 rounded-md border border-cyan-500/60 bg-cyan-600 px-3 py-1.5 text-xs font-semibold text-white transition-colors hover:bg-cyan-500 disabled:cursor-not-allowed disabled:opacity-45';
export const ggBtnAmber =
  'inline-flex items-center justify-center gap-1.5 rounded-md border border-amber-400/60 bg-amber-500/15 px-2.5 py-1 text-xs font-semibold text-amber-200 transition-colors hover:border-amber-300/80 hover:bg-amber-500/25 disabled:cursor-not-allowed disabled:opacity-45';
export const ggBtnDanger =
  'inline-flex items-center justify-center gap-1 rounded-md border border-rose-500/40 bg-rose-950/40 px-2.5 py-1 text-xs font-medium text-rose-200 transition-colors hover:border-rose-400/70 hover:bg-rose-900/50 disabled:cursor-not-allowed disabled:opacity-45';
export const ggInput =
  'rounded-md border border-slate-700 bg-slate-950/90 px-2.5 py-1.5 text-xs text-slate-100 placeholder-slate-500 focus:border-cyan-500/70 focus:outline-none disabled:opacity-50';
export const ggSelect =
  'rounded-md border border-slate-700 bg-slate-950/90 px-2.5 py-1.5 text-xs text-slate-100 focus:border-cyan-500/70 focus:outline-none disabled:opacity-50';
export const ggCard =
  'rounded-xl border border-slate-700/80 bg-slate-900/65 p-3.5 space-y-3';
export const ggFieldset =
  'rounded-lg border border-slate-700/80 bg-slate-950/55 p-3 space-y-2';
export const ggLegend =
  'px-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-300';
export const ggDetails =
  'rounded-lg border border-slate-700/80 bg-slate-900/55 px-3 py-2 text-xs';
export const ggSummary =
  'cursor-pointer select-none font-semibold text-slate-200 hover:text-white';
export const ggTable =
  'w-full border-collapse text-left text-xs text-slate-200';
export const ggTh =
  'border-b border-slate-700/80 px-2 py-1.5 text-[11px] font-semibold uppercase tracking-wide text-slate-400';
export const ggTd =
  'border-b border-slate-800/80 px-2 py-1.5 align-top text-xs text-slate-200';

// Small visual inputs, not a schema-driven form engine. Empty optional numbers
// remain unknown; required empty numbers remain invalid rather than becoming 0.
export function Text({
  label,
  value,
  onChange,
  multiline = false,
  readOnly = false,
}: {
  label: string;
  value: string;
  onChange?: (v: string) => void;
  multiline?: boolean;
  readOnly?: boolean;
}) {
  const props = {
    'aria-label': label,
    value,
    readOnly,
    onChange: (e: React.ChangeEvent<HTMLInputElement | HTMLTextAreaElement>) => onChange?.(e.target.value),
    className: `${ggInput} mt-1 w-full${multiline ? ' font-mono' : ''}${readOnly ? ' opacity-80' : ''}`,
  };
  return (
    <label className="my-1.5 block text-xs font-medium text-slate-300">
      <span>{label}</span>
      {multiline ? <textarea {...props} rows={3} /> : <input {...props} />}
    </label>
  );
}

export function Num({
  label,
  value,
  onChange,
  min,
  max,
  integer = false,
}: {
  label: string;
  value: number | null;
  onChange: (v: number | null) => void;
  min?: number;
  max?: number;
  integer?: boolean;
}) {
  return (
    <label className="my-1.5 flex flex-wrap items-center justify-between gap-2 text-xs font-medium text-slate-300">
      <span>{label}</span>
      <input
        aria-label={label}
        className={`${ggInput} w-28 font-mono tabular-nums`}
        type="number"
        step={integer ? 1 : 'any'}
        min={min}
        max={max}
        value={value === null || !Number.isFinite(value) ? '' : value}
        onChange={e => onChange(e.target.value === '' ? null : Number(e.target.value))}
      />
    </label>
  );
}

export function Check({
  label,
  value,
  onChange,
}: {
  label: string;
  value: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <label className="my-1.5 inline-flex cursor-pointer items-center gap-2 text-xs font-medium text-slate-200">
      <input
        type="checkbox"
        aria-label={label}
        className="h-3.5 w-3.5 rounded border-slate-600 bg-slate-950 accent-cyan-500"
        checked={value}
        onChange={e => onChange(e.target.checked)}
      />
      <span>{label}</span>
    </label>
  );
}

export function Choice<T extends string>({
  label,
  value,
  values,
  onChange,
}: {
  label: string;
  value: T;
  values: readonly T[];
  onChange: (v: T) => void;
}) {
  return (
    <label className="my-1.5 flex flex-wrap items-center justify-between gap-2 text-xs font-medium text-slate-300">
      <span>{label}</span>
      <select
        aria-label={label}
        className={`${ggSelect} min-w-[140px]`}
        value={value}
        onChange={e => onChange(e.target.value as T)}
      >
        {Array.from(new Set([value, ...values])).map(v => (
          <option key={v} value={v}>
            {v || 'Unknown / none'}
          </option>
        ))}
      </select>
    </label>
  );
}

export function RegionFields({
  label,
  value,
  onChange,
}: {
  label: string;
  value: Region;
  onChange: (v: Region) => void;
}) {
  return (
    <fieldset className={ggFieldset}>
      <legend className={ggLegend}>{label} (0-based, half-open bp)</legend>
      <div className="grid grid-cols-1 gap-x-4 sm:grid-cols-2">
        <Num
          label={`${label} start`}
          min={0}
          integer
          value={value.start}
          onChange={v => onChange({ ...value, start: v ?? NaN })}
        />
        <Num
          label={`${label} end`}
          min={0}
          integer
          value={value.end}
          onChange={v => onChange({ ...value, end: v ?? NaN })}
        />
      </div>
      <Check
        label={`${label} wraps origin`}
        value={value.wraps_origin}
        onChange={wraps_origin => onChange({ ...value, wraps_origin })}
      />
    </fieldset>
  );
}

export function Words({
  label,
  value,
  onChange,
}: {
  label: string;
  value: string[];
  onChange: (v: string[]) => void;
}) {
  const joined = value.join(' ');
  const [text, setText] = useState(joined);
  const emitted = useRef(joined);
  useEffect(() => {
    if (joined !== emitted.current) {
      emitted.current = joined;
      setText(joined);
    }
  }, [joined]);
  return (
    <Text
      label={label}
      value={text}
      onChange={v => {
        const tokens = v.trim() ? v.trim().split(/[\s,]+/).filter(Boolean) : [];
        emitted.current = tokens.join(' ');
        setText(v);
        onChange(tokens);
      }}
    />
  );
}

export function Indices({
  label,
  value,
  onChange,
}: {
  label: string;
  value: number[];
  onChange: (v: number[]) => void;
}) {
  return <Words label={label} value={value.map(String)} onChange={v => onChange(v.map(Number))} />;
}

export function RegionList({
  label,
  value,
  onChange,
}: {
  label: string;
  value: Region[];
  onChange: (v: Region[]) => void;
}) {
  return (
    <fieldset className={ggFieldset}>
      <legend className={ggLegend}>{label}</legend>
      <div className="space-y-2">
        {value.map((r, i) => (
          <div key={i} className="space-y-1.5">
            <RegionFields
              label={`${label} ${i + 1}`}
              value={r}
              onChange={v => onChange(value.map((x, j) => (j === i ? v : x)))}
            />
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className={ggBtnDanger}
                onClick={() => onChange(value.filter((_, j) => j !== i))}
              >
                Remove {label} {i + 1}
              </button>
            </div>
          </div>
        ))}
      </div>
      <div className="flex flex-wrap items-center gap-2 pt-1">
        <button
          type="button"
          className={ggBtnSm}
          onClick={() => onChange([...value, { start: 0, end: 0, wraps_origin: false }])}
        >
          Add {label}
        </button>
      </div>
    </fieldset>
  );
}
