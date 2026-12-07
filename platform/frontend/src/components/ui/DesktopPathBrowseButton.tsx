import { useEffect, useRef, useState } from 'react';
import {
    getDesktopShellBridge,
    isTauriDesktopShell,
    type DesktopPathFilter,
    type PickLocalPathsOptions,
} from '../../runtime/desktopShell';
import { cn } from './cn';

export interface DesktopPathBrowseButtonProps {
    directory?: boolean;
    multiple?: boolean;
    title?: string;
    defaultPath?: string;
    filters?: DesktopPathFilter[];
    onSelect: (paths: string[]) => void;
    label?: string;
    disabled?: boolean;
    className?: string;
    ariaLabel?: string;
}

export function DesktopPathBrowseButton({
    directory = false,
    multiple = false,
    title,
    defaultPath,
    filters,
    onSelect,
    label = 'Browse…',
    disabled = false,
    className,
    ariaLabel,
}: DesktopPathBrowseButtonProps) {
    const [picking, setPicking] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const mountedRef = useRef(true);

    useEffect(() => {
        mountedRef.current = true;
        return () => {
            mountedRef.current = false;
        };
    }, []);

    if (!isTauriDesktopShell()) {
        return null;
    }

    const bridge = getDesktopShellBridge();
    if (!bridge || typeof bridge.pickLocalPaths !== 'function') {
        return null;
    }

    const handleClick = async () => {
        if (disabled || picking) {
            return;
        }
        setPicking(true);
        setError(null);
        try {
            const options: PickLocalPathsOptions = {};
            if (directory) {
                options.directory = true;
            }
            if (multiple) {
                options.multiple = true;
            }
            if (title) {
                options.title = title;
            }
            const trimmedDefault = defaultPath?.trim();
            if (trimmedDefault) {
                options.defaultPath = trimmedDefault;
            }
            if (filters && filters.length > 0) {
                options.filters = filters;
            }
            const selected = await bridge.pickLocalPaths(options);
            if (!mountedRef.current) {
                return;
            }
            if (Array.isArray(selected) && selected.length > 0) {
                onSelect(selected);
            }
        } catch (err) {
            if (mountedRef.current) {
                setError(err instanceof Error ? err.message : String(err));
            }
        } finally {
            if (mountedRef.current) {
                setPicking(false);
            }
        }
    };

    return (
        <span className="inline-flex items-center gap-1.5 shrink-0">
            <button
                type="button"
                disabled={disabled || picking}
                aria-label={ariaLabel}
                title={title ?? (directory ? 'Select local folder on host' : 'Select local file on host')}
                onClick={() => void handleClick()}
                data-bms-desktop-path-browse="true"
                className={cn(
                    'px-3 py-2 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)]/70 text-[var(--text-primary)] text-sm hover:bg-[var(--bg-tertiary)] transition-colors disabled:opacity-50 disabled:cursor-not-allowed whitespace-nowrap',
                    className,
                )}
            >
                {picking ? 'Browsing…' : label}
            </button>
            {error && (
                <span role="alert" className="text-[11px] text-amber-300">
                    {error}
                </span>
            )}
        </span>
    );
}
