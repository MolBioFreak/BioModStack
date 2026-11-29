import { useEffect, useState } from 'react';
import { initialExecutionPolicy, newJobExecutionPolicy, normalizeResultPolicy, saveNewJobExecutionPolicy, setDraftExecutionPolicy } from '../lib/executionPolicy';

export function ExecutionPolicyControl({
    initialPolicy,
    onChange,
    compact = false,
}: {
    initialPolicy?: ReturnType<typeof initialExecutionPolicy>;
    onChange?: (policy: ReturnType<typeof initialExecutionPolicy>) => void;
    compact?: boolean;
} = {}) {
    const [policy, setPolicy] = useState(() => initialPolicy ?? initialExecutionPolicy());
    const [saved, setSaved] = useState(() => newJobExecutionPolicy().remote_result_policy);
    const [infoOpen, setInfoOpen] = useState(false);
    useEffect(() => {
        setDraftExecutionPolicy(policy);
        return () => setDraftExecutionPolicy(undefined);
    }, [policy]);

    if (compact) {
        return (
            <section aria-label="Result return policy" className="flex min-w-0 flex-wrap items-center gap-2.5">
                <label
                    className="whitespace-nowrap text-[11px] font-bold uppercase tracking-[0.05em] text-[var(--text-muted)]"
                    htmlFor="remote-result-policy"
                >
                    Remote Results
                </label>
                <select
                    id="remote-result-policy"
                    aria-label="Successful remote results"
                    className="rounded-lg border border-[var(--border-secondary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                    value={policy.remote_result_policy}
                    onChange={event => {
                        const next = { remote_result_policy: normalizeResultPolicy(event.target.value) };
                        setPolicy(next);
                        onChange?.(next);
                    }}
                >
                    <option value="manual">Manual — ask before pulling (default)</option>
                    <option value="automatic">Automatic — pull after successful completion</option>
                </select>
                <button
                    type="button"
                    title="Use this policy for new jobs in this browser"
                    className="whitespace-nowrap rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)]/70 px-2.5 py-1.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:border-[var(--border-secondary)] hover:text-[var(--text-primary)]"
                    onClick={() => {
                        saveNewJobExecutionPolicy(policy);
                        setSaved(policy.remote_result_policy);
                    }}
                >
                    Save browser default
                </button>
                <button
                    type="button"
                    aria-label="Remote transfer policy details"
                    aria-expanded={infoOpen}
                    onClick={() => setInfoOpen(open => !open)}
                    className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-full border border-[var(--border-secondary)] bg-[var(--bg-primary)]/65 text-xs font-bold text-[var(--text-secondary)] transition-colors hover:border-[var(--accent-primary)] hover:text-[var(--text-primary)]"
                >
                    i
                </button>
                <div
                    hidden={!infoOpen}
                    className="w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)]/70 px-3 py-2 text-xs leading-relaxed text-[var(--text-muted)]"
                >
                    New-job default in this browser: <strong className="text-[var(--text-secondary)]">{saved}</strong>. Saved with this job. Failed transfers require explicit retry; failure diagnostics are always manual. Clones and retries preserve the saved job policy without changing scientific settings.
                </div>
            </section>
        );
    }

    return <section aria-label="Result return policy" className="mb-5 space-y-2 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-4">
        <label className="block text-xs font-medium text-[var(--text-secondary)]" htmlFor="remote-result-policy">Successful remote results</label>
        <select id="remote-result-policy" aria-label="Successful remote results" className="block w-full max-w-xl rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-2 text-sm text-[var(--text-primary)]" value={policy.remote_result_policy} onChange={event => { const next = { remote_result_policy: normalizeResultPolicy(event.target.value) }; setPolicy(next); onChange?.(next); }}>
            <option value="manual">Manual — ask before pulling (default)</option>
            <option value="automatic">Automatic — pull after successful completion</option>
        </select>
        <p className="text-xs leading-relaxed text-[var(--text-muted)]">Saved with this job. Failed transfers require explicit retry; failure diagnostics are always manual. This does not change scientific settings.</p>
        <button type="button" className="rounded-lg border border-[var(--border-secondary)] bg-[var(--bg-tertiary)] px-3 py-1.5 text-xs text-[var(--text-primary)] transition-colors hover:bg-[var(--surface-control-strong)]" onClick={() => { saveNewJobExecutionPolicy(policy); setSaved(policy.remote_result_policy); }}>Use this policy for new jobs in this browser</button>
        <p className="text-xs leading-relaxed text-[var(--text-muted)]">New-job default in this browser: {saved}. Clones and retries preserve the saved job policy.</p>
    </section>;
}
