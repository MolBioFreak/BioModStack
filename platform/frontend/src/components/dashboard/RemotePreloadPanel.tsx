import { useState } from 'react';
import { IndependentProvisionPanel } from './IndependentProvisionPanel';
import { PagedArtifactDetails } from './PagedArtifactDetails';
import { isAxiosError } from 'axios';
import { formatBinaryBytes } from '../telemetryCards';
import { useIsMutating, useMutation, useQueryClient } from '@tanstack/react-query';
import { preloadExecutionTarget, activeExecutionTargetJobIds, provisionSelectionLabel, type ExecutionTarget } from '../../lib/api';

interface Props {
  target: ExecutionTarget;
  jobs: Array<{ id: string; model_id: string; name?: string | null }>;
  onChanged: () => void | Promise<unknown>;
}

/** Cache preparation is operator initiated; polling never sends a POST. */
export function RemotePreloadPanel({ target, jobs, onChanged }: Props) {
  const [jobId, setJobId] = useState('');
  // A closed optional menu must not fetch catalogs/inventory for every worker.
  // Retain the chooser after first opening so collapsing preserves its draft.
  const [preparationOpened, setPreparationOpened] = useState(false);
  const [preparationVisible, setPreparationVisible] = useState(false);
  const queryClient = useQueryClient();
  const mutationKey = ['remote-preload', target.id];
  const activePreloads = useIsMutating({ mutationKey });
  const mutation = useMutation({
    mutationKey,
    mutationFn: (recipeId: string) => preloadExecutionTarget(target.id, recipeId),
    retry: false, // Admission and retry always require an explicit operator click.
    onSettled: () => onChanged(),
  });
  const error = isAxiosError(mutation.error) && typeof mutation.error.response?.data?.detail === 'string'
    ? mutation.error.response.data.detail : mutation.error?.message;
  const preload = target.preload;
  const activeJobIds = activeExecutionTargetJobIds(target);
  const jobProgress = target.job_progress ?? (target.active_job_ids === undefined && target.progress ? [target.progress] : []);
  const busy = mutation.isPending || activePreloads > 0 || preload?.recovery_required || ['checking', 'transferring', 'verifying', 'cancelling', 'recovery_blocked'].includes(preload?.phase ?? '');
  const validRecipe = jobs.some(job => job.id === jobId);
  // Retries share a name and model: list the first (newest) of each once, plus the current choice.
  const seen = new Set<string>();
  const uniqueRecipes = jobs.filter(job => {
    const key = `${job.name ?? job.id}\u0000${job.model_id}`;
    if (seen.has(key) && job.id !== jobId) return false;
    seen.add(key);
    return true;
  });
  const canPreload = target.active && target.state === 'ready' && !busy;
  // Settled downloads fold into the summary line; anything in flight or failed stays visible.
  const preloadNeedsAttention = !!preload && (busy || preload.phase === 'failed' || !!preload.recovery_required);
  const preloadSummary = preload
    ? ` · ${preload.phase === 'source_download_ready' ? 'Downloads complete' : preload.phase} · ${preload.artifact_summary.verified_count} of ${preload.artifact_summary.total_count} artifacts complete or cached`
    : '';
  function submit() {
    if (!validRecipe || !canPreload || queryClient.isMutating({ mutationKey }) > 0) return;
    mutation.mutate(jobId);
  }
  const preloadStatus = preload && <div role="status" aria-label="Preload progress" className="text-sm">
      <p>{preload.message}</p>
      <p title="Counts completed files only; live transfer bytes and rate are not reported.">{preload.artifact_summary.verified_count} of {preload.artifact_summary.total_count} artifacts complete or cached · {formatBinaryBytes(preload.artifact_summary.verified_bytes)} of {formatBinaryBytes(preload.artifact_summary.total_bytes)}</p>
      {!preload.selection && <>
        <PagedArtifactDetails targetId={target.id} operationId={preload.operation_id} collection="progress" count={preload.artifact_summary.total_count} sequence={preload.sequence} />
        <PagedArtifactDetails targetId={target.id} operationId={preload.operation_id} collection="cached" count={preload.cached_artifact_count} sequence={preload.sequence} />
      </>}
      {preload.artifact && <p className="break-all font-mono">{preload.artifact}</p>}
      <p className="text-xs text-[var(--text-muted)]">{preload.selection ? `${preload.selection.kind} ${provisionSelectionLabel(preload.selection)}` : `Recipe ${preload.job_id}`} · Source {preload.source_revision.slice(0, 12)} · Updated {preload.updated_at}</p>
    </div>;
  return <section aria-label="Remote preload and activity" className="mb-3 space-y-2 rounded-lg border border-[var(--border-primary)] px-3 py-1.5">
    <details onToggle={event => { setPreparationVisible(event.currentTarget.open); if (event.currentTarget.open) setPreparationOpened(true); }}>
      <summary className="cursor-pointer rounded py-1 text-sm font-medium focus-visible:outline focus-visible:outline-2" title="Optional dependency downloads (workflows, models, images)">
        Prepare worker <span className="font-normal text-[var(--text-muted)]">{preload ? preloadSummary : '— optional dependency downloads (workflows, models, images)'}</span>
      </summary>
      <div className="mt-3 space-y-3 pb-2">
    {!preloadNeedsAttention && preloadStatus}
    {preparationOpened && <IndependentProvisionPanel target={target} onChanged={onChanged} inventoryVisible={preparationVisible} />}
    <details className="rounded-xl border border-[var(--border-primary)] p-3">
    <summary className="cursor-pointer text-sm font-medium" title="Use a saved Job as the exact dependency recipe. This does not submit a Job or transfer biological inputs, results, or secrets. Downloads ready does not mean scientific Ready.">Match a saved Job's dependencies</summary>
    <div className="mt-2 space-y-2">
    <label className="block text-sm">Saved Job recipe
      <select aria-label="Saved Job recipe" value={jobId} disabled={busy} onChange={event => setJobId(event.target.value)} className="mt-1 block w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2">
        <option value="">Select a saved Job</option>
        {uniqueRecipes.map(job => <option key={job.id} value={job.id}>{job.name || job.id} — {job.model_id}</option>)}
      </select>
    </label>
    <button type="button" disabled={!canPreload || !validRecipe} onClick={() => void submit()} className="rounded border border-[var(--border-primary)] px-3 py-1.5 text-sm disabled:opacity-50">
      {busy ? 'Preloading…' : preload?.phase === 'failed' ? 'Retry preload' : 'Preload selected worker'}
    </button>
    </div>
    </details>
    {activeJobIds.length > 0 && <div role="status" aria-label="Worker activity" className="space-y-2 text-sm">
      {activeJobIds.length > 1 && <p>{activeJobIds.length} active Jobs · shared VRAM scheduling</p>}
      {activeJobIds.map(jobId => {
        const progress = jobProgress.find(item => item.job_id === jobId);
        return <div key={jobId}>
          <p>{progress?.message ?? 'Awaiting worker progress'}</p>
          {progress?.artifact && <p className="break-all font-mono">{progress.artifact}</p>}
          {progress?.activity && <p>{progress.activity.stage}: {progress.activity.state}</p>}
          <p className="text-xs text-[var(--text-muted)]">Job {jobId}{progress && ` · Updated ${progress.updated_at}`}</p>
        </div>;
      })}
    </div>}
      </div>
    </details>
    {error && <p role="alert" className="text-sm text-[var(--error)]">{error}</p>}
    {preloadNeedsAttention && preloadStatus}
  </section>;
}
