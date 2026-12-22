import { useEffect, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { focusTrapTarget } from '../utils/focusManagement';

const FOCUSABLE_SELECTOR = 'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])';

function isElementDisabled(el: HTMLElement): boolean {
    if ('disabled' in el && Boolean((el as HTMLButtonElement).disabled)) return true;
    if (el.hasAttribute('disabled') || el.getAttribute('aria-disabled') === 'true') return true;
    try {
        if (el.matches(':disabled')) return true;
    } catch {
        // Ignore selector errors in constrained DOM environments
    }
    return false;
}

function isElementVisible(el: HTMLElement, boundary: HTMLElement): boolean {
    if (el.hidden) return false;
    if (el instanceof HTMLInputElement && el.type === 'hidden') return false;
    if (el.closest('[hidden], [aria-hidden="true"]')) return false;
    if (typeof window !== 'undefined' && typeof window.getComputedStyle === 'function') {
        let node: HTMLElement | null = el;
        while (node) {
            const style = window.getComputedStyle(node);
            if (style.display === 'none' || style.visibility === 'hidden') {
                return false;
            }
            if (node === boundary) break;
            node = node.parentElement;
        }
    }
    return true;
}

function getVisibleFocusableElements(container: HTMLElement): HTMLElement[] {
    const candidates = Array.from(container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
    return candidates.filter((el) => (
        !isElementDisabled(el)
        && el.tabIndex >= 0
        && isElementVisible(el, container)
    ));
}

export interface PopOutStudioTab {
    id: string;
    label: string;
    disabled?: boolean;
    badge?: string | number;
    title?: string;
}

export interface PopOutStudioModalProps {
    open: boolean;
    studioId: string;
    title: string;
    subtitle?: string;
    tabs?: PopOutStudioTab[];
    activeTabId?: string;
    onSelectTab?: (tabId: string) => void;
    onClose: () => void;
    headerActions?: ReactNode;
    footer?: ReactNode;
    returnFocusTo?: HTMLElement | null;
    portalTarget?: Element | null;
    children: ReactNode;
}

export function PopOutStudioModal({
    open,
    studioId,
    title,
    subtitle,
    tabs,
    activeTabId,
    onSelectTab,
    onClose,
    headerActions,
    footer,
    returnFocusTo,
    portalTarget,
    children,
}: PopOutStudioModalProps) {
    const dialogRef = useRef<HTMLDivElement | null>(null);
    const invokerRef = useRef<HTMLElement | null>(null);
    const onCloseRef = useRef(onClose);
    onCloseRef.current = onClose;

    useEffect(() => {
        if (!open) return;
        const previousActive = returnFocusTo ?? (document.activeElement instanceof HTMLElement ? document.activeElement : null);
        invokerRef.current = previousActive;

        const focusFrame = window.requestAnimationFrame(() => {
            const container = dialogRef.current;
            if (!container) return;
            if (!container.contains(document.activeElement)) {
                container.focus();
            }
        });

        const handleKeyDown = (event: KeyboardEvent) => {
            if (event.key === 'Escape') {
                event.preventDefault();
                event.stopPropagation();
                onCloseRef.current();
                return;
            }
            if (event.key === 'Tab') {
                const container = dialogRef.current;
                if (!container) return;
                const focusables = getVisibleFocusableElements(container);
                if (focusables.length === 0) {
                    event.preventDefault();
                    container.focus();
                    return;
                }
                const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
                const activeInside = active && container.contains(active) ? active : null;
                const target = focusTrapTarget(focusables, activeInside, event.shiftKey);
                if (target) {
                    event.preventDefault();
                    target.focus();
                }
            }
        };

        window.addEventListener('keydown', handleKeyDown, true);
        return () => {
            window.cancelAnimationFrame(focusFrame);
            window.removeEventListener('keydown', handleKeyDown, true);
            const target = returnFocusTo ?? invokerRef.current;
            if (target && target.isConnected && typeof target.focus === 'function') {
                target.focus();
            }
        };
    }, [open, returnFocusTo]);

    if (!open || typeof document === 'undefined') {
        return null;
    }

    const mountTarget = portalTarget ?? document.body;

    const modal = (
        <div
            data-popout-studio-backdrop={studioId}
            className="fixed inset-0 z-[85] flex items-center justify-center bg-black/70 p-2 sm:p-4 backdrop-blur-[2px]"
            onMouseDown={(event) => {
                if (event.target === event.currentTarget) {
                    onClose();
                }
            }}
        >
            <div
                ref={dialogRef}
                role="dialog"
                aria-modal="true"
                aria-label={title}
                tabIndex={-1}
                data-popout-studio={studioId}
                className="flex h-[90vh] w-[96vw] max-w-[1440px] flex-col overflow-hidden rounded-2xl border shadow-2xl focus:outline-none"
                style={{
                    backgroundColor: 'var(--bg-primary, #0f172a)',
                    borderColor: 'var(--border-primary, #334155)',
                    color: 'var(--text-primary, #f1f5f9)',
                }}
            >
                <header
                    className="flex shrink-0 flex-wrap items-center justify-between gap-3 border-b px-4 py-3"
                    style={{
                        backgroundColor: 'var(--bg-secondary, #1e293b)',
                        borderColor: 'var(--border-primary, #334155)',
                    }}
                >
                    <div className="flex min-w-0 flex-wrap items-center gap-3">
                        <div className="min-w-0">
                            <h2 className="truncate text-base font-semibold tracking-tight" style={{ color: 'var(--text-primary, #f1f5f9)' }}>
                                {title}
                            </h2>
                            {subtitle && (
                                <p className="truncate text-xs opacity-75">{subtitle}</p>
                            )}
                        </div>
                        {tabs && tabs.length > 0 && (
                            <nav aria-label={`${title} tabs`} className="flex flex-wrap items-center gap-1 rounded-lg bg-slate-950/40 p-1">
                                {tabs.map((tab) => {
                                    const isActive = tab.id === activeTabId;
                                    return (
                                        <button
                                            key={tab.id}
                                            type="button"
                                            disabled={tab.disabled}
                                            title={tab.title}
                                            aria-pressed={isActive}
                                            onClick={() => onSelectTab?.(tab.id)}
                                            className={`inline-flex items-center gap-1.5 rounded-md px-3 py-1.5 text-xs font-medium transition-colors disabled:cursor-not-allowed disabled:opacity-40 ${
                                                isActive
                                                    ? 'text-white shadow-sm'
                                                    : 'text-slate-300 hover:bg-slate-800/80 hover:text-white'
                                            }`}
                                            style={isActive ? { backgroundColor: 'var(--accent-primary, #2563eb)' } : undefined}
                                        >
                                            <span>{tab.label}</span>
                                            {tab.badge !== undefined && (
                                                <span className="rounded-full bg-black/25 px-1.5 py-0.5 text-[10px] font-mono">
                                                    {tab.badge}
                                                </span>
                                            )}
                                        </button>
                                    );
                                })}
                            </nav>
                        )}
                    </div>
                    <div className="flex items-center gap-2">
                        {headerActions}
                        <button
                            type="button"
                            onClick={onClose}
                            aria-label={`Close ${title}`}
                            className="inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors hover:bg-slate-700/70"
                            style={{
                                borderColor: 'var(--border-primary, #475569)',
                                color: 'var(--text-primary, #e2e8f0)',
                            }}
                        >
                            <span>Close</span>
                            <kbd className="rounded bg-slate-900/70 px-1.5 py-0.5 text-[10px] font-mono opacity-75">Esc</kbd>
                        </button>
                    </div>
                </header>

                <div className="@container flex-1 min-h-0 overflow-y-auto overscroll-contain p-4">
                    {children}
                </div>

                {footer !== undefined && footer !== null && footer !== false && (
                    <footer
                        data-popout-studio-footer={studioId}
                        className="shrink-0 border-t px-4 py-2.5"
                        style={{
                            backgroundColor: 'var(--bg-secondary, #1e293b)',
                            borderColor: 'var(--border-primary, #334155)',
                        }}
                    >
                        {footer}
                    </footer>
                )}
            </div>
        </div>
    );

    return createPortal(modal, mountTarget);
}

export default PopOutStudioModal;
