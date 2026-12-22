import type { ReactNode } from 'react';

/**
 * Shared Setup -> Plans -> Workup shell for the Build target / Suggest Plan studio (presentation only).
 * BMS dark studio palette: bg #0b1120, panel #131f36, card #0f172a, border #24324a, accent #3b82f6.
 * Every container is min-w-0 / wrapping so narrow viewports never scroll horizontally.
 */

export function StageHeading({ n, title, right }: { n: number; title: string; right?: ReactNode }) {
    return <div data-stage-heading={title} className="flex min-w-0 items-center gap-2 text-[11px] font-bold uppercase tracking-[0.06em] text-slate-400">
        <span aria-hidden="true" className="grid h-[18px] w-[18px] shrink-0 place-items-center rounded-full bg-slate-800 border border-slate-700 text-[10px] text-slate-100">{n}</span>
        <h6 className="min-w-0 font-bold">{title}</h6>
        {right != null && <span className="ml-auto min-w-0 break-words text-xs font-medium normal-case tracking-normal text-slate-400">{right}</span>}
    </div>;
}

/** Stage 1 card. With `plain`, children render unwrapped (used by methods that keep their own layout). */
export function SetupCard({ children, plain = false, right }: { children: ReactNode; plain?: boolean; right?: ReactNode }) {
    if (plain) return <>{children}</>;
    return <div data-stage="setup" className="min-w-0 space-y-3 rounded-xl border border-slate-700 bg-slate-950 p-3.5">
        <StageHeading n={1} title="Setup" right={right} />
        {children}
    </div>;
}

/** A titled group inside a stage card; renders a plain-language heading above its controls. */
export function SetupGroup({ title, hint, children }: { title: string; hint?: string; children: ReactNode }) {
    return <div className="min-w-0 space-y-2">
        <div className="text-[11px] font-semibold uppercase tracking-[0.06em] text-slate-400">{title}</div>
        {hint && <p className="text-slate-400">{hint}</p>}
        {children}
    </div>;
}

export function Chip({ children, tone = 'plain' }: { children: ReactNode; tone?: 'plain' | 'ok' | 'warn' | 'acc' | 'teal' }) {
    const color = tone === 'ok'
        ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-300'
        : tone === 'warn'
            ? 'border-amber-500/40 bg-amber-500/15 text-amber-300'
            : tone === 'acc'
                ? 'border-blue-500/40 bg-blue-600/20 text-blue-300'
                : tone === 'teal'
                    ? 'border-teal-500/40 bg-teal-500/15 text-teal-300'
                    : 'border-slate-700 bg-slate-800/70 text-slate-300';
    return <span className={`inline-flex max-w-full items-center break-words rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${color}`}>{children}</span>;
}

/** Stage 2: ranked proposal cards. `empty` is shown instead of the list when there are none. */
export function PlansList({ count, children, empty }: { count: number; children: ReactNode; empty?: ReactNode }) {
    return <div data-stage="plans" className="min-w-0 space-y-2.5">
        <StageHeading n={2} title="Plans" right={`${count} ${count === 1 ? 'plan' : 'plans'}`} />
        {count === 0 && empty}
        {count > 0 && <ul className="min-w-0 space-y-2.5">{children}</ul>}
    </div>;
}

/** One ranked plan card; active selection or rank 1 is accented. */
export function PlanCard({
    rank,
    title,
    chips,
    badge,
    children,
    action,
    featured = false,
    selected = false,
    onSelect,
}: {
    rank: number;
    title: ReactNode;
    chips?: ReactNode;
    badge?: ReactNode;
    children?: ReactNode;
    action: ReactNode;
    featured?: boolean;
    selected?: boolean;
    onSelect?: () => void;
}) {
    const borderAndBg = selected
        ? 'border-blue-500 bg-blue-600/12 ring-1 ring-blue-400/30'
        : featured
            ? 'border-blue-500/60 bg-slate-900'
            : 'border-slate-700 bg-slate-950 hover:border-slate-600';

    return (
        <li
            data-plan-card={rank}
            data-selected={selected ? 'true' : 'false'}
            onClick={onSelect}
            className={`min-w-0 space-y-2 rounded-xl border p-3.5 transition-colors ${onSelect ? 'cursor-pointer' : ''} ${borderAndBg}`}
        >
            <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0 break-words text-[13px] font-semibold text-slate-100">
                    #{rank} {title}
                </div>
                {badge && <div className="flex shrink-0 flex-wrap items-center gap-1.5">{badge}</div>}
            </div>
            {chips && <div className="flex min-w-0 flex-wrap gap-1.5">{chips}</div>}
            {children}
            <div
                className="flex min-w-0 flex-wrap items-center justify-between gap-2 pt-1"
                onClick={(event) => { if (onSelect) event.stopPropagation(); }}
            >
                {action}
            </div>
        </li>
    );
}

export function PrimaryButton({ children, ...rest }: React.ButtonHTMLAttributes<HTMLButtonElement>) {
    return (
        <button
            type="button"
            {...rest}
            className="max-w-full rounded-lg bg-gradient-to-b from-blue-500 to-blue-600 px-3 py-1.5 text-center text-xs font-semibold text-white shadow-sm transition-colors hover:from-blue-400 hover:to-blue-500 disabled:opacity-50"
        >
            {children}
        </button>
    );
}

/** Stage 3: what to order / amplify. One WorkupBlock per plan, inside a single Workup stage. */
export function WorkupStage({ children }: { children: ReactNode }) {
    return <div data-stage="workup" className="min-w-0 space-y-2.5">
        <StageHeading n={3} title="Workup" right="what to order or amplify" />
        {children}
    </div>;
}

export function WorkupBlock({ title, children }: { title: ReactNode; children: ReactNode }) {
    return <div data-workup-block className="min-w-0 space-y-1.5 rounded-xl border border-slate-700 bg-slate-950 p-3">
        <div className="min-w-0 break-words font-semibold text-slate-100">{title}</div>
        {children}
    </div>;
}

/** Labelled sequence line with a copy button; `copyLabel` is the exact button text. */
export function CopyRow({ label, text, copyLabel, onCopy }: { label: string; text: string; copyLabel: string; onCopy: (text: string) => void }) {
    return <div className="min-w-0 break-all text-slate-200">{label}: <code className="font-mono text-cyan-200">{text}</code>
        <button type="button" className="ml-2 rounded border border-slate-600 bg-slate-800 px-2 py-0.5 text-blue-300 hover:bg-slate-700" onClick={() => onCopy(text)}>{copyLabel}</button></div>;
}
