import { useEffect, useMemo, useState } from 'react';
import type { OntNotification } from '../../lib/api';

export interface OntNotificationsDrawerProps {
    open: boolean;
    onClose: () => void;
    notifications: OntNotification[];
    isLoading: boolean;
    isError: boolean;
    onRefresh: () => void;
    onMarkRead: (ids: string[]) => void;
    markingRead: boolean;
}

type FilterMode = 'all' | 'unread' | 'alerts';

function severityTone(severity: string): { badge: string; border: string; label: string } {
    const lower = severity.toLowerCase();
    if (lower.includes('error') || lower.includes('crit') || lower.includes('fatal')) {
        return {
            badge: 'border-[color-mix(in_srgb,var(--error)_45%,transparent)] bg-[color-mix(in_srgb,var(--error)_12%,transparent)] text-[var(--error)]',
            border: 'border-l-2 border-l-[var(--error)]',
            label: severity.toUpperCase(),
        };
    }
    if (lower.includes('warn')) {
        return {
            badge: 'border-[color-mix(in_srgb,var(--warning)_45%,transparent)] bg-[color-mix(in_srgb,var(--warning)_12%,transparent)] text-[var(--warning)]',
            border: 'border-l-2 border-l-[var(--warning)]',
            label: severity.toUpperCase(),
        };
    }
    return {
        badge: 'border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_10%,transparent)] text-[var(--accent-primary)]',
        border: 'border-l-2 border-l-[var(--accent-primary)]',
        label: severity ? severity.toUpperCase() : 'INFO',
    };
}

function formatEpoch(epoch?: number | null): string {
    if (epoch == null || !Number.isFinite(epoch)) return '';
    const ms = epoch > 1e12 ? epoch : epoch * 1000;
    try {
        return new Date(ms).toLocaleString();
    } catch {
        return '';
    }
}

