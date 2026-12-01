import type { HolderTarget } from '../lib/bioxpWorkflowDeck';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useBioXpWorkflowMutationOwner } from './BioXpWorkflowMutationOwner';
import { useQuery } from '@tanstack/react-query';
import { api } from '../lib/api';
import './BioXpMethodsWorkspace.css';
import './BioXpBetaUi.css';
import { liquidClassEditorSchema, methodParameterSchema, methodTipPolicySchema } from '../lib/bioxpMethodEditorSchema';
import type { BioXpOperatorJsonSchema as Schema } from '../lib/bioxpClient';
import { bioXpErrorText, useBioXpOperatorUpdates, isActiveBioXpWorkflow, type BioXpWorkflowJob, type BioXpWorkflowJobSummary } from '../lib/bioxpClient';
import { methodsGet, methodsPost, methodsSave, methodRows, newMethod, definiteMethodRefusal, type MethodValue, type MethodRecord, type MethodCollection, type MethodCatalog, type MethodCompile, type MethodRun } from '../lib/bioxpMethods';
import { canonicalWorkflowJobId } from '../lib/bioxpSavedWorkflowRun';
import { BioXpCopyId } from './BioXpCopyId';
import { BioXpMethodPlanSummary, BioXpMethodPlanNotes, methodGeneralNoteCount, methodStepFindings, occurrenceSteps } from './BioXpMethodPlanSummary';
import { BioXpChoiceList } from './BioXpChoiceList';
import { MethodFields, object, duplicateNode, methodBindingsSchema } from './BioXpMethodFields';
import { BioXpWorkflowJobMonitor } from './BioXpWorkflowJobMonitor';
import { BioXpMethodPreview, methodOccurrence, BioXpMethodProgress, BioXpMethodApplicationFields } from './BioXpMethodPreview';
import { BioXpMethodProcedures } from './BioXpMethodProcedures';
import { BioXpMethodDeckWorkbench, type BioXpMethodView } from './BioXpMethodDeckWorkbench';
import { buildMethodRunRequest } from '../lib/bioxpMethodRunRequest';
import { BioXpWorkflowProfilesContext, publishedTipProfiles, pinLabwareProfile } from './BioXpWorkflowProfiles';
import { RepairWorkspaceContext, RepairWorkspaceClassEditor } from './repairWorkspaceClasses';
import { methodInitialState } from '../lib/bioxpMethodSimulation';
import { workspaceSnapshot, workspaceHydrate, workspaceRecoverySnapshot } from '../lib/repairWorkspaceSnapshot';
import { BioXpBetaRunsSplit, type BetaRobotJob } from './BioXpBetaRunsSplit';
import { useBioXpUiLayout, type BioXpUiLayout } from '../lib/bioxpUiLayout';

const TERMINAL_RUN_STATUSES = new Set(['completed', 'succeeded', 'failed', 'aborted', 'stopped', 'interrupted', 'error', 'cancelled']);
const isTerminalRunStatus = (status: unknown): boolean =>
    typeof status === 'string' && TERMINAL_RUN_STATUSES.has(status.toLowerCase());

