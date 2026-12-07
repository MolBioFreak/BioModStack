import { buildSandboxedReportHtml } from './ontRunReportHelpers';
import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
    fetchOntHardwareCheckReport,
    fetchOntPositionMinknowRunReport,
    fetchOntRunReport,
} from '../../lib/api';

export type OntReportModalTarget =
    | { kind: 'bms'; runId: string; title?: string }
    | { kind: 'minknow'; position: string; minknowRunId: string; title?: string }
    | { kind: 'hardware_check'; checkId: string; title?: string };

export interface OntRunReportModalProps {
    target: OntReportModalTarget | null;
    onClose: () => void;
}

function extractError(error: unknown): string {
    if (error && typeof error === 'object') {
        const resp = (error as { response?: { data?: { detail?: unknown } } }).response;
        const detail = resp?.data?.detail;
        if (typeof detail === 'string') return detail;
        if (detail && typeof detail === 'object' && typeof (detail as { message?: unknown }).message === 'string') {
            return (detail as { message: string }).message;
        }
        if (error instanceof Error) return error.message;
    }
    return 'Report could not be retrieved from MinKNOW.';
}

function prettyJson(raw: string): string {
    try {
        return JSON.stringify(JSON.parse(raw), null, 2);
    } catch {
        return raw;
    }
}

function looksLikeHtml(text: string): boolean {
    const trimmed = text.trimStart().slice(0, 200).toLowerCase();
    return trimmed.startsWith('<!doctype html') || trimmed.startsWith('<html') || trimmed.includes('<body');
}

