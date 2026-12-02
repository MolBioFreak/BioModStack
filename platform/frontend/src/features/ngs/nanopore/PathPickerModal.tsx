import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import { fetchFiles } from '../../../lib/api';
import { matchesPathFilter, normalizeBrowserPath, parentBrowserPath } from './helpers';
import { type PathPickerState } from './types';

interface PathPickerModalProps {
    pathPicker: PathPickerState;
    initialPath: string;
    onSelect: (path: string) => void;
    onClose: () => void;
}

export function PathPickerModal({ pathPicker, initialPath, onSelect, onClose }: PathPickerModalProps) {
    const [browserPath, setBrowserPath] = useState<string>(initialPath);

    const { data: browserData, isLoading: browserLoading } = useQuery({
        queryKey: ['files', browserPath, pathPicker.field, pathPicker.mode, pathPicker.filter],
        queryFn: () => fetchFiles(browserPath),
    });

    const browserEntries = browserData?.data?.entries ?? [];
    const normalizedBrowserPath = normalizeBrowserPath(browserPath);
    const canSelectCurrentDirectory = pathPicker.mode === 'directory' && normalizedBrowserPath !== '/';

    return (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4">
            <div className="w-full max-w-4xl h-[80vh] bg-[var(--bg-secondary)] border border-[var(--border-primary)] rounded-xl flex flex-col shadow-2xl">
                <div className="px-4 py-3 border-b border-[var(--border-primary)] flex items-center justify-between">
                    <div>
                        <h2 className="text-base font-semibold text-[var(--text-primary)]">{pathPicker.title}</h2>
                        <p className="text-xs text-[var(--text-secondary)]">
                            {pathPicker.mode === 'directory' ? 'Choose directory' : 'Choose file'}
                        </p>
                    </div>
                    <button
                        onClick={onClose}
                        className="p-1 rounded text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors"
                        aria-label="Close path picker"
                    >
                        <svg className="w-5 h-5" viewBox="0 0 20 20" fill="currentColor">
                            <path fillRule="evenodd" d="M4.22 4.22a.75.75 0 011.06 0L10 8.94l4.72-4.72a.75.75 0 111.06 1.06L11.06 10l4.72 4.72a.75.75 0 11-1.06 1.06L10 11.06l-4.72 4.72a.75.75 0 11-1.06-1.06L8.94 10 4.22 5.28a.75.75 0 010-1.06z" clipRule="evenodd" />
                        </svg>
                    </button>
                </div>

                <div className="px-4 py-2 border-b border-[var(--border-primary)] flex items-center gap-2">
                    <button
                        onClick={() => setBrowserPath(parentBrowserPath(browserPath))}
                        disabled={normalizedBrowserPath === '/'}
                        className="px-2.5 py-1.5 rounded border border-[var(--border-primary)] text-sm text-[var(--text-primary)] disabled:opacity-50 disabled:cursor-not-allowed hover:bg-[var(--bg-tertiary)] transition-colors"
                    >
                        Up
                    </button>
                    <div className="flex-1 text-xs text-[var(--text-secondary)]">Browse the approved input library</div>
                    {canSelectCurrentDirectory && (
                        <button
                            onClick={() => onSelect(normalizedBrowserPath)}
                            className="px-2.5 py-1.5 rounded border border-[var(--accent-secondary)] text-sm text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors"
                        >
                            Select Folder
                        </button>
                    )}
                </div>

                <div className="flex-1 overflow-auto p-2">
                    {browserLoading ? (
                        <div className="h-full flex items-center justify-center text-sm text-[var(--text-secondary)]">
                            Loading files...
                        </div>
                    ) : browserEntries.length === 0 ? (
                        <div className="h-full flex items-center justify-center text-sm text-[var(--text-secondary)]">
                            No files found in this location.
                        </div>
                    ) : (
                        <div className="space-y-1">
                            {browserEntries.map((entry: UntypedApiValue) => {
                                const isDirectory = Boolean(entry.is_directory);
                                const isSelectable = pathPicker.mode === 'directory'
                                    ? isDirectory
                                    : (!isDirectory && matchesPathFilter(entry.name, pathPicker.filter));

                                return (
                                    <div
                                        key={entry.path}
                                        onClick={() => {
                                            if (isDirectory) {
                                                setBrowserPath(normalizeBrowserPath(entry.path));
                                                return;
                                            }
                                            if (isSelectable) {
                                                onSelect(entry.path);
                                            }
                                        }}
                                        className={`flex items-center gap-3 px-3 py-2 rounded border transition-colors ${isDirectory
                                            ? 'border-[var(--border-primary)] hover:bg-[var(--bg-tertiary)] cursor-pointer'
                                            : isSelectable
                                                ? 'border-[var(--border-primary)] hover:bg-[var(--bg-tertiary)] cursor-pointer'
                                                : 'border-transparent opacity-50 cursor-default'
                                            }`}
                                    >
                                        <svg className={`w-4 h-4 flex-shrink-0 ${isDirectory ? 'text-[var(--text-action)]' : 'text-[var(--text-secondary)]'}`} viewBox="0 0 20 20" fill="currentColor">
                                            {isDirectory ? (
                                                <path d="M2 5.25A2.25 2.25 0 014.25 3h3.38a2.25 2.25 0 011.59.66l.47.47a.75.75 0 00.53.22h5.5A2.25 2.25 0 0118 6.6v7.15A2.25 2.25 0 0115.75 16H4.25A2.25 2.25 0 012 13.75v-8.5z" />
                                            ) : (
                                                <path fillRule="evenodd" d="M4.5 2.75A1.75 1.75 0 002.75 4.5v11A1.75 1.75 0 004.5 17.25h11a1.75 1.75 0 001.75-1.75V7.56a1.75 1.75 0 00-.51-1.24l-2.8-2.8a1.75 1.75 0 00-1.24-.52H4.5zm7.75 1.8v2.2c0 .41.34.75.75.75h2.2l-2.95-2.95z" clipRule="evenodd" />
                                            )}
                                        </svg>
                                        <div className="min-w-0 flex-1">
                                            <div className="text-sm text-[var(--text-primary)] truncate">{entry.name}</div>
                                        </div>
                                        {isSelectable && (
                                            <button
                                                onClick={(e) => {
                                                    e.stopPropagation();
                                                    onSelect(entry.path);
                                                }}
                                                className="px-2 py-1 rounded border border-[var(--border-primary)] text-xs text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors"
                                            >
                                                Select
                                            </button>
                                        )}
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </div>

                <div className="px-4 py-2 border-t border-[var(--border-primary)] text-xs text-[var(--text-secondary)] flex items-center justify-between">
                    <span>
                        {pathPicker.mode === 'file'
                            ? (pathPicker.filter === 'unknown'
                                ? 'File selection enabled.'
                                : `Showing selectable ${pathPicker.filter.toUpperCase()} files.`)
                            : 'Directory selection enabled.'}
                    </span>
                    <button
                        onClick={onClose}
                        className="px-2.5 py-1 rounded border border-[var(--border-primary)] hover:bg-[var(--bg-tertiary)] text-[var(--text-primary)] transition-colors"
                    >
                        Cancel
                    </button>
                </div>
            </div>
        </div>
    );
}
