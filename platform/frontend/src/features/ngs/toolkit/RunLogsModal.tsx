import type { JobLogs } from '../../../lib/api';
import type { LogTab } from './types';

interface RunLogsModalProps {
    logsLoading: boolean;
    logsData: JobLogs | null;
    activeLogTab: LogTab;
    setActiveLogTab: (tab: LogTab) => void;
    onClose: () => void;
}

const LOG_TABS: { id: LogTab; label: string }[] = [
    { id: 'parsed', label: 'Parsed Error' },
    { id: 'command', label: 'Command Log' },
    { id: 'stderr', label: 'stderr' },
    { id: 'nextflow', label: 'Nextflow Log' },
];

export function RunLogsModal({
    logsLoading,
    logsData,
    activeLogTab,
    setActiveLogTab,
    onClose,
}: RunLogsModalProps) {
    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-black/70 backdrop-blur-sm">
            <div className="bg-[var(--bg-secondary)] border border-[var(--border-primary)] rounded-xl shadow-2xl w-full max-w-5xl max-h-[80vh] flex flex-col">
                <div className="flex items-center justify-between px-6 py-4 border-b border-[var(--border-primary)]">
                    <div>
                        <h2 className="text-xl font-semibold text-[var(--text-primary)]">Nanopore Run Logs</h2>
                        {logsData && (
                            <p className="text-sm text-[var(--text-secondary)] mt-1">
                                {logsData.job_name} • Exit code: {logsData.exit_code ?? 'N/A'}
                            </p>
                        )}
                    </div>
                    <button
                        onClick={onClose}
                        className="text-[var(--text-secondary)] hover:text-[var(--text-primary)] text-2xl font-light transition-colors"
                    >
                        ×
                    </button>
                </div>

                <div className="flex border-b border-[var(--border-primary)] px-4">
                    {LOG_TABS.map((tab) => (
                        <button
                            key={tab.id}
                            onClick={() => setActiveLogTab(tab.id)}
                            className={`px-4 py-3 text-sm font-medium transition-colors ${activeLogTab === tab.id
                                ? 'border-b-2 -mb-px'
                                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                }`}
                            style={activeLogTab === tab.id ? { color: 'var(--accent-secondary)', borderColor: 'var(--accent-secondary)' } : undefined}
                        >
                            {tab.label}
                        </button>
                    ))}
                </div>

                <div className="flex-1 overflow-auto p-4 min-h-[300px]">
                    {logsLoading ? (
                        <div className="flex items-center justify-center h-full text-[var(--text-secondary)]">
                            Loading logs...
                        </div>
                    ) : !logsData ? (
                        <div className="flex items-center justify-center h-full text-[var(--text-secondary)]">
                            Failed to load logs
                        </div>
                    ) : (
                        <pre className="text-sm text-[var(--text-secondary)] font-mono whitespace-pre-wrap break-words">
                            {activeLogTab === 'parsed' && (
                                logsData.parsed_error || <span className="text-[var(--text-secondary)] italic">No specific error extracted</span>
                            )}
                            {activeLogTab === 'command' && (
                                logsData.command_log || <span className="text-[var(--text-secondary)] italic">No command log available</span>
                            )}
                            {activeLogTab === 'stderr' && (
                                logsData.command_err || <span className="text-[var(--text-secondary)] italic">No stderr output</span>
                            )}
                            {activeLogTab === 'nextflow' && (
                                logsData.nextflow_log || <span className="text-[var(--text-secondary)] italic">No Nextflow log available</span>
                            )}
                        </pre>
                    )}
                </div>

                <div className="flex justify-end px-6 py-4 border-t border-[var(--border-primary)]">
                    <button
                        onClick={onClose}
                        className="px-4 py-2 bg-[var(--bg-tertiary)] hover:bg-[var(--bg-primary)] text-[var(--text-primary)] rounded-lg transition-colors"
                    >
                        Close
                    </button>
                </div>
            </div>
        </div>
    );
}