export default function OntNotificationsDrawer({
    open,
    onClose,
    notifications,
    isLoading,
    isError,
    onRefresh,
    onMarkRead,
    markingRead,
}: OntNotificationsDrawerProps) {
    const [filter, setFilter] = useState<FilterMode>('all');

    useEffect(() => {
        if (!open) return;
        const onKey = (event: KeyboardEvent) => {
            if (event.key === 'Escape') onClose();
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, [open, onClose]);

    const unreadIds = useMemo(
        () => notifications.filter((item) => !item.read).map((item) => item.id),
        [notifications],
    );

    const filtered = useMemo(() => {
        if (filter === 'unread') return notifications.filter((item) => !item.read);
        if (filter === 'alerts') {
            return notifications.filter((item) => {
                const s = item.severity.toLowerCase();
                return s.includes('warn') || s.includes('error') || s.includes('crit') || s.includes('fatal');
            });
        }
        return notifications;
    }, [notifications, filter]);

    if (!open) return null;

    return (
        <div
            className="fixed inset-0 z-50 flex justify-end bg-black/50 backdrop-blur-[1px]"
            role="dialog"
            aria-modal="true"
            aria-label="MinKNOW notifications"
            onClick={(event) => {
                if (event.target === event.currentTarget) onClose();
            }}
        >
            <div className="flex h-full w-full max-w-lg flex-col border-l border-[var(--border-primary)] bg-[var(--bg-secondary)] shadow-2xl">
                <div className="flex items-start justify-between gap-3 border-b border-[var(--border-primary)] p-4">
                    <div>
                        <h3 className="text-base font-semibold text-[var(--text-primary)]">
                            MinKNOW Notifications & Alerts
                        </h3>
                        <p className="mt-0.5 text-xs text-[var(--text-secondary)]">
                            {unreadIds.length} unread · {notifications.length} total
                        </p>
                    </div>
                    <div className="flex items-center gap-2">
                        <button
                            type="button"
                            onClick={onRefresh}
                            className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                        >
                            Refresh
                        </button>
                        <button
                            type="button"
                            onClick={onClose}
                            aria-label="Close notifications"
                            className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                        >
                            Close
                        </button>
                    </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-primary)] bg-[var(--bg-primary)] px-4 py-2.5">
                    <div className="flex gap-1.5" role="tablist" aria-label="Notification filter">
                        {([
                            ['all', `All (${notifications.length})`],
                            ['unread', `Unread (${unreadIds.length})`],
                            ['alerts', 'Warnings & Errors'],
                        ] as const).map(([key, label]) => (
                            <button
                                key={key}
                                type="button"
                                role="tab"
                                aria-selected={filter === key}
                                onClick={() => setFilter(key)}
                                className={`rounded-md px-2.5 py-1 text-xs font-medium transition ${
                                    filter === key
                                        ? 'bg-[var(--accent-primary)] text-[var(--text-on-accent)]'
                                        : 'border border-[var(--border-primary)] bg-[var(--bg-secondary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                }`}
                            >
                                {label}
                            </button>
                        ))}
                    </div>
                    {unreadIds.length > 0 ? (
                        <button
                            type="button"
                            disabled={markingRead}
                            onClick={() => onMarkRead(unreadIds)}
                            className="rounded-md border border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] px-2.5 py-1 text-xs font-semibold text-[var(--accent-primary)] hover:bg-[color-mix(in_srgb,var(--accent-primary)_10%,transparent)] disabled:opacity-50"
                        >
                            {markingRead ? 'Marking…' : 'Mark all read'}
                        </button>
                    ) : null}
                </div>

                <div className="flex-1 space-y-2.5 overflow-y-auto p-4">
                    {isLoading ? (
                        <p className="text-xs text-[var(--text-secondary)]">Loading MinKNOW notifications…</p>
                    ) : isError ? (
                        <div className="rounded-lg border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-3 text-xs text-[var(--warning)]">
                            MinKNOW notifications could not be retrieved. Check host connectivity and click Refresh.
                        </div>
                    ) : filtered.length === 0 ? (
                        <div className="rounded-lg border border-dashed border-[var(--border-primary)] bg-[var(--bg-primary)] p-6 text-center text-xs text-[var(--text-secondary)]">
                            {filter === 'unread'
                                ? 'No unread MinKNOW notifications.'
                                : filter === 'alerts'
                                    ? 'No warnings or errors reported by MinKNOW.'
                                    : 'No notifications reported by MinKNOW.'}
                        </div>
                    ) : (
                        filtered.map((item) => {
                            const tone = severityTone(item.severity);
                            const formattedTime = formatEpoch(item.created_at);
                            return (
                                <article
                                    key={item.id}
                                    className={`rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] p-3 text-xs ${tone.border} ${
                                        item.read ? 'opacity-75' : ''
                                    }`}
                                >
                                    <div className="flex flex-wrap items-center justify-between gap-2">
                                        <div className="flex flex-wrap items-center gap-1.5">
                                            <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${tone.badge}`}>
                                                {tone.label}
                                            </span>
                                            {item.position ? (
                                                <span className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-1.5 py-0.5 font-mono text-[10px] text-[var(--text-primary)]">
                                                    {item.position}
                                                </span>
                                            ) : null}
                                            {item.source ? (
                                                <span className="text-[10px] text-[var(--text-secondary)]">
                                                    {item.source === 'user_message' ? 'User message' : 'System'}
                                                </span>
                                            ) : null}
                                            {item.code ? (
                                                <span className="font-mono text-[10px] text-[var(--text-secondary)]">
                                                    [{item.code}]
                                                </span>
                                            ) : null}
                                        </div>
                                        {!item.read ? (
                                            <button
                                                type="button"
                                                disabled={markingRead}
                                                onClick={() => onMarkRead([item.id])}
                                                className="text-[11px] font-semibold text-[var(--accent-primary)] hover:underline disabled:opacity-50"
                                            >
                                                Mark read
                                            </button>
                                        ) : (
                                            <span className="text-[10px] text-[var(--text-secondary)]">Read</span>
                                        )}
                                    </div>
                                    <p className="mt-2 whitespace-pre-wrap text-[var(--text-primary)]">{item.message}</p>
                                    {formattedTime ? (
                                        <div className="mt-1.5 text-[10px] text-[var(--text-secondary)]">{formattedTime}</div>
                                    ) : null}
                                </article>
                            );
                        })
                    )}
                </div>
            </div>
        </div>
    );
}