export default function OntRunReportModal({ target, onClose }: OntRunReportModalProps) {
    const [format, setFormat] = useState<'html' | 'json'>('html');

    useEffect(() => {
        setFormat('html');
    }, [target]);

    useEffect(() => {
        if (!target) return;
        const onKey = (event: KeyboardEvent) => {
            if (event.key === 'Escape') onClose();
        };
        window.addEventListener('keydown', onKey);
        return () => window.removeEventListener('keydown', onKey);
    }, [target, onClose]);

    const queryKey = useMemo(() => {
        if (!target) return ['ont-report', 'none'];
        if (target.kind === 'bms') return ['ont-report', 'bms', target.runId, format];
        if (target.kind === 'minknow') return ['ont-report', 'minknow', target.position, target.minknowRunId, format];
        return ['ont-report', 'hardware_check', target.checkId];
    }, [target, format]);

    const reportQuery = useQuery({
        queryKey,
        enabled: target !== null,
        retry: false,
        queryFn: async () => {
            if (!target) throw new Error('No report target selected');
            if (target.kind === 'bms') {
                const res = await fetchOntRunReport(target.runId, format);
                return { format: res.data.format ?? format, content: res.data.content };
            }
            if (target.kind === 'minknow') {
                const res = await fetchOntPositionMinknowRunReport(target.position, target.minknowRunId, format);
                return { format: res.data.format ?? format, content: res.data.content };
            }
            const res = await fetchOntHardwareCheckReport(target.checkId);
            if (typeof res.data === 'string') {
                return { format: looksLikeHtml(res.data) ? ('html' as const) : ('json' as const), content: res.data };
            }
            const content = res.data.content ?? '';
            const detected = res.data.format === 'html' || looksLikeHtml(content) ? ('html' as const) : ('json' as const);
            return { format: detected, content };
        },
    });

    if (!target) return null;

    const modalTitle = target.title ?? (
        target.kind === 'bms'
            ? `MinKNOW Run Report · ${target.runId}`
            : target.kind === 'minknow'
                ? `MinKNOW Run Report · ${target.minknowRunId}`
                : `Hardware Check Report · ${target.checkId}`
    );

    const content = reportQuery.data?.content ?? '';
    const effectiveFormat = reportQuery.data?.format ?? format;
    const isHtml = effectiveFormat === 'html' && looksLikeHtml(content);
    const sandboxedHtml = isHtml ? buildSandboxedReportHtml(content) : '';

    const handleDownload = () => {
        if (!content) return;
        const ext = isHtml ? 'html' : effectiveFormat === 'json' ? 'json' : 'txt';
        const mime = isHtml ? 'text/html;charset=utf-8' : effectiveFormat === 'json' ? 'application/json;charset=utf-8' : 'text/plain;charset=utf-8';
        const blob = new Blob([effectiveFormat === 'json' && !isHtml ? prettyJson(content) : content], { type: mime });
        const url = URL.createObjectURL(blob);
        const anchor = document.createElement('a');
        const idSlug = target.kind === 'bms'
            ? target.runId
            : target.kind === 'minknow'
                ? target.minknowRunId
                : target.checkId;
        anchor.href = url;
        anchor.download = `minknow-report-${idSlug.replace(/[^A-Za-z0-9._-]/g, '_')}.${ext}`;
        document.body.appendChild(anchor);
        anchor.click();
        anchor.remove();
        URL.revokeObjectURL(url);
    };

    return (
        <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-[1px]"
            role="dialog"
            aria-modal="true"
            aria-label={modalTitle}
            onClick={(event) => {
                if (event.target === event.currentTarget) onClose();
            }}
        >
            <div className="flex max-h-[92vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-[var(--border-primary)] bg-[var(--bg-secondary)] shadow-2xl">
                <div className="flex flex-wrap items-center justify-between gap-3 border-b border-[var(--border-primary)] px-5 py-3.5">
                    <div>
                        <h3 className="text-base font-semibold text-[var(--text-primary)]">{modalTitle}</h3>
                        <p className="text-xs text-[var(--text-secondary)]">
                            Official report generated by MinKNOW (rendered in a sandboxed viewer).
                        </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                        {target.kind !== 'hardware_check' ? (
                            <div className="flex rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] p-0.5 text-xs" role="tablist" aria-label="Report format">
                                <button
                                    type="button"
                                    role="tab"
                                    aria-selected={format === 'html'}
                                    onClick={() => setFormat('html')}
                                    className={`rounded-md px-2.5 py-1 font-medium transition ${
                                        format === 'html'
                                            ? 'bg-[var(--accent-primary)] text-[var(--text-on-accent)]'
                                            : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                    }`}
                                >
                                    HTML Report
                                </button>
                                <button
                                    type="button"
                                    role="tab"
                                    aria-selected={format === 'json'}
                                    onClick={() => setFormat('json')}
                                    className={`rounded-md px-2.5 py-1 font-medium transition ${
                                        format === 'json'
                                            ? 'bg-[var(--accent-primary)] text-[var(--text-on-accent)]'
                                            : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                    }`}
                                >
                                    JSON Data
                                </button>
                            </div>
                        ) : null}
                        <button
                            type="button"
                            disabled={!content || reportQuery.isLoading}
                            onClick={handleDownload}
                            className="rounded-lg border border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] px-3 py-1.5 text-xs font-semibold text-[var(--accent-primary)] hover:bg-[color-mix(in_srgb,var(--accent-primary)_10%,transparent)] disabled:opacity-50"
                        >
                            Download {isHtml ? 'HTML' : effectiveFormat.toUpperCase()}
                        </button>
                        <button
                            type="button"
                            onClick={onClose}
                            aria-label="Close report modal"
                            className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)] hover:text-[var(--text-primary)]"
                        >
                            Close
                        </button>
                    </div>
                </div>

                <div className="flex-1 overflow-auto bg-[var(--bg-primary)] p-4">
                    {reportQuery.isLoading ? (
                        <div className="flex h-64 items-center justify-center text-sm text-[var(--text-secondary)]">
                            Generating official MinKNOW report…
                        </div>
                    ) : reportQuery.isError ? (
                        <div className="space-y-3 rounded-xl border border-[color-mix(in_srgb,var(--warning)_40%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] p-4 text-xs text-[var(--warning)]">
                            <p>{extractError(reportQuery.error)}</p>
                            <button
                                type="button"
                                onClick={() => void reportQuery.refetch()}
                                className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-1.5 font-semibold text-[var(--text-primary)]"
                            >
                                Retry
                            </button>
                        </div>
                    ) : !content ? (
                        <div className="flex h-64 items-center justify-center text-sm text-[var(--text-secondary)]">
                            MinKNOW returned an empty report for this run.
                        </div>
                    ) : isHtml ? (
                        <iframe
                            title={modalTitle}
                            srcDoc={sandboxedHtml}
                            sandbox="allow-scripts"
                            referrerPolicy="no-referrer"
                            className="h-[72vh] w-full rounded-lg border border-[var(--border-primary)] bg-white"
                        />
                    ) : (
                        <pre className="max-h-[72vh] overflow-auto rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-4 font-mono text-xs leading-relaxed text-[var(--text-primary)]">
                            {prettyJson(content)}
                        </pre>
                    )}
                </div>
            </div>
        </div>
    );
}
