import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import type { Job } from '../../lib/api';
import {
    cloneDefaultFrustratometerSettings,
    inspectFrustratometerOwned,
    inspectFrustratometerUpload,
    submitFrustratometerOwned,
    submitFrustratometerUpload,
    validateFrustratometerSettings,
    type FrustratometerSettings,
    type FrustratometerSourceInspection,
} from '../../lib/frustratometerApi';
import { ExecutionTargetPicker } from '../ExecutionTargetPicker';
import { ModelDocumentationLinks } from '../ModelDocumentationLinks';
import FrustratometerSettingsPanel from './FrustratometerSettingsPanel';

export interface FrustratometerUploadPanelProps {
    onOpenJob?: (jobId: string) => void;
}

export function FrustratometerUploadPanel({ onOpenJob }: FrustratometerUploadPanelProps) {
    const [sourceKind, setSourceKind] = useState<'upload' | 'owned'>('upload');
    const [file, setFile] = useState<File | null>(null);
    const [ownedPath, setOwnedPath] = useState('');
    const [jobName, setJobName] = useState('');
    const [executionTargetId, setExecutionTargetId] = useState<string | null>(null);
    const [settings, setSettings] = useState<FrustratometerSettings>(() => cloneDefaultFrustratometerSettings());
    const [inspection, setInspection] = useState<FrustratometerSourceInspection | null>(null);
    const [inspectError, setInspectError] = useState<string | null>(null);

    const inspectUploadMutation = useMutation({
        mutationFn: (selectedFile: File) => inspectFrustratometerUpload(selectedFile),
        onSuccess: (info) => {
            setInspection(info);
            setInspectError(null);
        },
        onError: (err) => {
            setInspection(null);
            setInspectError(err instanceof Error ? err.message : 'Unable to inspect structure.');
        },
    });

    const inspectOwnedMutation = useMutation({
        mutationFn: (path: string) => inspectFrustratometerOwned(path),
        onSuccess: (info) => {
            setInspection(info);
            setInspectError(null);
        },
        onError: (err) => {
            setInspection(null);
            setInspectError(err instanceof Error ? err.message : 'Unable to inspect structure path.');
        },
    });

    const submitMutation = useMutation<Job, Error>({
        mutationFn: async () => {
            await validateFrustratometerSettings(settings);
            if (sourceKind === 'upload') {
                if (!file) throw new Error('Select a PDB or mmCIF structure first.');
                return submitFrustratometerUpload(file, {
                    settings,
                    job_name: jobName.trim() || null,
                    execution_target_id: executionTargetId,
                });
            }
            if (!ownedPath.trim()) throw new Error('Enter a BMS-owned structure path first.');
            return submitFrustratometerOwned(ownedPath.trim(), {
                settings,
                job_name: jobName.trim() || null,
                execution_target_id: executionTargetId,
            });
        },
    });

    const canSubmit = sourceKind === 'upload' ? Boolean(file) : Boolean(ownedPath.trim());

    return (
        <section
            aria-label="PyTorch Frustratometer standalone analysis"
            className="rounded-xl border border-cyan-500/30 bg-cyan-950/15 p-4 space-y-4"
            data-frustratometer-upload-panel
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h2 className="text-sm font-semibold text-cyan-100">PyTorch Frustratometer analysis</h2>
                    <p className="mt-0.5 text-xs text-slate-400">
                        Run AWSEM single-residue, mutational, configurational, or smooth frustration on an uploaded or BMS-owned PDB/mmCIF structure.
                    </p>
                </div>
                <div className="flex items-center gap-1.5 text-xs">
                    <button
                        type="button"
                        aria-pressed={sourceKind === 'upload'}
                        onClick={() => {
                            setSourceKind('upload');
                            setInspection(null);
                            setInspectError(null);
                            submitMutation.reset();
                        }}
                        className={`rounded-md border px-2.5 py-1 font-medium ${
                            sourceKind === 'upload'
                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                : 'border-slate-700 text-slate-400 hover:text-slate-200'
                        }`}
                    >
                        Upload file
                    </button>
                    <button
                        type="button"
                        aria-pressed={sourceKind === 'owned'}
                        onClick={() => {
                            setSourceKind('owned');
                            setInspection(null);
                            setInspectError(null);
                            submitMutation.reset();
                        }}
                        className={`rounded-md border px-2.5 py-1 font-medium ${
                            sourceKind === 'owned'
                                ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                : 'border-slate-700 text-slate-400 hover:text-slate-200'
                        }`}
                    >
                        Owned path
                    </button>
                </div>
            </div>
            <ModelDocumentationLinks topics={['pytorch_frustratometer']} compact />

            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                {sourceKind === 'upload' ? (
                    <label className="block text-xs text-slate-300">
                        Structure file (.pdb, .cif, .mmcif, .ent)
                        <input
                            type="file"
                            accept=".pdb,.cif,.mmcif,.ent"
                            onChange={(e) => {
                                const picked = e.target.files?.[0] ?? null;
                                setFile(picked);
                                setInspection(null);
                                setInspectError(null);
                                submitMutation.reset();
                                if (picked) {
                                    inspectUploadMutation.mutate(picked);
                                }
                            }}
                            className="mt-1 block w-full text-xs text-slate-300"
                        />
                    </label>
                ) : (
                    <div className="space-y-1.5">
                        <label className="block text-xs text-slate-300">
                            Owned structure path
                            <div className="mt-1 flex gap-2">
                                <input
                                    type="text"
                                    value={ownedPath}
                                    onChange={(e) => {
                                        setOwnedPath(e.target.value);
                                        setInspection(null);
                                        setInspectError(null);
                                        submitMutation.reset();
                                    }}
                                    placeholder="/path/to/structure.pdb or .cif"
                                    className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100"
                                />
                                <button
                                    type="button"
                                    disabled={!ownedPath.trim() || inspectOwnedMutation.isPending}
                                    onClick={() => inspectOwnedMutation.mutate(ownedPath.trim())}
                                    className="shrink-0 rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-200 hover:border-cyan-500/60 disabled:opacity-40"
                                >
                                    {inspectOwnedMutation.isPending ? 'Inspecting…' : 'Inspect'}
                                </button>
                            </div>
                        </label>
                    </div>
                )}

                <label className="block text-xs text-slate-300">
                    Job name (optional)
                    <input
                        type="text"
                        value={jobName}
                        onChange={(e) => setJobName(e.target.value)}
                        placeholder="PyTorch Frustratometer analysis"
                        className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100"
                    />
                </label>
            </div>

            {inspection && (
                <div className="rounded-lg border border-slate-800 bg-slate-950/60 px-3 py-2 text-xs text-slate-300">
                    Inspected <span className="font-mono text-cyan-200">{inspection.filename}</span> ({inspection.format.toUpperCase()}): {inspection.residue_count} residues across chains {inspection.chains.join(', ') || 'none'}.
                </div>
            )}
            {inspectError && (
                <div role="alert" className="text-xs text-rose-300">{inspectError}</div>
            )}

            <FrustratometerSettingsPanel
                value={settings}
                onChange={setSettings}
                availableChains={inspection?.chains}
                compact
            />

            <ExecutionTargetPicker value={executionTargetId} onChange={setExecutionTargetId} />

            <div className="flex flex-wrap items-center gap-3">
                <button
                    type="button"
                    disabled={!canSubmit || submitMutation.isPending}
                    onClick={() => submitMutation.mutate()}
                    className="rounded-lg border border-cyan-400/60 bg-cyan-500/15 px-4 py-2 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/25 disabled:opacity-40"
                >
                    {submitMutation.isPending ? 'Queueing analysis…' : 'Run PyTorch Frustratometer'}
                </button>
                {submitMutation.isError && (
                    <span role="alert" className="text-xs text-rose-300">
                        {submitMutation.error.message}
                    </span>
                )}
                {submitMutation.data && (
                    <span role="status" className="text-xs text-emerald-200">
                        Queued job <span className="font-mono">{submitMutation.data.id}</span>
                        {onOpenJob && (
                            <button
                                type="button"
                                onClick={() => onOpenJob(submitMutation.data!.id)}
                                className="ml-2 underline"
                            >
                                Open results
                            </button>
                        )}
                    </span>
                )}
            </div>
        </section>
    );
}

export default FrustratometerUploadPanel;