/** Treats plain-string 404/422/503 pre-dispatch submission errors as definite refusals (in addition to definiteMethodRefusal). */
function isPreDispatchSubmissionRefusal(error: unknown): boolean {
    if (definiteMethodRefusal(error)) return true;
    const response = (error as { response?: { status?: unknown; data?: { detail?: unknown } } })?.response;
    const status = response?.status;
    const detail = response?.data?.detail;
    return (status === 404 || status === 422 || status === 503) && typeof detail === 'string' && detail.trim().length > 0;
}
const enc = encodeURIComponent;
const clone = <T,>(v: T): T => v === undefined ? v : JSON.parse(JSON.stringify(v));
const recordEqual = (a: unknown, b: unknown): boolean => {
    if (a === b) return true;
    if (Array.isArray(a) && Array.isArray(b)) return a.length === b.length && a.every((v, i) => recordEqual(v, b[i]));
    if (a && b && typeof a === 'object' && typeof b === 'object') { const x = object(a), y = object(b); return Object.keys(x).length === Object.keys(y).length && Object.keys(x).every(k => Object.hasOwn(y, k) && recordEqual(x[k], y[k])); }
    return false;
};
function download(value: unknown, filename: string) { const url = URL.createObjectURL(new Blob([JSON.stringify(value, null, 2)], { type: 'application/json' })); const a = document.createElement('a'); a.href = url; a.download = filename; a.click(); URL.revokeObjectURL(url); }
const reportProvenance = (report: MethodValue | null): MethodValue[] => {
    const rows = object(object(report?.method_snapshot).compilation).provenance;
    return Array.isArray(rows) ? rows as MethodValue[] : [];
};
const schemas = (raw: MethodValue) => object(raw.method_schema ?? raw.method ?? raw);
type RunEntry = { jobId: string; key: string; generation: number; snapshot: MethodValue; refused?: boolean; name: string; startedAt: string; saved?: { id: string; revision: number } | null };
const RUNS_KEY = 'bms.bioxp.method-runs.v2', MAX_RUNS = 25;
const validRun = (value: unknown): value is RunEntry => { const v = object(value); return typeof v.jobId === 'string' && /^protocol-live-[a-f0-9]{64}$/.test(v.jobId) && typeof v.key === 'string' && typeof v.generation === 'number'; };
function readRuns(): RunEntry[] {
    try {
        const list = JSON.parse(localStorage.getItem(RUNS_KEY) ?? 'null');
        if (Array.isArray(list)) return list.filter(validRun).slice(0, MAX_RUNS);
        const legacy = JSON.parse(localStorage.getItem('bms.bioxp.method-run.v1') ?? 'null');
        return validRun(legacy) ? [{ ...legacy, name: String(object(object(legacy.snapshot).method).name || 'Method run'), startedAt: legacy.startedAt ?? '' }] : [];
    } catch { return []; }
}
/** Bounded browser list of this browser's runs; robot history stays authoritative. */
function writeRuns(runs: RunEntry[]): string | null {
    for (let kept = runs.slice(0, MAX_RUNS); kept.length; kept = kept.slice(0, -1)) {
        try { localStorage.setItem(RUNS_KEY, JSON.stringify(kept)); return kept.length < runs.length ? 'Older runs were dropped from this browser list; robot history still has them.' : null; } catch { /* try fewer */ }
    }
    return 'Browser run list unavailable; keep the job ID. Submission behavior is unchanged.';
}
const when = (iso: unknown) => { const d = typeof iso === 'string' && iso ? new Date(iso) : null; return d && !Number.isNaN(d.getTime()) ? d.toLocaleString() : 'start time not recorded'; };
const plainContext = (context: unknown) => Object.entries(object(context)).filter(([, v]) => v !== null && v !== undefined && typeof v !== 'object').map(([k, v]) => `${k.replaceAll('_', ' ')} ${String(v)}`).join(', ');
export function BioXpMethodsWorkspace({ generation, connected, controlsEnabled, visible = true, holderTargets = [], uiLayout: uiLayoutProp, openRunsRequest = null }: {
    generation: number; connected: boolean; controlsEnabled: boolean; visible?: boolean;
    holderTargets?: HolderTarget[]; uiLayout?: BioXpUiLayout;
    openRunsRequest?: { jobId?: string; nonce: number } | null;
}) {
    useBioXpOperatorUpdates(generation, connected && visible);
    const contextUiLayout = useBioXpUiLayout();
    const uiLayout = uiLayoutProp ?? contextUiLayout;
    const isBeta = uiLayout === 'beta';
    const [tab, updateTab] = useState('Methods');
    const tabRef = useRef(tab); tabRef.current = tab;
    const resetAckOnReturn = useRef(false);
    const setTab = (next: string) => {
        if (next !== tabRef.current) {
            editVersion.current++;
            setMenu('');
            if (next === 'Methods' && resetAckOnReturn.current) {
                resetAckOnReturn.current = false;
                setAck(false);
            }
        }
        tabRef.current = next;
        updateTab(next);
    };
    const [authoringEpoch, setAuthoringEpoch] = useState(0);
    const [workflowKind, setWorkflowKind] = useState('');
    const [separation, setSeparation] = useState('');
    const [advancedMethodVisited, setAdvancedMethodVisited] = useState(false);
    const [draft, setDraft] = useState<MethodValue>(newMethod);
    const [liquid, setLiquid] = useState<MethodValue>({ schema: 'bms.bioxp-liquid-class.v1', name: '' });
    const [savedMethod, setSavedMethod] = useState<MethodRecord | null>(null);
    const [savedLiquid, setSavedLiquid] = useState<MethodRecord | null>(null);
    const saveTargets = useRef<Partial<Record<MethodCollection, MethodRecord>>>({});
    const examplesRef = useRef<HTMLDetailsElement>(null);
    const [methodValues, setMethodValues] = useState({ bindings: {} as MethodValue, dependencies: {} as MethodValue, initialState: {} as unknown });
    const { bindings, dependencies, initialState } = methodValues;
    const setValues = setMethodValues;
    const setBindings = (bindings: MethodValue) => { editVersion.current++; setValues(previous => ({ ...previous, bindings })); };
    const setDependencies = (dependencies: MethodValue) => { editVersion.current++; setValues(previous => ({ ...previous, dependencies })); };
    const setInitialState = (initialState: unknown) => { editVersion.current++; setValues(previous => ({ ...previous, initialState })); };
    const [check, setCheck] = useState<{ result: MethodCompile; input: MethodValue } | null>(null);
    const [checkError, setCheckError] = useState<string | null>(null);
    const [previewOpen, setPreviewOpen] = useState(false);
    const [view, setView] = useState<BioXpMethodView>('deck');
    useEffect(() => { if (!isBeta && view === 'tips') setView('deck'); }, [isBeta, view]);
    const [menu, setMenu] = useState<'' | 'open' | 'new' | 'settings' | 'advanced'>('');
    const [advancedHost, setAdvancedHost] = useState<HTMLDivElement | null>(null);
    const toolbar = useRef<HTMLDivElement>(null);
    // An open menu sits under its button and closes on a click anywhere outside the toolbar.
    useLayoutEffect(() => {
        if (!menu) return;
        const bar = toolbar.current, panel = bar?.querySelector<HTMLElement>(`[data-menu="${menu}"]`), owner = bar?.querySelector<HTMLElement>(`[data-menu-button="${menu}"]`);
        if (bar && panel && owner) panel.style.left = `${Math.max(8, Math.min(owner.offsetLeft, bar.clientWidth - panel.offsetWidth - 8))}px`;
        const away = (event: PointerEvent) => { if (!bar?.contains(event.target as Node)) setMenu(''); };
        document.addEventListener('pointerdown', away);
        return () => document.removeEventListener('pointerdown', away);
    }, [menu]);
    const checkSeq = useRef(0);
    const { busy, setBusy, busyRef } = useBioXpWorkflowMutationOwner();
    const [storageBusy, setStorageBusy] = useState(false), storageLock = useRef(false);
    const [error, setError] = useState<string | null>(null);
    const [notice, updateNotice] = useState<{ tab: string; text: string } | null>(null);
    const setNotice = (text: string, owner = tab) => updateNotice({ tab: owner, text });
    const [runMessage, setRunMessage] = useState<string | null>(null);
    const [librarySearch, setLibrarySearch] = useState(''), [libraryOffset, setLibraryOffset] = useState(0), [selected, setSelected] = useState('');
    const [runsSearch, setRunsSearch] = useState(''), [runsOffset, setRunsOffset] = useState(0);
    const [revision, setRevision] = useState(''), [fromRevision, setFromRevision] = useState('');
    const [diff, setDiff] = useState<unknown>();
    const [ack, setAck] = useState(false);
    useEffect(() => { if (!connected) { setAck(false); resetAckOnReturn.current = false; } }, [connected]);
    const [history, setHistory] = useState<RunEntry[]>(readRuns);
    const [run, setRun] = useState<RunEntry | null>(() => history[0] ?? null);
    const explicitRunSelection = useRef(false);
    useEffect(() => { explicitRunSelection.current = false; }, [generation]);
    const historyRef = useRef(history); historyRef.current = history;
    // Synchronous: the original identity is in browser storage before the POST starts.
    const remember = (entry: RunEntry) => { const next = [entry, ...historyRef.current.filter(r => r.jobId !== entry.jobId)].slice(0, MAX_RUNS); historyRef.current = next; const warning = writeRuns(next); setRunMessage(warning); setHistory(next); };
    const [accepted, setAccepted] = useState<MethodRun | null>(null), [report, setReport] = useState<MethodValue | null>(null);
    const reportCache = useRef<Record<string, MethodValue>>({});
    const reportGeneration = useRef<number | null>(null);
    const reportIdentity = useRef({ jobId: run?.jobId, generation }); reportIdentity.current = { jobId: run?.jobId, generation };
    const visibleReport = report && report.job_id === run?.jobId && reportGeneration.current === generation ? report : null;
    const [liveObservation, setLiveObservation] = useState<unknown>(null);
    const observedActiveRuns = useRef<Set<string>>(new Set());
    const autoLoadedReports = useRef<Set<string>>(new Set());
    const [recoveryInitialState, setRecoveryInitialState] = useState<unknown>(undefined);
    const [recoveryEvidence, setRecoveryEvidence] = useState<MethodValue | null>(null);
    useEffect(() => { setRecoveryInitialState(undefined); setRecoveryEvidence(null); setOccurrence(''); setNativeAction(''); }, [run?.jobId]);
    const [occurrence, setOccurrence] = useState('');
    const [nativeAction, setNativeAction] = useState('');
    const authority = useRef({ generation, connected }); authority.current = { generation, connected };
    const editVersion = useRef(0);
    const collection: MethodCollection = tab === 'Liquid classes' ? 'liquid-classes' : 'library';
    const saveTarget = collection;
    const activeDraft = tab === 'Liquid classes' ? liquid : draft;
    const saved = collection === 'liquid-classes' ? savedLiquid : savedMethod;
    const setActive = (v: MethodValue) => { editVersion.current++; (tab === 'Liquid classes' ? setLiquid : setDraft)(v); };
    const catalog = useQuery({ queryKey: ['bioxp', 'methods', 'catalog'], queryFn: () => methodsGet<MethodCatalog>('catalog'), retry: false, staleTime: Infinity });
    const schema = useQuery({ queryKey: ['bioxp', 'methods', 'schema'], queryFn: () => methodsGet<MethodValue>('schema'), retry: false, staleTime: Infinity });
    const plates = useQuery({ queryKey: ['bioxp', 'methods', 'plates'], queryFn: () => methodsGet<MethodValue>('plates'), retry: false, staleTime: Infinity });
    const examples = useQuery({ queryKey: ['bioxp', 'methods', 'examples'], queryFn: () => methodsGet<unknown>('examples'), retry: false, staleTime: Infinity });
    const library = useQuery({ queryKey: ['bioxp', 'methods', collection, librarySearch, libraryOffset], queryFn: () => methodsGet<unknown>(collection, { search: librarySearch, offset: libraryOffset, limit: 25 }), retry: false, enabled: visible && tab !== 'Runs' });
    const revisions = useQuery({ queryKey: ['bioxp', 'methods', collection, selected, 'revisions'], queryFn: () => methodsGet<unknown>(`${collection}/${enc(selected)}/revisions`), retry: false, enabled: !!selected });
    const runs = useQuery({ queryKey: ['bioxp', 'methods', 'runs', generation, runsSearch, runsOffset], queryFn: () => methodsGet<unknown>('runs', { expected_connection_generation: generation, search: runsSearch, offset: runsOffset, limit: 25 }), retry: false, enabled: visible && tab === 'Runs' && connected });
    const discovery = useQuery({ queryKey: ['bioxp', 'methods', 'active-runs', generation],
        queryFn: () => methodsGet<{ rows?: BioXpWorkflowJobSummary[] } | BioXpWorkflowJobSummary[]>('runs', { expected_connection_generation: generation, limit: 100 }),
        enabled: visible && connected && generation > 0, retry: false,
        refetchInterval: visible && connected ? 10_000 : false, refetchIntervalInBackground: false });
    const jobDisplayName = useCallback((job: Partial<BetaRobotJob & BioXpWorkflowJobSummary>): string => {
        if (typeof job.method_name === 'string' && job.method_name.trim()) return job.method_name.trim();
        const local = historyRef.current.find(h => h.jobId === job.job_id);
        if (local?.name) return local.name;
        const snapName = object(object(job.method_snapshot).method).name;
        if (typeof snapName === 'string' && snapName.trim()) return snapName.trim();
        return 'Robot job';
    }, []);
    const handledRunsNonce = useRef<number | null>(null);
    useEffect(() => {
        if (!openRunsRequest || handledRunsNonce.current === openRunsRequest.nonce) return;
        handledRunsNonce.current = openRunsRequest.nonce;
        setTab('Runs');
        if (openRunsRequest.jobId) {
            const targetId = openRunsRequest.jobId;
            const local = historyRef.current.find(h => h.jobId === targetId);
            const discovered = methodRows<BetaRobotJob & BioXpWorkflowJobSummary>(discovery.data).find(j => j.job_id === targetId);
            const listed = methodRows<BetaRobotJob>(runs.data).find(j => j.job_id === targetId);
            const matched = listed ?? discovered;
            if (local || matched) {
                explicitRunSelection.current = true;
                setRun(local ?? {
                    jobId: targetId,
                    key: matched?.command?.idempotency_key ?? '',
                    generation,
                    snapshot: object(matched?.method_snapshot),
                    name: matched ? jobDisplayName(matched) : 'Robot job',
                    startedAt: String(matched?.created_at ?? ''),
                });
                setAccepted(matched ? (matched as MethodRun) : null);
                reportGeneration.current = generation;
                setReport(reportCache.current[`${generation}:${targetId}`] ?? null);
            }
        }
    }, [openRunsRequest, discovery.data, runs.data, generation, jobDisplayName]);
    useEffect(() => {
        if (explicitRunSelection.current || busy) return;
        if (run?.generation === generation && run.refused) return;
        const observed = object(liveObservation).job_id === run?.jobId ? liveObservation : accepted;
        if (run?.generation === generation && observed && isActiveBioXpWorkflow(observed as BioXpWorkflowJob)) return;
        const active = methodRows<BioXpWorkflowJobSummary & { method_name?: string | null; method_snapshot?: MethodValue }>(discovery.data).filter(isActiveBioXpWorkflow);
        if (run?.generation === generation && active.some(job => job.job_id === run.jobId)) return;
        const job = active[0];
        if (!job) return;
        const discoveredName = (typeof job.method_name === 'string' && job.method_name.trim())
            || String(object(object(job.method_snapshot).method).name || '')
            || job.protocol_id
            || 'Robot job';
        setRun({ jobId: job.job_id, key: job.command?.idempotency_key ?? '', generation,
            snapshot: object(job.method_snapshot), name: discoveredName, startedAt: job.created_at });
        setAccepted(null); setLiveObservation(null); setReport(null);
    }, [discovery.data, generation, busy, run, liveObservation, accepted]);
    const runContext = useQuery({ queryKey: ['bioxp', 'methods', 'run-context', generation, run?.jobId],
        queryFn: () => methodsGet<MethodValue>(`runs/${enc(run!.jobId)}/context`, { expected_connection_generation: generation }),
        enabled: visible && connected && !!run && !run.refused, retry: false, staleTime: Infinity,
        refetchOnWindowFocus: false, refetchOnReconnect: false });
    const starters = useQuery({ queryKey: ['bioxp', 'methods', 'liquid-starters'], queryFn: () => methodsGet<unknown>('liquid-classes/starters'), enabled: visible && tab !== 'Runs', retry: false, staleTime: Infinity });
    const presets = useQuery({ queryKey: ['bioxp', 'methods', 'presets'], queryFn: () => methodsGet<unknown>('presets', { limit: 100 }), retry: false });
    const rootSchema = schemas(schema.data ?? {}) as Schema;
    const properties = rootSchema.properties ?? {};
    useEffect(() => { setSelected(''); setRevision(''); setFromRevision(''); setLibraryOffset(0); }, [collection]);
    async function storage(action: () => Promise<void>) {
        if (storageLock.current) return; storageLock.current = true; setStorageBusy(true); setError(null);
        try { await action(); } catch (e) { setError(bioXpErrorText(e)); } finally { storageLock.current = false; setStorageBusy(false); }
    }
    async function save() {
        const value = collection === 'library' ? workspaceSnapshot(activeDraft, { bindings, dependencies, initialState }) : clone(activeDraft), version = editVersion.current, lane = collection;
        await storage(async () => {
            const receipt = await methodsSave(lane, value, saveTargets.current[saveTarget] ?? saved);
            // Keep accepted identity before GET: failed readback retry updates, not a duplicate create.
            saveTargets.current[saveTarget] = receipt;
            const exact = await methodsGet<MethodRecord>(`${lane}/${enc(receipt.id)}/revisions/${receipt.revision}`);
            if (!recordEqual(exact.method, value)) throw new Error('Saved revision readback differs; original editable draft retained.');
            if (lane === 'liquid-classes') setSavedLiquid(exact);
            else setSavedMethod(exact);
            setNotice(version === editVersion.current ? `Saved exact revision ${exact.revision}.` : `Revision ${exact.revision} saved; newer edits remain unsaved.`);
            void library.refetch();
        });
    }
    async function open(id = selected, exactRevision = revision) {
        const version = editVersion.current, lane = collection;
        await storage(async () => {
            const exact = await methodsGet<MethodRecord>(`${lane}/${enc(id)}${exactRevision ? `/revisions/${enc(exactRevision)}` : ''}`);
            if (version !== editVersion.current) { setNotice('Open completed after an edit; editable draft retained. Open again explicitly.'); return; }
            saveTargets.current[saveTarget] = exact;
            (lane === 'liquid-classes' ? setLiquid : setDraft)(clone(exact.method));
            if (lane === 'library') {
                setValues(workspaceHydrate(exact.method).inputs);
                setAck(false); resetAckOnReturn.current = false;
            }
            if (lane === 'liquid-classes') setSavedLiquid(exact); else setSavedMethod(exact); editVersion.current++;
            setNotice(`Opened exact revision ${exact.revision}.`); setMenu('');
        });
    }
    const compileInput = (method = activeDraft): MethodValue => ({ method: clone(method), bindings: clone(bindings), dependencies: clone(dependencies), initial_state: clone(initialState) });
    // One pure check ~600 ms after the last edit; it never gates Save or Run.
    const hasContent = (Array.isArray(draft.steps) && draft.steps.length > 0) || draft.deck_plan !== undefined;
    // One cached semantic-state read for preview addressing, never a hardware query or run prerequisite.
    const headReference = useQuery({
        queryKey: ['bioxp', 'method-preview-head-reference', generation],
        queryFn: async () => {
            const response = (await api.get('/api/bioxp/operator-controls/catalog', { params: { view: 'assessment' }, timeout: 12000 })).data;
            const value = object(object(object(object(response).canonical).dashboard).deck).head_alignment;
            return object(value).tip_location ?? null;
        },
        enabled: connected && visible && tab === 'Methods' && hasContent,
        staleTime: Infinity, retry: false, refetchOnWindowFocus: false, refetchOnReconnect: false,
    });
    // Holder rows/wells come from BioXpCockpit's split catalog destinations (robot-owned XY); no unsplit bulk fetch here.
    const mapHolderTargets = holderTargets;
    const checkKey = tab === 'Methods' && visible && hasContent ? JSON.stringify(compileInput()) : '';
    useEffect(() => {
        if (!checkKey) return;
        const timer = setTimeout(() => {
            const seq = ++checkSeq.current, input = JSON.parse(checkKey) as MethodValue;
            methodsPost<MethodCompile>('check', input).then(result => { if (seq === checkSeq.current) { setCheck({ input, result }); setCheckError(null); } },
                e => { if (seq === checkSeq.current) setCheckError(bioXpErrorText(e)); });
        }, 600);
        return () => clearTimeout(timer);
    }, [checkKey]);
    const currentInput = compileInput();
    const freshCheck = check && recordEqual(check.input, currentInput) ? check : null;
    const unchangedSinceSave = !!savedMethod && recordEqual(savedMethod.method, workspaceSnapshot(draft, { bindings, dependencies, initialState }));
    async function submit() {
        if (busyRef.current || !connected || !ack) return;
        busyRef.current = true; setBusy(true); setError(null);
        // Freeze the exact draft before any await. A saved, unchanged draft runs its
        // revision; anything else runs the draft body. Both keep an exact copy on the run.
        const frozen = compileInput(draft), pinned = unchangedSinceSave ? clone(savedMethod) : null, basis = savedMethod ? { id: savedMethod.id, revision: savedMethod.revision, edited: !unchangedSinceSave } : null, currentGeneration = generation;
        let attempt: RunEntry | null = null;
        try {
            const key = crypto.randomUUID(), jobId = await canonicalWorkflowJobId(key);
            if (authority.current.generation !== currentGeneration || !authority.current.connected) throw new Error('Connection changed before submission; nothing submitted.');
            attempt = { jobId, key, generation: currentGeneration, snapshot: frozen, name: String(object(frozen.method).name || 'Untitled method'), startedAt: new Date().toISOString(), saved: pinned ? { id: pinned.id, revision: pinned.revision } : null };
            explicitRunSelection.current = false; setRun(attempt); setTab('Runs'); remember(attempt); setAccepted(null); setReport(null);
            if (isBeta) { setAck(false); resetAckOnReturn.current = false; } else { resetAckOnReturn.current = true; }
            const request = buildMethodRunRequest(frozen, pinned, basis, key, currentGeneration);
            const result = await methodsPost<MethodRun>(request.path, request.body);
            if (result.job_id !== jobId) throw new Error('Returned identity differs; reconcile original canonical identity, no retry.');
            if (authority.current.generation === currentGeneration) setAccepted(result);
        } catch (e) {
            if (attempt && isPreDispatchSubmissionRefusal(e)) { const refused = { ...attempt, refused: true }; setRun(refused); remember(refused); }
            setError(bioXpErrorText(e));
        } finally { busyRef.current = false; setBusy(false); }
    }
    async function recovery() {
        if (!run) return;
        await storage(async () => {
            const result = await methodsPost<MethodValue>(`runs/${enc(run.jobId)}/recovery-draft`, { occurrence: occurrence ? { ...object(reportProvenance(report).find((p: unknown) => String(object(p).occurrence_id) === occurrence)), ...(nativeAction ? { native_action_id: nativeAction } : {}) } : undefined, ...(recoveryInitialState !== undefined ? { initial_state: clone(recoveryInitialState) } : {}) }, { expected_connection_generation: generation });
            setRecoveryEvidence(result);
            if (!result.method && !result.draft) { setNotice(String(result.message ?? 'Lossless recovery draft unavailable; original run unchanged.')); return; }
            delete saveTargets.current.library;
            const recovered = workspaceRecoverySnapshot(result);
            setDraft(recovered); setMethodValues(workspaceHydrate(recovered).inputs);
            setSavedMethod(null); setAck(false); resetAckOnReturn.current = false; setTab('Methods'); editVersion.current++;
            setNotice('Recovery is an unsaved editable draft. Review intended actions and explicit initial assumptions; no setup or execution was submitted.', 'Methods');
        });
    }
    const ex = methodRows<MethodValue>(examples.data ?? []);
    const starter = ex.find(sample => String(sample.id) === workflowKind);
    const variants = Array.isArray(starter?.authoring_variants) ? starter.authoring_variants as MethodValue[] : [];
    const createExperiment = (sample: MethodValue) => {
        delete saveTargets.current[saveTarget]; setAuthoringEpoch(epoch => epoch + 1);
        const method = clone(object(sample.method));
        const pcr = method.name === 'PCR';
        setActive(pcr ? { ...method, editor_state: { ...object(method.editor_state), selected_step_id: 'assemble' }, parameters: (method.parameters as MethodValue[]).map(p => p.id === 'cycle_inputs' ? { ...p, label: 'Repeated PCR cycles' } : p), steps: (method.steps as MethodValue[]).map(n => n.step_id === 'cycle' ? { ...n, label: 'Repeated PCR cycles' } : n) } : method);
        setValues({ bindings: clone(object(sample.bindings)), dependencies: clone(object(sample.dependencies)), initialState: Object.hasOwn(sample, 'initial_state') ? clone(sample.initial_state) : {} });
        setSavedMethod(null);
        setCheck(null);
        setAck(false); resetAckOnReturn.current = false;
        setNotice('Editable scaffold, not a validated recipe. Set up named labware, then author amounts, timing, placement and reaction settings. No robot action was sent.');
        setMenu(''); setView('deck');
    };
    const libraryRows = methodRows<MethodRecord>(library.data);
    const robotRunRows = methodRows<BetaRobotJob>(runs.data);
    const showHeldRun = useCallback(() => setTab('Runs'), []);
    const runSentence = unchangedSinceSave ? `Runs saved revision ${savedMethod!.revision}.` : savedMethod ? 'Runs the current edited draft; the saved revision is unchanged. Save keeps these edits for later.' : 'Runs the current draft. Save is optional; an exact copy is kept with the run.';
    const runBlocked = !connected ? 'Connect to the robot first.' : !ack ? 'Tick “Acknowledge live robot execution” first.' : busy ? 'A robot request is in progress.' : undefined;
    const generalNotes = useMemo(() => check ? methodGeneralNoteCount(check.result, object(check.input.method)) : 0, [check]);
    const checkLeft = <section aria-label="Method findings" className="bioxp-method-findings">
        {checkError && <p role="status">Preview unavailable right now ({checkError}). Your draft is unchanged; Run still works.</p>}
        {!check && !checkError && <p role="status">{hasContent ? 'Preparing preview…' : 'Add a step or set up the deck to see a preview.'}</p>}
        {check && <BioXpMethodPlanSummary result={check.result} method={object(check.input.method)} stale={!freshCheck} />}
        <section aria-label="Run method" className="bioxp-method-run"><h4>Run</h4><p>{runSentence}</p></section>
    </section>;
    const checkRight = check ? <BioXpMethodPlanNotes result={check.result} method={object(check.input.method)} /> : null;
    const toggle = (name: 'open' | 'new' | 'settings' | 'advanced') => setMenu(menu === name ? '' : name);
    const observedRun = object(object(liveObservation).job_id === run?.jobId ? liveObservation : accepted);
    const runStatus = run?.refused ? 'not started' : observedRun.job_id === run?.jobId && typeof observedRun.status === 'string' ? observedRun.status : '';
    const observedCommand = object(observedRun.command);
    const observedWorkflow = object(object(object(observedRun.execution).runtime_state).workflow);
    const runPhase = typeof observedWorkflow.phase === 'string' ? observedWorkflow.phase : null;
    const runIsTerminal = !run?.refused && observedRun.job_id === run?.jobId && (
        observedCommand.terminal === true
        || runPhase === 'terminal'
        || isTerminalRunStatus(observedRun.status)
        || isTerminalRunStatus(observedCommand.status)
    );
    const runPending = !run?.refused && !runIsTerminal
        && accepted?.job_id !== run?.jobId
        && object(liveObservation).job_id !== run?.jobId
        && Object.keys(run?.snapshot ?? {}).length > 0;
    // Auto-load method report once per generation:jobId when an observed active run transitions to terminal.
    useEffect(() => {
        if (!run || run.refused || !connected || generation <= 0) return;
        if (observedRun.job_id !== run.jobId) return;
        const cacheKey = `${generation}:${run.jobId}`;
        if (!runIsTerminal) {
            observedActiveRuns.current.add(cacheKey);
            return;
        }
        if (!observedActiveRuns.current.has(cacheKey)) return;
        if (autoLoadedReports.current.has(cacheKey) || reportCache.current[cacheKey]) return;
        autoLoadedReports.current.add(cacheKey);
        const jobId = run.jobId;
        const requestedGeneration = generation;
        void methodsGet<MethodValue>(`runs/${enc(jobId)}/report`, { expected_connection_generation: requestedGeneration })
            .then(result => {
                if (result.job_id !== undefined && result.job_id !== jobId) return;
                const addressed = { ...result, job_id: jobId };
                reportCache.current[cacheKey] = addressed;
                if (reportIdentity.current.jobId !== jobId || reportIdentity.current.generation !== requestedGeneration) return;
                reportGeneration.current = requestedGeneration;
                setReport(addressed);
            })
            .catch(() => { /* leave manual Load method report available on transient error */ });
    }, [run, observedRun.job_id, runIsTerminal, connected, generation]);
    const activeRunContext = runContext.data?.job_id === run?.jobId ? runContext.data : undefined;
    const progress = methodOccurrence(observedWorkflow, activeRunContext);
    const reported = [runStatus, progress.label ?? progress.occurrence, observedWorkflow.attempt != null ? `Attempt ${observedWorkflow.attempt}` : null,
        observedWorkflow.phase !== 'waiting' ? null : observedWorkflow.gate === 'error_hold' ? 'Held after error' : observedWorkflow.gate === 'review' ? 'Waiting for operator review' : observedWorkflow.gate ? `Waiting: ${String(observedWorkflow.gate).replaceAll('_', ' ')}` : null,
        observedWorkflow.held_reason, object(observedWorkflow.requested_control).action === 'pause' ? 'Pause requested' : null].filter(Boolean).join(' · ');
    const loadRunReport = () => {
        if (!run) return;
        const jobId = run.jobId, requestedGeneration = generation;
        void storage(async () => {
            const result = await methodsGet<MethodValue>(`runs/${enc(jobId)}/report`, { expected_connection_generation: requestedGeneration });
            if (result.job_id !== undefined && result.job_id !== jobId) throw new Error('Report identity differs from the requested job; previous report retained.');
            const addressed = { ...result, job_id: jobId };
            reportCache.current[`${requestedGeneration}:${jobId}`] = addressed;
            if (reportIdentity.current.jobId !== jobId || reportIdentity.current.generation !== requestedGeneration) return;
            reportGeneration.current = requestedGeneration;
            setReport(addressed);
        });
    };
    const cloneRunToDraft = () => {
        if (!run) return;
        void storage(async () => {
            const original = await methodsPost<MethodValue>(`runs/${enc(run.jobId)}/clone`, {}, { expected_connection_generation: generation });
            delete saveTargets.current.library;
            setDraft(clone(object(original.method)));
            setMethodValues({ bindings: clone(object(original.bindings)), dependencies: clone(object(original.dependencies)), initialState: clone(original.initial_state) });
            setSavedMethod(null); setAck(false); resetAckOnReturn.current = false; setTab('Methods'); editVersion.current++;
            setNotice('Original immutable method cloned as an unsaved draft. No execution submitted.', 'Methods');
        });
    };
    const selectHistoryEntry = (entry: RunEntry) => {
        explicitRunSelection.current = true;
        setRun(entry); setAccepted(null);
        reportGeneration.current = generation;
        setReport(reportCache.current[`${generation}:${entry.jobId}`] ?? null);
    };
    const selectRobotJobEntry = (job: BetaRobotJob) => {
        explicitRunSelection.current = true;
        const known = history.find(h => h.jobId === job.job_id);
        setRun(known ?? { jobId: job.job_id, key: '', generation, snapshot: object(job.method_snapshot), name: jobDisplayName(job), startedAt: String(job.created_at ?? '') });
        setAccepted(job);
        reportGeneration.current = generation;
        setReport(reportCache.current[`${generation}:${job.job_id}`] ?? null);
    };
    const methodErrorPolicyControl = <label>On step error <select aria-label="Method error policy" value={String(activeDraft.on_error ?? '')} onChange={e => {
        const next = { ...activeDraft }; if (e.target.value) next.on_error = e.target.value; else delete next.on_error; setActive(next);
    }}><option value="">Default (hold on recoverable pipetting errors)</option><option value="stop">Stop</option><option value="pause_for_operator">Hold for operator</option></select></label>;
    const pressureTraceControl = <label className={isBeta ? 'bxw-settings-check' : undefined} title="Automatically requests pressure streaming during workflow pipette strokes. This is separate from liquid detection. Editing does not control the robot or change runs already started.">
        <input type="checkbox" checked={activeDraft.workflow_pressure_streaming !== false} onChange={e => setActive({ ...activeDraft, workflow_pressure_streaming: e.target.checked })} />Record pipette pressure traces
    </label>;
    const stepperViews = isBeta ? (['deck', 'tips', 'steps', 'check'] as const) : (['deck', 'steps', 'check'] as const);
    const isLiquidTab = tab === 'Liquid classes';
    const runDisplayTitle = run ? String(object(activeRunContext?.method).name || run.name) : '';
    return <section aria-label="Methods workspace" data-bioxp-ui={uiLayout} className={`bioxp-methods${menu ? ' has-menu' : ''}`}>
        <div className="bxw-toolbar" ref={toolbar} onKeyDown={e => { if (e.key === 'Escape' && menu) { e.stopPropagation(); setMenu(''); } }}>
            <nav role="tablist" aria-label="Workflow tools">{['Methods', 'Liquid classes', 'Runs'].map((name, index, names) => <button key={name} id={`method-tab-${index}`} type="button" role="tab" tabIndex={tab === name ? 0 : -1} aria-selected={tab === name} aria-controls={name === 'Runs' ? 'method-runs-panel' : 'method-editor-panel'} onKeyDown={e => { const next = e.key === 'ArrowRight' ? (index + 1) % names.length : e.key === 'ArrowLeft' ? (index + names.length - 1) % names.length : e.key === 'Home' ? 0 : e.key === 'End' ? names.length - 1 : null; if (next !== null) { e.preventDefault(); setTab(names[next]); e.currentTarget.parentElement?.querySelector<HTMLButtonElement>(`#method-tab-${next}`)?.focus(); } }} onClick={() => setTab(name)}>{name === 'Runs' ? (isBeta ? 'Runs' : 'Run') : name}</button>)}</nav>
            <div className="bxw-tools" hidden={tab === 'Runs'}>
                {!isBeta && tab === 'Methods' && methodErrorPolicyControl}
                {!isBeta && tab === 'Methods' && pressureTraceControl}
                <input className="bxw-name" aria-label="Method name" placeholder={isLiquidTab ? 'Name your liquid class' : 'Name your method'} value={String(activeDraft.name ?? '')} onChange={e => setActive({ ...activeDraft, name: e.target.value })} />
                <span className="bxw-chip">{saved ? `revision ${saved.revision}${!isLiquidTab && !unchangedSinceSave ? ' · edited' : ''}` : 'unsaved draft'}</span>
                {!isBeta && run && runStatus && <button type="button" className={`bxw-chip is-run${runStatus === 'completed' ? ' is-done' : ''}`} title="Show this run" onClick={() => setTab('Runs')}>Last run: {reported}</button>}
                <button type="button" data-menu-button="open" aria-expanded={menu === 'open'} onClick={() => toggle('open')}>Open {menu === 'open' ? '▴' : '▾'}</button>
                <button type="button" data-menu-button="new" aria-expanded={menu === 'new'} onClick={() => toggle('new')}>New {menu === 'new' ? '▴' : '▾'}</button>
                <button type="button" disabled={storageBusy} onClick={() => void save()}>Save</button>
                {!isLiquidTab && <>
                    {isBeta ? (
                        <button type="button" data-menu-button="settings" aria-expanded={menu === 'settings'} onClick={() => toggle('settings')}>Settings {menu === 'settings' ? '▴' : '▾'}</button>
                    ) : <>
                        <button type="button" aria-expanded={previewOpen} onClick={() => { if (!previewOpen) setView('check'); setPreviewOpen(!previewOpen); }}>Preview</button>
                        <button type="button" disabled={!freshCheck} onClick={() => download({ method: currentInput.method, compilation: freshCheck!.result }, `${String(draft.name || 'method')}-plan.json`)}>Export plan</button>
                    </>}
                    <button type="button" data-menu-button="advanced" aria-expanded={menu === 'advanced'} onClick={() => toggle('advanced')}>Advanced {menu === 'advanced' ? '▴' : '▾'}</button>
                    <span className="bxw-end">
                        <div className="bxw-views" role="group" aria-label="Workflow view">{stepperViews.map((id, i) => <button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)}>{i + 1} {id[0].toUpperCase() + id.slice(1)}{id === 'check' && check && !check.result.document ? <small className="is-warn">not runnable</small> : id === 'check' && generalNotes > 0 ? <small>{generalNotes} note{generalNotes === 1 ? '' : 's'}</small> : null}</button>)}</div>
                        <label className="bxw-ack"><input type="checkbox" checked={ack} onChange={e => setAck(e.target.checked)} />Acknowledge live robot execution</label>
                        <button type="button" className="bxw-run" disabled={busy || !connected || !ack} title={runBlocked ?? runSentence} onClick={() => void submit()}>Run</button>
                    </span>
                </>}
            </div>
            <section className="bxw-menu bxw-menu-open" data-menu="open" aria-label={isLiquidTab ? 'Open a saved liquid class' : 'Open a saved method'} hidden={menu !== 'open'}>
                <header><b>Saved {isLiquidTab ? 'liquid classes' : 'methods'} <small>{libraryRows.length} on this page</small></b>
                    <span><button type="button" disabled={libraryOffset === 0} onClick={() => setLibraryOffset(Math.max(0, libraryOffset - 25))}>Previous library page</button><button type="button" disabled={libraryRows.length < 25} onClick={() => setLibraryOffset(libraryOffset + 25)}>Next library page</button>
                        <input aria-label="Library search" placeholder={isLiquidTab ? 'Search saved liquid classes' : 'Search saved methods'} value={librarySearch} onChange={e => { setLibrarySearch(e.target.value); setLibraryOffset(0); }} /><button type="button" className="bxw-x" aria-label="Close menu" onClick={() => setMenu('')}>×</button></span></header>
                <div className="bxw-menu-cols">
                    <div><h5>{isLiquidTab ? 'Liquid class' : 'Method'}</h5><BioXpChoiceList className="bxc-rows" label="Library entry" value={selected} options={libraryRows.map(row => ({ value: row.id, label: row.name, detail: `r${row.revision}` }))} onChange={id => { setSelected(id); setRevision(''); }} onCommit={id => { setSelected(id); setRevision(''); void open(id, ''); }} />{libraryRows.length === 0 && <small>Nothing saved yet.</small>}</div>
                    <div><h5>{isLiquidTab ? 'Revisions of the selected liquid class' : 'Revisions of the selected method'}</h5>{selected ? <BioXpChoiceList className="bxc-pills" label="Revision" value={revision} options={[{ value: '', label: 'Latest exact read' }, ...methodRows<MethodRecord>(revisions.data).map(row => ({ value: String(row.revision), label: String(row.revision) }))]} onChange={setRevision} /> : <small>Pick a {isLiquidTab ? 'liquid class' : 'method'} to list its revisions.</small>}</div>
                </div>
                <footer><button type="button" className="primary" disabled={!selected || storageBusy} onClick={() => void open()}>Open</button>
                    <button type="button" disabled={storageBusy} onClick={() => { delete saveTargets.current[saveTarget]; setActive({ ...clone(activeDraft), ...(Array.isArray(activeDraft.steps) ? { steps: (activeDraft.steps as MethodValue[]).map(duplicateNode), ...(Array.isArray(activeDraft.procedures) ? { procedures: (activeDraft.procedures as MethodValue[]).map(p => ({ ...p, ...(Array.isArray(p.steps) ? { steps: (p.steps as MethodValue[]).map(duplicateNode) } : {}) })) } : {}) } : {}) }); if (isLiquidTab) setSavedLiquid(null); else { setSavedMethod(null); setAck(false); resetAckOnReturn.current = false; } setNotice('Duplicated as an unsaved draft with new step identities.'); setMenu(''); }}>Duplicate</button>
                    <button type="button" onClick={() => download(collection === 'library' ? workspaceSnapshot(activeDraft, { bindings, dependencies, initialState }) : activeDraft, `${String(activeDraft.name || 'method')}.json`)}>Export draft JSON</button>
                    <button type="button" disabled={!selected || storageBusy} onClick={() => void storage(async () => download(await methodsGet(`${collection}/${enc(selected)}/export`, revision ? { revision } : undefined), 'method-export.json'))}>Export saved revision</button>
                    <label className="bxw-file">Import JSON<input aria-label="Import JSON" disabled={storageBusy} type="file" accept="application/json,.json" onChange={e => { const file = e.target.files?.[0], version = editVersion.current; try { e.target.value = ''; } catch { /* ignore */ } if (file) void storage(async () => { const value = JSON.parse(await file.text()); if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Import must contain an object.'); if (version !== editVersion.current) { setNotice('Import completed after an edit or tab change; editable draft retained. Import again explicitly.'); return; } const hydrated = workspaceHydrate(value); delete saveTargets.current[saveTarget]; setActive(hydrated.method); if (collection === 'library') { setValues(hydrated.inputs); setAck(false); resetAckOnReturn.current = false; } if (collection === 'liquid-classes') setSavedLiquid(null); else setSavedMethod(null); setNotice('Imported into a new unsaved draft; existing identities were not overwritten.'); setMenu(''); }); }} /></label>
                    <span className="bxw-end"><label>Compare from revision<input aria-label="Compare from revision" placeholder="number" value={fromRevision} onChange={e => setFromRevision(e.target.value)} /></label><button type="button" disabled={!selected || !revision || !fromRevision || storageBusy} onClick={() => void storage(async () => setDiff(await methodsGet(`${collection}/${enc(selected)}/diff`, { from_revision: fromRevision, to_revision: revision })))}>Revision diff</button></span>
                </footer>
                {diff !== undefined && <section aria-label="Revision changes"><h4>Changes</h4><ul>{methodRows<MethodValue>(object(diff).changes).map((c, i) => <li key={i}>{String(c.op)} {String(c.path)}</li>)}</ul></section>}
            </section>
            <section className="bxw-menu bxw-menu-new" data-menu="new" aria-label={isLiquidTab ? 'New liquid class' : 'New method'} hidden={menu !== 'new'}>
                <button type="button" disabled={storageBusy} onClick={() => { delete saveTargets.current[saveTarget]; if (!isLiquidTab) { setValues({ bindings: {}, dependencies: {}, initialState: {} }); setAck(false); resetAckOnReturn.current = false; } setActive(isLiquidTab ? { schema: 'bms.bioxp-liquid-class.v1', name: '' } : newMethod()); if (isLiquidTab) setSavedLiquid(null); else setSavedMethod(null); setMenu(''); setView('deck'); }}>New</button>
                {!isLiquidTab && <><button type="button" disabled={storageBusy || !ex.some(sample => object(sample.method).name === 'PCR')} onClick={() => { const sample = ex.find(sample => object(sample.method).name === 'PCR'); if (sample) createExperiment(sample); }}>New PCR</button>
                <section aria-label="New experiment" className="bioxp-new-experiment">
                    <h5>Start from a workflow · {ex.length}</h5>
                    <BioXpChoiceList className="bxc-rows" label="Workflow kind" value={workflowKind} options={ex.map(sample => ({ value: String(sample.id), label: String(sample.name ?? object(sample.method).name), detail: 'outline' }))} onChange={id => { setWorkflowKind(id); setSeparation(''); }} />
                    {variants.length > 0 && <><h5>Purification approach</h5><BioXpChoiceList className="bxc-rows" label="Purification approach" value={separation} options={[{ value: 'external', label: 'Operator / external separation' }, ...variants.map(variant => ({ value: String(variant.id), label: String(variant.label) }))]} onChange={setSeparation} /></>}
                    {variants.find(v => v.id === separation) && <p>{String(variants.find(v => v.id === separation)?.description)}</p>}
                    <button type="button" className="primary" disabled={storageBusy || !starter || variants.length > 0 && !separation} title={!starter ? 'Pick a workflow first.' : variants.length > 0 && !separation ? 'Pick a purification approach first.' : undefined} onClick={() => { const sample = variants.find(v => v.id === separation) ?? starter; if (sample) createExperiment(sample); }}>New experiment</button>
                    <small>An outline carries the steps only. Amounts, wells, temperatures and times stay yours to author.</small>
                </section></>}
            </section>
            {isBeta && !isLiquidTab && <section className="bxw-menu bxw-menu-settings" data-menu="settings" aria-label="Method settings" hidden={menu !== 'settings'}>
                <header><b>Method settings</b><button type="button" className="bxw-x" aria-label="Close menu" onClick={() => setMenu('')}>×</button></header>
                <div className="bxw-menu-settings-body">
                    {methodErrorPolicyControl}
                    {pressureTraceControl}
                    <div className="bxw-menu-settings-actions">
                        <button type="button" aria-expanded={previewOpen} onClick={() => { if (!previewOpen) setView('check'); setPreviewOpen(!previewOpen); setMenu(''); }}>Step-by-step preview</button>
                        <button type="button" disabled={!freshCheck} onClick={() => { download({ method: currentInput.method, compilation: freshCheck!.result }, `${String(draft.name || 'method')}-plan.json`); setMenu(''); }}>Export plan</button>
                    </div>
                </div>
            </section>}
            {!isLiquidTab && <section className="bxw-menu bxw-menu-advanced" data-menu="advanced" aria-label="Advanced" hidden={menu !== 'advanced'}>
                <header><b>Advanced</b><button type="button" className="bxw-x" aria-label="Close menu" onClick={() => setMenu('')}>×</button></header>
                <div ref={setAdvancedHost} />
                <details ref={examplesRef} className="bioxp-method-fixtures"><summary>Examples & software fixtures</summary>
<label>Scientific example<select aria-label="Scientific example" disabled={storageBusy} value="" onChange={e => { const sample = ex[Number(e.target.value)]; if (sample) { delete saveTargets.current[saveTarget]; setActive(clone(object(sample.method ?? sample))); setValues({ bindings: clone(object(sample.bindings)), dependencies: clone(object(sample.dependencies)), initialState: clone(object(sample.initial_state)) }); setSavedMethod(null); setAck(false); resetAckOnReturn.current = false; } }}><option value="">Choose a skeleton…</option>{ex.map((sample, i) => <option key={i} value={i}>{String(sample.name ?? object(sample.method).name ?? i)}</option>)}</select></label>
<label>Bound software fixture<select aria-label="Bound software fixture" disabled={storageBusy} value="" onChange={e => { const fixture = object(ex[Number(e.target.value)]?.bound_fixture); if (fixture.method) { delete saveTargets.current[saveTarget]; setActive(clone(object(fixture.method))); setValues({ bindings: clone(object(fixture.bindings)), dependencies: clone(object(fixture.dependencies)), initialState: clone(object(fixture.initial_state)) }); setSavedMethod(null); setAck(false); resetAckOnReturn.current = false; setNotice(String(fixture.fixture_provenance ?? 'Software fixture only; not scientific or physical qualification.')); } }}><option value="">Choose explicit test inputs…</option>{ex.map((sample, i) => sample.bound_fixture ? <option key={i} value={i}>{String(sample.name ?? object(sample.method).name ?? i)} · software fixture only</option> : null)}</select></label>
</details>
                <details><summary>Parameters, expressions and bindings</summary><MethodFields label="Parameters" schema={properties.parameters ?? methodParameterSchema} rootSchema={rootSchema} value={activeDraft.parameters ?? []} onChange={v => setActive({ ...activeDraft, parameters: v })} /><MethodFields label="Bindings" schema={methodBindingsSchema(activeDraft, catalog.data ?? {})} value={bindings} onChange={v => setBindings(object(v))} />
<select aria-label="Parameter preset" value="" onChange={e => void storage(async () => { const preset = await methodsGet<MethodRecord>(`presets/${enc(e.target.value)}`); setBindings(clone(object(preset.method.bindings))); setDependencies(clone(object(preset.method.dependencies))); })}><option value="">Load preset…</option>{methodRows<MethodRecord>(presets.data).map(p => <option key={p.id} value={p.id}>{p.name}</option>)}</select>
<button type="button" disabled={storageBusy} onClick={() => void storage(async () => { const preset = await methodsSave('presets', { schema: 'bms.bioxp-method-preset.v1', name: String(activeDraft.name), bindings: clone(bindings), dependencies: clone(dependencies) }, null); await methodsGet(`presets/${enc(preset.id)}/revisions/${preset.revision}`); await presets.refetch(); setNotice('Parameter preset saved.'); })}>Save parameter preset</button>
</details>
                <details><summary>Procedures and pinned dependencies</summary><BioXpMethodProcedures catalog={catalog.data ?? {}} rootSchema={rootSchema} value={activeDraft.procedures} onChange={v => setActive({ ...activeDraft, procedures: v })} /><MethodFields label="Dependencies" value={dependencies} onChange={v => setDependencies(object(v))} /></details>
                <details><summary>Tip policy and initial assumptions</summary><MethodFields label="Tip policy" schema={properties.tip_policy ?? methodTipPolicySchema} rootSchema={rootSchema} value={activeDraft.tip_policy} onChange={v => setActive({ ...activeDraft, tip_policy: v })} /><MethodFields label="Initial assumptions" value={initialState} onChange={setInitialState} /><p>Planned contents are not observed robot state.</p></details>
                <details onToggle={e => { if (e.currentTarget.open) setAdvancedMethodVisited(true); }}><summary>All method fields and advanced controls</summary>{advancedMethodVisited && <MethodFields label="Method" schema={rootSchema} value={activeDraft} onChange={v => setActive(object(v))} />}</details>
                {String(activeDraft.schema).startsWith('bms.bioxp-workflow-draft.') && <button type="button" disabled={storageBusy} onClick={() => void storage(async () => { const migrated = await methodsPost<MethodValue>('migrate', { method: clone(activeDraft) }); setActive(object(migrated.method ?? migrated)); setNotice('Migrated into an editable method; original legacy content is retained by the migration contract. Save explicitly to create a revision.'); })}>Migrate legacy draft</button>}
            </section>}
        </div>
        {error && <p role="alert">{error} No automatic execution retry.</p>}{notice?.tab === tab && <p role="status">{notice.text}</p>}
        {(catalog.isError || schema.isError) && <p role="status">Authoring catalog/schema unavailable. Existing raw values are retained; no robot connection is required for these reads.</p>}
        <div role="tabpanel" id="method-editor-panel" aria-labelledby={`method-tab-${['Methods', 'Liquid classes', 'Runs'].indexOf(tab)}`} hidden={tab === 'Runs'}>
            {isLiquidTab ? <>{String(activeDraft.schema).startsWith('bms.bioxp-workflow-draft.') && <button type="button" disabled={storageBusy} onClick={() => void storage(async () => { const migrated = await methodsPost<MethodValue>('migrate', { method: clone(activeDraft) }); setActive(object(migrated.method ?? migrated)); setNotice('Migrated into an editable method; original legacy content is retained by the migration contract. Save explicitly to create a revision.'); })}>Migrate legacy draft</button>}<label>Source starter variant<select aria-label="Source starter variant" value="" onChange={e => { const entry = methodRows<MethodValue>(starters.data)[Number(e.target.value)]; if (entry) { delete saveTargets.current['liquid-classes']; setActive({ ...clone(entry), name: String(entry.name ?? entry.id) }); setSavedLiquid(null); } }}><option value="">Choose an exact source context…</option>{methodRows<MethodValue>(starters.data).map((entry, i) => <option key={String(entry.id)} value={i}>{String(entry.name || entry.id)} · revision {String(entry.revision)}{plainContext(entry.context) ? ` · ${plainContext(entry.context)}` : ''}</option>)}</select></label><button type="button" disabled={storageBusy} onClick={() => void storage(async () => download(await methodsGet('liquid-classes/source'), 'Cavro-source-catalog.json'))}>Export original source catalog</button>{plainContext(liquid.context) && <p>Context: {plainContext(liquid.context)}</p>}<p>Requested, resolved, emitted and reported-applied are separate values. Blank source values are not zero. T10 design intent does not establish adapter or consumable support.</p><RepairWorkspaceClassEditor catalog={catalog.data} schema={schema.data?.liquid_class_schema ? object(schema.data.liquid_class_schema) as Schema : liquidClassEditorSchema} value={liquid} onChange={setActive} />
                <button type="button" onClick={() => { delete saveTargets.current['liquid-classes']; setLiquid(clone(liquid)); setSavedLiquid(null); setNotice('Selected class content pinned into a new draft; original revision is unchanged. Applied status is not inferred.'); }}>Pin selected current entry as new class</button>
            </> : <>
                <RepairWorkspaceContext.Provider value={{ method: activeDraft, dependencies, entries: methodRows<MethodValue>(starters.data), pin: entry => { const existing = dependencies.liquid_classes; if (existing !== undefined && !Array.isArray(existing)) { setNotice('Selected exact content retained in Transfer. Existing non-array dependencies are unchanged.'); return; } setDependencies({ ...dependencies, liquid_classes: [...(Array.isArray(existing) ? existing : []).filter(row => object(row).id !== entry.id || object(row).revision !== entry.revision), clone(entry)] }); } }}>
                <BioXpWorkflowProfilesContext.Provider value={{ profiles: [...(Array.isArray(plates.data?.profiles) ? plates.data!.profiles as MethodValue[] : []), ...publishedTipProfiles(methodRows<MethodValue>(starters.data))], custodyObjects: Array.isArray(object(object(catalog.data?.authoring).custody).objects) ? object(object(catalog.data?.authoring).custody).objects as MethodValue[] : [], loading: starters.isLoading, error: starters.isError, pin: profile => { if (dependencies.labware_profiles !== undefined && !Array.isArray(dependencies.labware_profiles)) setNotice('Profile identity assigned. Retained null/expression profile dependencies were not replaced; edit Dependencies explicitly to pin its source metadata.'); editVersion.current++; setValues(previous => ({ ...previous, dependencies: pinLabwareProfile(previous.dependencies, profile) })); } }}>
                <BioXpMethodDeckWorkbench uiLayout={uiLayout} holderTargets={mapHolderTargets} view={view} onView={setView} advancedHost={advancedHost} checkLeft={checkLeft} checkRight={checkRight} onShowExamples={() => { setMenu('advanced'); const panel = examplesRef.current; if (panel) { panel.open = true; setTimeout(() => panel.querySelector<HTMLSelectElement>('select')?.focus(), 0); } }} key={`method-${authoringEpoch}`} method={activeDraft} onChange={setActive} bindings={bindings} onBindingsChange={setBindings} catalog={catalog.data ?? {}} rootSchema={rootSchema} findings={methodStepFindings(check?.result, check ? object(check.input.method) : draft)} preview={freshCheck?.result} initialState={methodInitialState(freshCheck?.result.simulation, currentInput.initial_state)} dependencies={dependencies} recordedAlignment={typeof headReference.data === 'number' ? headReference.data : null} onRefreshAlignment={() => void headReference.refetch()} executionInput={currentInput} executionContext={{ pinned: unchangedSinceSave && savedMethod ? { id: savedMethod.id, revision: savedMethod.revision } : null, basis: savedMethod ? { id: savedMethod.id, revision: savedMethod.revision, edited: !unchangedSinceSave } : null, generation }} />
                </BioXpWorkflowProfilesContext.Provider></RepairWorkspaceContext.Provider>
                {previewOpen && check && <details open className="bxw-preview"><summary>Step-by-step preview</summary><BioXpMethodApplicationFields value={check.result.resolved} /><BioXpMethodPreview result={check.result} initialState={check.input.initial_state} custodyDestinations={Array.isArray(object(object(catalog.data?.authoring).custody).destinations) ? object(object(catalog.data?.authoring).custody).destinations as MethodValue[] : []} /></details>}
            </>}
        </div>
        <div role="tabpanel" id="method-runs-panel" aria-labelledby="method-tab-2" hidden={tab !== 'Runs'}>
            {isBeta ? (
                <BioXpBetaRunsSplit
                    history={history}
                    robotJobs={robotRunRows}
                    runsLoading={runs.isFetching}
                    runsSearch={runsSearch}
                    runsOffset={runsOffset}
                    onRunsSearchChange={setRunsSearch}
                    onRunsOffsetChange={setRunsOffset}
                    onRefreshRuns={() => void runs.refetch()}
                    discoveryError={discovery.isError ? bioXpErrorText(discovery.error) : null}
                    run={run}
                    runTitle={runDisplayTitle}
                    runStatus={runStatus}
                    runPhase={runPhase}
                    runIsTerminal={runIsTerminal}
                    runPending={runPending}
                    runMessage={runMessage}
                    runContext={activeRunContext}
                    runContextError={runContext.isError}
                    liveObservation={liveObservation}
                    accepted={accepted}
                    visibleReport={visibleReport}
                    provenance={reportProvenance(visibleReport)}
                    occurrence={occurrence}
                    nativeAction={nativeAction}
                    recoveryInitialState={recoveryInitialState}
                    recoveryEvidence={recoveryEvidence}
                    onOccurrenceChange={setOccurrence}
                    onNativeActionChange={setNativeAction}
                    onRecoveryInitialStateChange={setRecoveryInitialState}
                    onSelectHistory={selectHistoryEntry}
                    onSelectRobotJob={selectRobotJobEntry}
                    onClone={cloneRunToDraft}
                    onLoadReport={loadRunReport}
                    onExportJson={() => {
                        if (visibleReport) download(visibleReport, `${String(visibleReport.job_id)}-report.json`);
                        else if (run && Object.keys(run.snapshot).length) download(run.snapshot, `${run.jobId}-snapshot.json`);
                    }}
                    onCreateRecovery={() => void recovery()}
                    onHeld={showHeldRun}
                    onObserved={setLiveObservation}
                    jobDisplayName={jobDisplayName}
                    formatWhen={when}
                    generation={generation}
                    connected={connected}
                    controlsEnabled={controlsEnabled}
                    visible={visible && (tab === 'Runs' || tab === 'Methods')}
                    busy={busy}
                    storageBusy={storageBusy}
                    busyRef={busyRef}
                    onBusyChange={setBusy}
                />
            ) : <>
                <h3>Runs</h3>
                <section aria-label="Run history"><h4>Started from this browser</h4>{history.length === 0 && <p>No runs started here yet.</p>}<ul>{history.map(entry => <li key={entry.jobId}><button type="button" aria-pressed={run?.jobId === entry.jobId} onClick={() => selectHistoryEntry(entry)}>{entry.name} · {when(entry.startedAt)}{entry.refused ? ' · not started' : ''}</button></li>)}</ul></section>
                <details><summary>Recent robot jobs</summary><label>Search recent jobs<input aria-label="Run search" value={runsSearch} onChange={e => { setRunsSearch(e.target.value); setRunsOffset(0); }} /></label><button type="button" disabled={runsOffset === 0} onClick={() => setRunsOffset(Math.max(0, runsOffset - 25))}>Previous run page</button><button type="button" disabled={runsOffset >= 75 || robotRunRows.length < 25} onClick={() => setRunsOffset(Math.min(75, runsOffset + 25))}>Next run page</button><button type="button" onClick={() => void runs.refetch()}>Refresh runs</button>
                <ul>{robotRunRows.map(job => <li key={job.job_id}><button type="button" onClick={() => selectRobotJobEntry(job)}>{jobDisplayName(job)} · {when(job.created_at)} · {job.status}</button></li>)}</ul><small>Latest jobs window from the robot, not complete history.</small></details>
                {discovery.isError && <p role="status">Robot run discovery unavailable: {bioXpErrorText(discovery.error)}</p>}
                {run && <section aria-label="Immutable method run"><h3>{runDisplayTitle}</h3><p>Started {when(run.startedAt)}{run.saved ? ` · saved revision ${run.saved.revision}` : Object.keys(run.snapshot).length ? ' · unsaved draft' : ' · robot run'} <BioXpCopyId label="job ID" value={run.jobId} /> <BioXpCopyId label="request key" value={run.key} /></p>{runMessage && <p role="status">{runMessage}</p>}<p>{runContext.data?.method === null ? 'No authored method snapshot was recorded for this robot job.' : 'An exact copy of this method is kept with the run; later edits never change it.'}</p>{runContext.isError && <p role="status">Original method context unavailable; native progress remains visible.</p>}
                    {run.refused ? <p>Definite pre-admission refusal; nothing started for this submission. No nonexistent-job polling.</p> : <BioXpWorkflowJobMonitor onHeld={showHeldRun} recoveryReport={visibleReport} onObserved={setLiveObservation} methodsFacade visible={visible && (tab === 'Runs' || tab === 'Methods')} jobId={run.jobId} generation={generation} connected={connected} controlsEnabled={controlsEnabled} busyRef={busyRef} onBusyChange={setBusy} submitting={busy} pending={runPending} acceptedJob={accepted} />}
                    {object(liveObservation).job_id === run.jobId && <BioXpMethodProgress report={object(object(object(liveObservation).execution).runtime_state)} context={activeRunContext} />}
                    <button type="button" disabled={storageBusy} onClick={cloneRunToDraft}>Clone original method</button>
                    <button type="button" disabled={storageBusy} onClick={loadRunReport}>Load method report</button>
                    {visibleReport && <><h4>Report</h4><BioXpMethodProgress report={visibleReport} context={activeRunContext} /><BioXpMethodApplicationFields value={report} /><button type="button" onClick={() => download(report, `${String(report!.job_id)}-report.json`)}>Export report</button>
                        <label>Exact recovery occurrence<select aria-label="Exact recovery occurrence" value={occurrence} onChange={e => { setOccurrence(e.target.value); setNativeAction(''); }}><option value="">Select original occurrence…</option>{reportProvenance(report).map((p: unknown, index: number) => <option key={String(object(p).occurrence_id)} value={String(object(p).occurrence_id)}>Step {index + 1}: {occurrenceSteps({ provenance: reportProvenance(report) } as MethodCompile, object(object(report?.method_snapshot).method)).get(String(object(p).occurrence_id))?.label ?? String(object(p).step_id ?? 'step')}</option>)}</select></label>
                        <label>Exact native action<select aria-label="Recovery native action" value={nativeAction} onChange={e => setNativeAction(e.target.value)}><option value="">Whole authored occurrence (review partial children)</option>{reportProvenance(report).filter(p => p.occurrence_id === occurrence).flatMap(p => Array.isArray(p.native_action_ids) ? p.native_action_ids : []).map((action, index) => <option key={String(action)} value={String(action)}>Robot action {index + 1}</option>)}</select></label>
                        <p>Unspecified recovery assumptions retain the original snapshot. Select null or edit explicitly to override; current next-draft assumptions are separate.</p><MethodFields label="Recovery initial assumptions" value={recoveryInitialState} onChange={setRecoveryInitialState} />{recoveryEvidence && <p role="status">Recovery draft prepared from the original run.</p>}<button type="button" disabled={storageBusy || !occurrence} onClick={() => void recovery()}>Create recovery draft</button><p>Whole original method for editing, not a runnable suffix or a physical inventory. New draft only, never Continue-as-retry. Review partial effects, generated setup and excluded actions explicitly; no automatic lift, load or aspiration replay.</p></>}
                </section>}
            </>}
        </div>
    </section>;
}
