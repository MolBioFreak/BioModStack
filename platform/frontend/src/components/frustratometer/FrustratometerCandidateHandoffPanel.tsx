import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import type { Job } from '../../lib/api';
import {
    cloneDefaultFrustratometerSettings,
    handoffFrustratometerCandidate,
    inspectFrustratometerOwned,
    type FrustratometerSettings,
    type FrustratometerSourceInspection,
} from '../../lib/frustratometerApi';
import { ExecutionTargetPicker } from '../ExecutionTargetPicker';
import { ModelDocumentationLinks } from '../ModelDocumentationLinks';
import FrustratometerSettingsPanel from './FrustratometerSettingsPanel';

export interface FrustratometerCandidateHandoffPanelProps {
    sourceJobId?: string | null;
    designId?: string | null;
    structurePath?: string | null;
    launchContextId?: string | null;
    initialSettings?: FrustratometerSettings;
    onOpenJob?: (jobId: string) => void;
}

export function FrustratometerCandidateHandoffPanel({
    sourceJobId,
    designId,
    structurePath: defaultStructurePath,
    launchContextId,
    initialSettings,
    onOpenJob,
}: FrustratometerCandidateHandoffPanelProps) {
    const [structurePath, setStructurePath] = useState(defaultStructurePath ?? '');
    const [jobName, setJobName] = useState('');
    const [executionTargetId, setExecutionTargetId] = useState<string | null>(null);
    const [settings, setSettings] = useState<FrustratometerSettings>(() =>
        initialSettings ? { ...initialSettings, modes: [...initialSettings.modes] } : cloneDefaultFrustratometerSettings(),
    );
    const [inspection, setInspection] = useState<FrustratometerSourceInspection | null>(null);

    const inspectMutation = useMutation({
        mutationFn: (path: string) => inspectFrustratometerOwned(path),
        onSuccess: setInspection,
    });

    const handoffMutation = useMutation<Job, Error>({
        mutationFn: () => handoffFrustratometerCandidate({
            source_job_id: sourceJobId ?? null,
            design_id: designId ?? null,
            structure_path: designId ? null : (structurePath.trim() || null),
            settings,
            job_name: jobName.trim() || null,
            execution_target_id: executionTargetId,
            launch_context_id: launchContextId ?? null,
        }),
    });

    const canSubmit = Boolean(designId || structurePath.trim());

    return (
        <div className="space-y-3" data-frustratometer-candidate-handoff>
            <ModelDocumentationLinks topics={['pytorch_frustratometer']} compact />
            {!designId && (
                <div className="flex flex-wrap items-end gap-2">
                    <label className="flex-1 text-xs text-slate-300">
                        Candidate structure path (.pdb / .cif)
                        <input
                            type="text"
                            value={structurePath}
                            onChange={(e) => {
                                setStructurePath(e.target.value);
                                setInspection(null);
                            }}
                            placeholder="/path/to/candidate.pdb"
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 font-mono text-xs text-slate-100"
                        />
                    </label>
                    <button
                        type="button"
                        disabled={!structurePath.trim() || inspectMutation.isPending}
                        onClick={() => inspectMutation.mutate(structurePath.trim())}
                        className="rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-200 hover:border-cyan-500/60 disabled:opacity-40"
                    >
                        {inspectMutation.isPending ? 'Inspecting…' : 'Inspect'}
                    </button>
                </div>
            )}

            <label className="block max-w-md text-xs text-slate-300">
                Job name (optional)
                <input
                    type="text"
                    value={jobName}
                    onChange={(e) => setJobName(e.target.value)}
                    placeholder="Candidate frustration analysis"
                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-1.5 text-xs text-slate-100"
                />
            </label>

            <FrustratometerSettingsPanel
                value={settings}
                onChange={setSettings}
                availableChains={inspection?.chains}
                compact
                title="Candidate handoff settings"
            />

            <ExecutionTargetPicker value={executionTargetId} onChange={setExecutionTargetId} />

            <div className="flex flex-wrap items-center gap-3">
                <button
                    type="button"
                    disabled={!canSubmit || handoffMutation.isPending}
                    onClick={() => handoffMutation.mutate()}
                    className="rounded-lg border border-cyan-500/60 bg-cyan-500/15 px-4 py-2 text-xs font-semibold text-cyan-100 hover:bg-cyan-500/25 disabled:opacity-40"
                >
                    {handoffMutation.isPending ? 'Queueing handoff…' : 'Run frustration analysis'}
                </button>
                {handoffMutation.isError && (
                    <span role="alert" className="text-xs text-rose-300">{handoffMutation.error.message}</span>
                )}
                {handoffMutation.data && (
                    <span role="status" className="text-xs text-emerald-300">
                        Queued job <span className="font-mono">{handoffMutation.data.id}</span>
                        {onOpenJob && (
                            <button
                                type="button"
                                onClick={() => onOpenJob(handoffMutation.data!.id)}
                                className="ml-2 underline"
                            >
                                Open results
                            </button>
                        )}
                    </span>
                )}
            </div>
        </div>
    );
}

export default FrustratometerCandidateHandoffPanel;
