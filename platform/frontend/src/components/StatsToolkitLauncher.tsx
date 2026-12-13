import { useCallback, useEffect, useLayoutEffect, useMemo, useRef } from 'react';
import { getAllProjectHub } from '../features/projectAnalytics/projectAnalyticsApi';
import { listProjects, updateProjectRunLabel } from '../lib/projectManager';
import { useSearchParams } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import { resolveStatsToolkitEntryUrl } from '../runtime/tailnetEnvironment';
import { useTheme } from './themeContext';
import {
  buildStatsThemePayload,
  isStatsThemeReadyPayload,
  resolveExactTargetOrigin,
} from '../runtime/statsToolkitThemeBridge';

interface StatsToolkitStatus {
  available: boolean;
  entry_url: string;
  detail: string;
}

async function fetchStatsToolkitStatus(): Promise<StatsToolkitStatus> {
  const response = await fetch('/api/system/stats-toolkit', { cache: 'no-store' });
  if (!response.ok) {
    throw new Error(`status probe failed (${response.status})`);
  }
  return response.json() as Promise<StatsToolkitStatus>;
}

export function StatsToolkitLauncher() {
  const { theme } = useTheme();
  const [search, setSearch] = useSearchParams();
  const explicitId = search.get('run_id');
  const project = search.get('project') ?? (explicitId ? '' : sessionStorage.getItem('bms.stats.project') ?? '');
  const projects = useQuery({queryKey:['stats-projects'],queryFn:({signal})=>listProjects(signal),staleTime:60000});
  const hub = useQuery({queryKey:['project-hub-analytics-scope-all',project],enabled:!!project,
    queryFn:({signal})=>getAllProjectHub(project,signal)});
  const results = (hub.data?.sections.analytics_runs ?? []).filter(r=>r.kind==='stats_toolkit_run');
  const runId = explicitId || (search.get('mode')==='workbench' ? null : results[0]?.id);
  const chooseProject = (id:string) => {
    sessionStorage.setItem('bms.stats.project',id);
    setSearch({project:id});
  };
  const frameRef = useRef<HTMLIFrameElement>(null);
  const query = useQuery({
    queryKey: ['stats-toolkit-status'],
    queryFn: fetchStatsToolkitStatus,
    // Discover the service on entry; browsing never polls readiness or capabilities.
    retry: false,
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });
  const status = query.data;
  const apiBaseUrl = window.__BMS_API_BASE_URL__;
  const entryUrl = useMemo(
    () => status?.entry_url ? resolveStatsToolkitEntryUrl(status.entry_url, window.location.hostname, apiBaseUrl, runId, {view:'run'}) : null,
    [status?.entry_url, apiBaseUrl, runId],
  );
  const sendTheme = useCallback(() => {
    const frameWindow = frameRef.current?.contentWindow;
    if (!frameWindow || !entryUrl) return;
    const computed = window.getComputedStyle(document.documentElement);
    const payload = buildStatsThemePayload(theme, (name) => computed.getPropertyValue(name));
    frameWindow.postMessage(payload, resolveExactTargetOrigin(entryUrl, window.location.href));
  }, [entryUrl, theme]);
  const themeFrameRequestRef = useRef<number | null>(null);
  const scheduleTheme = useCallback(() => {
    if (themeFrameRequestRef.current !== null) window.cancelAnimationFrame(themeFrameRequestRef.current);
    themeFrameRequestRef.current = window.requestAnimationFrame(() => {
      themeFrameRequestRef.current = null;
      sendTheme();
    });
  }, [sendTheme]);

  useEffect(() => {
    scheduleTheme();
    return () => {
      if (themeFrameRequestRef.current !== null) window.cancelAnimationFrame(themeFrameRequestRef.current);
      themeFrameRequestRef.current = null;
    };
  }, [scheduleTheme]);

  useLayoutEffect(() => {
    if (!entryUrl) return undefined;
    const frameOrigin = resolveExactTargetOrigin(entryUrl, window.location.href);
    const listener = (event: MessageEvent<unknown>) => {
      if (event.source !== frameRef.current?.contentWindow || event.origin !== frameOrigin) return;
      if (isStatsThemeReadyPayload(event.data)) {
        scheduleTheme();
        return;
      }
      if (
        event.data
        && typeof event.data === 'object'
        && (event.data as { type?: unknown }).type === 'bms-stats-run-updated'
      ) {
        const msg = event.data as { runId?: unknown; title?: unknown; notes?: unknown };
        if (project && typeof msg.runId === 'string' && msg.runId.trim()) {
          void updateProjectRunLabel(project, msg.runId.trim(), {
            entity_kind: 'stats_toolkit_run',
            title: typeof msg.title === 'string' ? msg.title : null,
            caption: typeof msg.notes === 'string' ? msg.notes : null,
            sync_remote: false,
          }).then(() => void hub.refetch()).catch(() => {});
        }
      }
    };
    window.addEventListener('message', listener);
    return () => window.removeEventListener('message', listener);
  }, [entryUrl, hub, project, scheduleTheme]);

  if (query.isLoading) {
    return <div className="flex min-h-[24rem] items-center justify-center text-sm text-[var(--text-secondary)]">Connecting to BioModStack Stats Toolkit…</div>;
  }

  if (query.isError || !status || !status.available) {
    return (
      <div className="mx-auto max-w-3xl p-6 text-[var(--text-primary)]">
        <section className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-6">
          <h1 className="text-2xl font-bold">BioModStack Stats Toolkit unavailable</h1>
          <p className="mt-2 text-sm text-[var(--text-secondary)]">
            {query.error instanceof Error ? query.error.message : status?.detail ?? 'Standalone add-on discovery failed.'}
          </p>
          <button type="button" onClick={() => void query.refetch()} className="mt-5 rounded-lg border border-[var(--border-primary)] px-4 py-2">
            Retry connection
          </button>
        </section>
      </div>
    );
  }

  return (
    <div className="flex h-[calc(100vh-6rem)] min-h-[36rem] w-full flex-col overflow-hidden bg-[var(--bg-primary)]">
      <div className="flex flex-wrap items-center gap-2 border-b border-border-primary px-3 py-2 text-xs text-content-primary">
        <label>Project <select className="max-w-64 rounded bg-surface-secondary p-2" value={project} onChange={e=>chooseProject(e.target.value)}>
          <option value="">All workspaces</option>
          {projects.data?.items.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}
        </select></label>
        <select aria-label="Saved statistical results" className="min-w-0 flex-1 rounded bg-surface-secondary p-2" value={runId??''}
          onChange={e=>setSearch(e.target.value?{project,run_id:e.target.value}:{project,mode:'workbench'})}>
          <option value="">{hub.isFetching?'Loading results…':hub.isError?'Project unavailable':project?`Workbench · ${results.length} linked results`:'Choose a project for saved results'}</option>
          {runId&&!results.some(r=>r.id===runId)&&<option value={runId}>Saved result · {runId}</option>}
          {results.map(r=><option key={r.id} value={r.id}>{r.title}</option>)}
        </select>
        {project && <><a className="text-accent" href={`/projects/${encodeURIComponent(project)}/analytics`}>Project activity</a>
        <button type="button" onClick={()=>void hub.refetch()}>Refresh results</button></>}
        {runId && <button type="button" onClick={()=>setSearch({project,mode:'workbench'})}>New analysis</button>}
      </div>
      <iframe
        ref={frameRef}
        className="min-h-0 w-full flex-1 border-0"
        src={entryUrl ?? undefined}
        onLoad={scheduleTheme}
        title="BioModStack Stats Toolkit workspace"
      />
    </div>
  );
}
