import { type InputSource } from './types';

interface ReviewSubmitBarProps {
    jobName: string;
    inputSource: InputSource;
    reviewWorkflowLabel: string;
    reviewInputReady: boolean;
    reviewModeLabel: string;
    reviewModelLabel: string;
    reviewGpuLabel: string;
    reviewReferenceReady: boolean;
    reviewReferenceLabel: string;
    canSubmit: boolean;
    submissionPending: boolean;
    reviewBlocker: string | null;
    error: string | null;
    onValidate: () => void;
    onSubmit: () => void;
}

export function ReviewSubmitBar({
    jobName,
    inputSource,
    reviewWorkflowLabel,
    reviewInputReady,
    reviewModeLabel,
    reviewModelLabel,
    reviewGpuLabel,
    reviewReferenceReady,
    reviewReferenceLabel,
    canSubmit,
    submissionPending,
    reviewBlocker,
    error,
    onValidate,
    onSubmit,
}: ReviewSubmitBarProps) {
    return (
        <>
            <div data-testid="ngs-review-bar" tabIndex={-1} className="flex flex-col gap-3 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-4 py-3 text-sm shadow-[0_16px_40px_rgba(0,0,0,0.24)] lg:flex-row lg:items-center lg:justify-between">
                <div className="min-w-0">
                    <div className="font-semibold text-[var(--text-primary)]">
                        Review and submit <span className="ml-2 text-xs font-normal text-[var(--text-secondary)]">{jobName || 'unnamed job'}</span>
                    </div>
                    <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[10px] font-bold uppercase tracking-[0.12em]">
                        <span data-testid="ngs-review-workflow" className="text-violet-200">WORKFLOW · {reviewWorkflowLabel}</span>
                        <span data-testid="ngs-review-input" className={reviewInputReady ? 'text-[var(--success)]' : 'text-[var(--warning)]'}>● {reviewInputReady ? 'INPUT READY' : 'INPUT REQUIRED'} · {inputSource.toUpperCase()}</span>
                        <span data-testid="ngs-review-mode" className="text-[var(--accent-primary)]">MODE · {reviewModeLabel}</span>
                        <span data-testid="ngs-review-model" className="text-[var(--text-secondary)]">QUALITY · {reviewModelLabel}</span>
                        <span data-testid="ngs-review-gpu" className="text-[var(--success)]">COMPUTE · {reviewGpuLabel}</span>
                        <span data-testid="ngs-review-reference" className={reviewReferenceReady ? 'text-[var(--success)]' : 'text-[var(--warning)]'}>{reviewReferenceLabel}</span>
                    </div>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                    <span className={`hidden rounded-full px-2 py-1 text-xs font-semibold sm:inline-flex ${canSubmit ? 'bg-[color-mix(in_srgb,var(--success)_15%,transparent)] text-[var(--success)]' : 'bg-[color-mix(in_srgb,var(--warning)_15%,transparent)] text-[var(--warning)]'}`}>{canSubmit ? 'Ready' : 'Needs input'}</span>
                    <button type="button" onClick={onValidate} className="rounded-lg border border-[var(--border-primary)] px-4 py-2 text-xs font-semibold text-[var(--text-primary)] hover:border-[var(--accent-secondary)]">Validate</button>
                    <button
                        type="button"
                        onClick={onSubmit}
                        disabled={!canSubmit || submissionPending}
                        title={reviewBlocker || undefined}
                        className={`rounded-lg px-4 py-2 text-xs font-semibold transition-all ${canSubmit && !submissionPending ? 'text-[var(--text-on-accent)] shadow-lg' : 'cursor-not-allowed bg-[var(--bg-secondary)] text-[var(--text-secondary)]'}`}
                        style={canSubmit && !submissionPending ? { backgroundColor: 'var(--accent-primary)', boxShadow: '0 10px 20px color-mix(in srgb, var(--accent-secondary) 30%, transparent)' } : undefined}
                    >
                        {submissionPending ? 'Submitting…' : 'Review and submit'}
                    </button>
                </div>
            </div>

            {error && (
                <div role="alert" className="bg-[color-mix(in_srgb,var(--error)_10%,transparent)] border border-[color-mix(in_srgb,var(--error)_30%,transparent)] rounded-lg p-3 text-sm text-[var(--error)]">
                    {error}
                </div>
            )}
            {!canSubmit && reviewBlocker && (
                <p className="text-right text-xs text-[var(--text-secondary)]">Run disabled: {reviewBlocker}</p>
            )}
        </>
    );
}
