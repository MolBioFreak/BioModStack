import { useEffect, useId, useLayoutEffect, useRef, useState, type CSSProperties, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { BioXpChoiceList } from './BioXpChoiceList';
import { BioXpMethodDeckChecklist } from './BioXpMethodDeckChecklist';
import { methodPages, pageProvenance, pageNativeActions, pageState } from '../lib/bioxpMethodPages';
import { methodManipulations, manipulationText } from '../lib/bioxpMethodManipulations';
import { BioXpMethodPageSummary } from './BioXpMethodPageSummary';
import { stageDeck } from '../lib/bioxpMethodStageDeck';
import { custodySteps, doorAfter } from '../lib/bioxpMethodCustodySteps';
import { BioXpMethodStageAnnotations } from './BioXpMethodStageAnnotations';
import { BioXpMethodStageTimeline, BioXpMethodStageMarkers } from './BioXpMethodStageTimeline';
import { stageTimeline } from '../lib/bioxpMethodTimeline';
import { BioXpMethodExecutionText } from './BioXpMethodExecutionText';
import { insertMethodAction, methodCanvasEntries, editCanvasNode, plateBoundEndpoint, methodCarryLinks, duplicateCanvasNode, isThermalProgram } from '../lib/bioxpMethodCanvas';
import { thermalTimerWait } from '../lib/bioxpMethodThermal';
import { methodInitialState, methodStateAfter } from '../lib/bioxpMethodSimulation';
import type { MethodCompile } from '../lib/bioxpMethods';
import type { BioXpOperatorJsonSchema as Schema } from '../lib/bioxpClient';
import type { MethodCatalog, MethodFinding, MethodValue } from '../lib/bioxpMethods';
import { methodInputBinding, removeMethodInputParameters } from '../lib/bioxpMethodInputBinding';
import { deckRegions, deckResources, deckStations, holderMarkers, type BioXpDeckSelection, type HolderTarget } from '../lib/bioxpWorkflowDeck';
import type { WorkflowDeckPlan } from '../lib/bioxpWorkflowPlan';
import { BioXpWorkflowDeck } from './BioXpWorkflowDeck';
import { BioXpMethodPreparation } from './BioXpMethodPreparation';
import { BioXpMethodPlateLayer } from './BioXpMethodPlateLayer';
import { BioXpWorkflowMaterials } from './BioXpWorkflowMaterials';
import { BioXpPlateSheet } from './BioXpPlateSheet';
import { BioXpMethodStartingDeck, isStartingDeckStation } from './BioXpMethodStartingDeck';
import { BioXpMethodPipettingEditor } from './BioXpMethodPipettingEditor';
import { BioXpMethodCustodyEditor, custodyMethodActions, custodyMetadata } from './BioXpMethodCustodyEditor';
import { isMethodNumber, methodNumber } from '../lib/bioxpMethodNumber';
import { BioXpMethodThermalEditor, thermalMethodActions } from './BioXpMethodThermalEditor';
import { MethodOutline, MethodFields, methodBindingsSchema, object, findMethodNode } from './BioXpMethodFields';
import { BioXpBetaTipRackPanel, BioXpBetaTipsStep, type TipTrayNumber } from './BioXpBetaTipsStep';
import { useBioXpUiLayout, type BioXpUiLayout } from '../lib/bioxpUiLayout';

export type BioXpMethodView = 'deck' | 'tips' | 'steps' | 'check';
const CLASSIC_VIEWS: [BioXpMethodView, string][] = [['deck', 'Deck'], ['steps', 'Steps'], ['check', 'Check']];
const BETA_VIEWS: [BioXpMethodView, string][] = [['deck', 'Deck'], ['tips', 'Tips'], ['steps', 'Steps'], ['check', 'Check']];

const TIP_WELL_INDEX = (well: string): number => {
    const trimmed = well.trim().toUpperCase();
    const row = trimmed.charCodeAt(0) - 65;
    const col = Number(trimmed.slice(1)) - 1;
    return row >= 0 && row < 8 && Number.isInteger(col) && col >= 0 && col < 12 ? row * 12 + col : -1;
};

/** Derives immediate 96-well tip occupancy by tray (1-4) from method.starting_deck / deck_plan.tip_racks. */
function startingTipOccupancy(method: MethodValue, plan: WorkflowDeckPlan): Record<number, boolean[]> | undefined {
    const tips: Record<number, boolean[]> = {};
    const applyEntry = (trayValue: unknown, raw: unknown) => {
        const tray = Number(trayValue);
        if (!Number.isInteger(tray) || tray < 1 || tray > 4) return;
        const entry = object(raw);
        if (Array.isArray(entry.occupancy) && entry.occupancy.length === 96) {
            tips[tray] = entry.occupancy.map(Boolean);
            return;
        }
        if (entry.tips === 'full') {
            tips[tray] = Array(96).fill(true);
            return;
        }
        if (entry.tips === 'empty') {
            tips[tray] = Array(96).fill(false);
            return;
        }
        const available = object(entry.tips).available;
        if (Array.isArray(available)) {
            const occupied = Array(96).fill(false);
            for (const well of available) {
                const index = typeof well === 'string' ? TIP_WELL_INDEX(well) : -1;
                if (index >= 0) occupied[index] = true;
            }
            tips[tray] = occupied;
        }
    };
    const startingRacks = object(method.starting_deck).tip_racks;
    if (Array.isArray(startingRacks)) {
        for (const rack of startingRacks) applyEntry(object(rack).tray, rack);
    } else if (startingRacks && typeof startingRacks === 'object') {
        for (const [tray, rack] of Object.entries(object(startingRacks))) applyEntry(tray, rack);
    }
    for (const rack of plan.tip_racks ?? []) applyEntry(rack.tray, rack);
    return Object.keys(tips).length ? tips : undefined;
}

/** Selection and setup are draft-only. Bound edits stay with the existing binding owner. */
export function BioXpMethodDeckWorkbench({ method, onChange, catalog, rootSchema, findings, flat = false, actionProperties, bindings = {}, onBindingsChange, preview, initialState, dependencies = {}, onShowExamples, executionInput, executionContext, recordedAlignment = null, onRefreshAlignment, holderTargets = [], view: viewProp, onView, advancedHost, checkLeft, checkRight, uiLayout: uiLayoutProp }: {
    /** Deck, Tips (Beta), Steps or Check; owned here unless the caller draws the switch. */
    view?: BioXpMethodView; onView?: (view: BioXpMethodView) => void;
    uiLayout?: BioXpUiLayout;
    /** Where the developer panels are drawn; below the frame when absent. */
    advancedHost?: HTMLElement | null;
    /** Check tab content for the left and right columns. */
    checkLeft?: ReactNode; checkRight?: ReactNode;
    holderTargets?: HolderTarget[];
    recordedAlignment?: number | null; onRefreshAlignment?: () => void;
    executionInput?: MethodValue;
    executionContext?: { pinned: { id: string; revision: number } | null; basis: { id: string; revision: number; edited: boolean } | null; generation: number };
    onShowExamples?: () => void;
    method: MethodValue; onChange: (method: MethodValue) => void; catalog: MethodCatalog;
    rootSchema: Schema; findings?: MethodFinding[]; flat?: boolean;
    bindings?: MethodValue; onBindingsChange?: (bindings: MethodValue) => void;
    preview?: MethodCompile; initialState?: unknown; dependencies?: MethodValue;
    actionProperties?: (node: MethodValue, onChange: (node: MethodValue) => void) => React.ReactNode;
}) {
    const contextUiLayout = useBioXpUiLayout();
    const uiLayout = uiLayoutProp ?? contextUiLayout;
    const isBeta = uiLayout === 'beta';
    const [selectedTray, setSelectedTray] = useState<TipTrayNumber>(1);
    const [selection, setSelection] = useState<BioXpDeckSelection>({ station: '', wells: [] });
    const [selectedId, setSelectedId] = useState(() => String(object(method.editor_state).instrument_path ?? ''));
    const [transferMode, setTransferMode] = useState('class');
    const [sequenceOnly, setSequenceOnly] = useState(false);
    const [pageId, setPageId] = useState('starting-deck');
    const [previewReference, setPreviewReference] = useState('recorded');
    const [setupOpen, setSetupOpen] = useState(false);
    const [plateId, setPlateId] = useState('');
    const [wellContents, setWellContents] = useState(false);
    const [carryPlate, setCarryPlate] = useState<string | null>(null);
    const [carryNotice, setCarryNotice] = useState('');
    const [editorOpen, setEditorOpen] = useState(false);
    const [expanded, setExpanded] = useState(false);
    const [emptyInstrument, setEmptyInstrument] = useState('');
    const sheetRef = useRef<HTMLElement>(null);
    const [editorHost, setEditorHost] = useState<HTMLDivElement | null>(null);
    const returnFocus = useRef<HTMLElement | SVGElement | null>(null);
    const activationOrigin = useRef<HTMLElement | SVGElement | null>(null);
    const [occurrence, setOccurrence] = useState('');
    const [waitTimer, setWaitTimer] = useState('');
    const [connecting, setConnecting] = useState(false);
    const [toolsOpen, setToolsOpen] = useState(false);
    const [addHost, setAddHost] = useState<HTMLDivElement | null>(null);
    const [connectionSource, setConnectionSource] = useState<BioXpDeckSelection | null>(null);
    const [ownView, setOwnView] = useState<BioXpMethodView>('deck');
    const rawView = viewProp ?? ownView;
    const view: BioXpMethodView = !isBeta && rawView === 'tips' ? 'deck' : rawView;
    const setView = (next: BioXpMethodView) => { setOwnView(next); onView?.(next); };
    const [wellMenu, setWellMenu] = useState<{ left: number; top?: number; bottom?: number; at?: [number, number] } | null>(null);
    const popRef = useRef<HTMLDivElement>(null);
    const [deckToolsHost, setDeckToolsHost] = useState<HTMLDivElement | null>(null);
    const [navHost, setNavHost] = useState<HTMLDivElement | null>(null);
    const frameRef = useRef<HTMLDivElement>(null), mapRef = useRef<HTMLElement>(null);
    // The well menu is measured once drawn, then put beside its well, on the side that hides the fewest wells and labels.
    useLayoutEffect(() => {
        const host = mapRef.current, pop = popRef.current;
        if (!wellMenu?.at || !host || !pop) return;
        const box = host.getBoundingClientRect(), width = pop.offsetWidth, height = pop.offsetHeight, [x, y] = wellMenu.at;
        const marks = [...host.querySelectorAll('[data-well], svg text')].map(el => { const r = el.getBoundingClientRect(); return { l: r.left - box.left, t: r.top - box.top, r: r.right - box.left, b: r.bottom - box.top, cost: el.tagName === 'text' ? 8 : 1 }; });
        let best: { left: number; top: number; score: number } | null = null;
        for (let left = 8; left + width <= box.width - 8; left += 10) for (let top = 8; top + height <= box.height - 8; top += 10) {
            if (x > left - 12 && x < left + width + 12 && y > top - 12 && y < top + height + 12) continue;
            const away = Math.hypot(Math.max(left - x, 0, x - left - width), Math.max(top - y, 0, y - top - height));
            if (away > 70) continue;
            const score = marks.reduce((sum, m) => sum + (m.r > left && m.l < left + width && m.b > top && m.t < top + height ? m.cost : 0), 0) + away / 100;
            if (!best || score < best.score) best = { left, top, score };
        }
        const spot = best ?? { left: Math.max(8, Math.min(x + 20, box.width - width - 8)), top: Math.max(8, Math.min(y - 40, box.height - height - 8)) };
        setWellMenu(spot.top + height / 2 > box.height / 2 ? { left: spot.left, bottom: Math.max(8, box.height - spot.top - height) } : { left: spot.left, top: spot.top });
    }, [wellMenu]);
    const fitHost = useRef<{ scroller: HTMLElement | null; pad: number; asked?: number } | null>(null);
    // A tab change starts clean: no open editor, menu or half-made connection. Deck and Tips show the starting deck.
    const shownView = useRef(view);
    useEffect(() => {
        if (shownView.current === view) return; shownView.current = view;
        setEditorOpen(false); setToolsOpen(false); setWellMenu(null); setConnecting(false); setConnectionSource(null);
        if (view === 'deck' || view === 'tips') { setPageId('starting-deck'); setOccurrence(''); }
    }, [view]);
    // Reset cached layout metrics when toggling Classic <-> Beta UI so column heights recompute cleanly.
    useEffect(() => { fitHost.current = null; }, [uiLayout]);
    // The three columns fill the window below the toolbar, so the whole deck is on screen.
    useLayoutEffect(() => {
        const fit = () => {
            const frame = frameRef.current, grid = frame?.querySelector<HTMLElement>('.bxw-grid');
            if (!frame || !grid || grid.offsetParent === null) return;
            if (!fitHost.current) {
                let scroller: HTMLElement | null = frame.parentElement, pad = 0;
                while (scroller && !/(auto|scroll)/.test(getComputedStyle(scroller).overflowY)) { pad += parseFloat(getComputedStyle(scroller).paddingBottom) || 0; scroller = scroller.parentElement; }
                if (scroller) pad += parseFloat(getComputedStyle(scroller).paddingBottom) || 0;
                fitHost.current = { scroller, pad };
            }
            const { scroller, pad } = fitHost.current;
            const below = frame.getBoundingClientRect().bottom - grid.getBoundingClientRect().bottom;
            const top = scroller ? grid.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop : grid.getBoundingClientRect().top + window.scrollY;
            const height = Math.max(600, Math.floor((scroller ? scroller.clientHeight : window.innerHeight) - top - below - pad - 2));
            if (fitHost.current.asked === height) return;
            fitHost.current.asked = height;
            frame.style.setProperty('--bxw-h', `${height}px`);
            // Margins this code cannot see (page gutters) still count: take off whatever the page overflows by.
            const page = scroller ?? document.documentElement, over = page.scrollHeight - page.clientHeight;
            if (over > 0 && over < 80) frame.style.setProperty('--bxw-h', `${Math.max(600, height - over)}px`);
        };
        fit(); window.addEventListener('resize', fit);
        return () => window.removeEventListener('resize', fit);
    }, [view, sequenceOnly, editorOpen, expanded, uiLayout]);
    const occurrenceState = occurrence ? methodStateAfter(preview?.simulation, initialState, occurrence) : undefined;
    const openEditor = () => { const active = activationOrigin.current ?? document.activeElement as HTMLElement; if (!sheetRef.current?.contains(active)) returnFocus.current = active; activationOrigin.current = null; setEditorOpen(true); setWellMenu(null); requestAnimationFrame(() => { const body = sheetRef.current?.querySelector('.bioxp-editor-body'); if (body) body.scrollTop = 0; }); };
    const closeEditor = () => { setEditorOpen(false); const origin = returnFocus.current; if (origin?.isConnected) origin.focus(); else document.querySelector<HTMLElement>('[aria-label="Workflow view"] button')?.focus(); };
    // React portal events follow the outline tree, not the visual sheet ancestor.
    useEffect(() => {
        const sheet = sheetRef.current;
        const dismiss = (event: KeyboardEvent) => { if (event.key === 'Escape' && editorOpen) { event.preventDefault(); event.stopPropagation(); closeEditor(); } };
        sheet?.addEventListener('keydown', dismiss);
        return () => sheet?.removeEventListener('keydown', dismiss);
    }, [editorOpen]);
    const selectStep = (id: string) => { setEmptyInstrument(''); setSelectedId(id); setSetupOpen(false); openEditor(); };
    /** The step list selects without opening settings, so the list stays in view. */
    const pickStep = (id: string) => { setEmptyInstrument(''); setSelectedId(id); setSetupOpen(false); };
    const [additionName, setAdditionName] = useState('');
    const [insertion, setInsertion] = useState('after');
    const nodes = Array.isArray(method.steps) ? method.steps as MethodValue[] : [];
    const entries = methodCanvasEntries(nodes);
    const selected = entries.find(e => e.path === selectedId)?.node ?? findMethodNode(nodes, selectedId) ?? findMethodNode(nodes, String(object(method.editor_state).selected_step_id ?? '')) ?? nodes[0];
    const selectedPath = entries.find(e => e.node === selected)?.path ?? '';
    const pages = methodPages(method);
    const pageIndex = Math.max(0, pages.findIndex(p => p.id === pageId));
    const page = pages[pageIndex];
    const inPage = (path: string) => page.paths.some(p => path === p || path.startsWith(p + '/'));
    const pageActions = pageNativeActions(page, preview);
    // Display only: without a robot reading, preview with P1 on the named well (labelled as assumed).
    const assumedAlignment = previewReference === 'recorded' && recordedAlignment == null;
    const alignment = previewReference === 'recorded' ? recordedAlignment ?? -1 : Number(previewReference);
    const manipulations = methodManipulations(preview, alignment);
    const pageActionIds = new Set(pageActions.map(a => String(a.action_id)));
    const pageEvents = manipulations.events.filter(e => pageActionIds.has(e.actionId));
    const projectionNotes = [...new Set(pageEvents.filter(e => !e.hazard).flatMap(e => e.notes))];
    const referenceBasis = assumedAlignment ? 'Robot head reference unavailable; well positions assume P1 on the named well (head reference -1). Active channels are selected independently for each action.' : `${previewReference === 'recorded' ? 'Recorded starting' : 'Preview-only planned'} head reference: ${alignment}. Active channels are selected independently for each action.`;
    const pageActivity = referenceBasis + '\n' + manipulationText(manipulations, pageActionIds);
    const workflowActivity = referenceBasis + '\n' + manipulationText(manipulations);
    const occurrencePaths = new Set(pageProvenance(page, preview).filter(p => Array.isArray(p.native_action_ids) && p.native_action_ids.length).map(p => p.path));
    const drawnInPage = (path: string) => inPage(path) && (!preview?.document || occurrencePaths.has(`/method${path}`));
    const pageAfter = pageState(page, pages, preview, initialState);
    const stageState = occurrenceState ?? pageAfter ?? undefined;
    const stageColor = ['#94a3b8', '#38bdf8', '#a78bfa', '#fbbf24', '#34d399', '#fb7185'][pageIndex % 6];
    const arrowId = useId();
    const turnPage = (index: number) => {
        setPageId(pages[index].id); setOccurrence(''); setEditorOpen(false); setSelection({ station: '', wells: [] });
        // Keep the method strip on this stage's first step; selection alone opens no editor.
        setSelectedId(pages[index].paths[0] ?? ''); setWellMenu(null);
    };
    useEffect(() => {
        const first = page.paths[0];
        const item = first ? document.querySelector<HTMLElement>(`.bioxp-method-sequence [data-method-path="${first}"]`)?.closest('li') : null;
        item?.scrollIntoView?.({ block: 'nearest' });
    }, [pageId]);
    useEffect(() => {
        if (!selectedId) return;
        const path = entries.find(e => e.path === selectedId || e.node.step_id === selectedId)?.path;
        const owner = path && pages.find(p => p.paths.some(root => path === root || path.startsWith(root + '/')));
        if (owner) setPageId(owner.id);
    }, [selectedId, nodes]);
    const thermalPrograms = entries.filter(e => isThermalProgram(e.node) && !entries.some(parent => e.path.startsWith(parent.path + '/') && isThermalProgram(parent.node)));
    const thermalEditing = !setupOpen && (emptyInstrument === 'LOC_TC' || !emptyInstrument && !!selected && isThermalProgram(selected));
    const programTitle = String(selected?.label || (['thermal_hold', 'incubate', 'thermal_setpoint'].includes(String(selected?.action)) ? 'Single temperature hold' : 'Temperature program'));
    const selectedRootIndex = Number(selectedPath.split('/')[2]);
    const contextName = (node: MethodValue) => String(node.label || (isThermalProgram(node) ? 'Temperature program' : node.action || node.type || 'Method step')).replaceAll('_', ' ');
    const station = deckStations.find(s => s.id === selection.station);
    const endpointReady = station?.locationId != null && selection.wells.length > 0;
    // Plates and strips open the enlarged plate sheet; tip racks keep their own grid.
    const paintable = ['plate', 'strip'].includes(deckResources.find(r => r.id === selection.station)?.kind ?? '');
    const moveReady = endpointReady && selection.wells.length === 1;
    const binding = methodInputBinding(method, selected ?? {}, bindings);
    const inputs = object(binding.inputs);
    const boundInputs = !binding.editable || !!binding.id && !onBindingsChange;
    const action = selected?.action === 'native_intent' ? inputs.operation : selected?.action;
    const hasAction = (name: string) => (catalog.actions ?? []).some(a => (a.action ?? a.id) === name);
    const append = (action: string, inputs: MethodValue, label?: string) => {
        const step_id = crypto.randomUUID();
        const added = { step_id, type: 'action', action, ...(label ? { label } : {}), inputs };
        onChange({ ...method, steps: insertMethodAction(nodes, added, selectedPath, insertion) });
        setToolsOpen(false);
        selectStep(step_id);
    };
    const updateInputs = (next: MethodValue) => {
        if (binding.id && onBindingsChange) onBindingsChange({ ...bindings, [binding.id]: next });
        else onChange({ ...method, steps: editCanvasNode(nodes, selectedPath, n => ({ ...n, inputs: next })) });
    };
    const adoptEndpoint = (key: 'source' | 'destination') => {
        if (!endpointReady || action !== 'transfer') return;
        const labware = plan.labware.filter(l => plateBoundEndpoint({}, l.id, plan, stageState)?.station === station!.id);
        const { target: _target, holder_row: _row, ...endpoint } = object(inputs[key]);
        updateInputs({ ...inputs, [key]: { ...endpoint, station: station!.id, location_id: station!.locationId, wells: [...selection.wells], ...(labware.length === 1 ? { labware_id: labware[0].id } : {}) } });
    };
    const endpointText = (key: string) => {
        const endpoint = object(inputs[key]);
        const labware = plan.labware.find(l => l.id === endpoint.labware_id);
        const label = labware?.name || deckStations.find(s => s.id === endpoint.station)?.label || endpoint.station;
        return label ? `${label} · ${Array.isArray(endpoint.wells) ? endpoint.wells.join(', ') : 'no wells'}` : 'Not selected';
    };
    const rawPlan = object(method.deck_plan);
    const plan = { ...rawPlan, labware: Array.isArray(rawPlan.labware) ? rawPlan.labware : [], materials: Array.isArray(rawPlan.materials) ? rawPlan.materials : [], assignments: Array.isArray(rawPlan.assignments) ? rawPlan.assignments : [] } as WorkflowDeckPlan;
    const retainThermalBinding = (original: MethodValue, next: MethodValue, id: string, previousInputs: unknown) => {
        if (!thermalMethodActions.has(String(original.action)) || !['group', 'repeat'].includes(String(next.type)) || !Array.isArray(next.steps)) return next;
        const children = next.steps as MethodValue[];
        const candidates = children.filter(child => child.action === original.action);
        const unchanged = candidates.filter(child => child.inputs === previousInputs);
        const retained = unchanged.length === 1 ? unchanged[0] : candidates.length === 1 ? candidates[0] : undefined;
        if (!retained) return next;
        if (retained.inputs !== previousInputs) onBindingsChange?.({ ...bindings, [id]: retained.inputs });
        return { ...next, steps: children.map(child => child === retained ? { ...child, inputs: original.inputs } : child) };
    };
    const thermalBindingProjection = (node: MethodValue, change: (next: MethodValue) => void) => {
        const binding = methodInputBinding(method, node, bindings);
        if (node.type !== 'action' || !binding.id || !binding.editable || !onBindingsChange) return { node, onChange: change };
        return { node: { ...node, inputs: binding.inputs }, onChange: (next: MethodValue) => {
            if (next.type !== node.type || next.action !== node.action) { change(retainThermalBinding(node, next, binding.id!, binding.inputs)); return; }
            if (next.inputs !== binding.inputs) onBindingsChange({ ...bindings, [binding.id!]: next.inputs });
            // Bindings own input edits; keep the exact original expression on the AST.
            if (Object.keys(next).some(key => key !== 'inputs' && next[key] !== node[key])) change({ ...next, inputs: node.inputs });
        } };
    };
    const properties = (node: MethodValue, change: (next: MethodValue) => void) => {
        const here = entries.find(e => e.node === node)?.path;
        const sibling = here ? here.replace(/\d+$/, n => String(Number(n) + 1)) : '';
        const parent = here?.replace(/\d+$/, '') ?? '';
        const siblings = entries.filter(e => e.path.startsWith(parent) && !e.path.slice(parent.length).includes('/'));
        const starts = siblings.filter(e => e.node.action === 'timer_start');
        const setpoints = siblings.filter(e => e.node.action === 'chiller_setpoint');
        const start = entries.find(e => e.path === sibling && e.node.action === 'timer_start') ?? (parent !== '/steps/' && starts.length === 1 && setpoints.length === 1 ? starts[0] : undefined);
        const timerBinding = start ? methodInputBinding(method, start.node, bindings) : undefined;
        const timerInputs = object(timerBinding?.inputs);
        const waits = entries.filter(e => e.node.action === 'timer_wait' && object(methodInputBinding(method, e.node, bindings).inputs).timer_id === timerInputs.timer_id);
        const timing = node.action === 'chiller_setpoint' && start ? <section aria-label="Existing chiller timing task"><h3>Elapsed conditioning timer</h3><p>Timer {String(timerInputs.timer_id ?? 'not reported')} · {waits.some(w => w.path === start.path.replace(/\d+$/, n => String(Number(n) + 1))) ? 'Wait here' : 'Continue other steps; wait later'}</p><label>Elapsed seconds<input aria-label="Existing chiller elapsed seconds" disabled={!timerBinding?.editable || !!timerBinding?.id && !onBindingsChange || !(timerInputs.seconds === undefined || typeof timerInputs.seconds === 'string' || typeof timerInputs.seconds === 'number' || isMethodNumber(timerInputs.seconds))} value={isMethodNumber(timerInputs.seconds) ? timerInputs.seconds.expr.value : typeof timerInputs.seconds === 'string' || typeof timerInputs.seconds === 'number' ? String(timerInputs.seconds) : ''} onChange={e => { const inputs = { ...timerInputs, seconds: methodNumber(e.target.value) }; if (timerBinding?.id) onBindingsChange?.({ ...bindings, [timerBinding.id]: inputs }); else onChange({ ...method, steps: editCanvasNode(nodes, start.path, n => ({ ...n, inputs })) }); }} /></label><p>Elapsed from dispatch, not target attainment. No automatic Off.</p>{waits.map(w => <button key={w.path} type="button" onClick={() => selectStep(w.path)}>Edit linked wait · {w.path}</button>)}{!waits.length && <p>No authored wait for this timer. Insert a later wait explicitly.</p>}</section> : node.action === 'chiller_setpoint' && starts.length ? <section aria-label="Retained chiller timer links"><p>No unique authored task association. These timer nodes remain separate; a new elapsed timer adds new nodes, not an inferred replacement.</p>{starts.map(entry => <button type="button" key={entry.path} onClick={() => selectStep(entry.path)}>Edit timer {String(object(methodInputBinding(method, entry.node, bindings).inputs).timer_id ?? 'not reported')} · {entry.path}</button>)}</section> : null;

        if (['group', 'repeat'].includes(String(node.type)) && isThermalProgram(node)) return <BioXpMethodThermalEditor embedded onDuplicateScope={(source, replace) => { const result = duplicateCanvasNode(method, source, bindings, !!onBindingsChange); const path = entries.find(e => e.node === node)!.path; onChange({ ...method, ...(result.changed ? { parameters: result.parameters } : {}), steps: editCanvasNode(nodes, path, () => replace(result.node)) }); if (result.changed) onBindingsChange?.(result.bindings); }} bindingProjection={thermalBindingProjection} node={node} onChange={change} catalog={catalog} compact expanded={expanded} onExpandedChange={setExpanded} />;
        if (node.type === 'repeat' && !Object.hasOwn(node, 'items')) {
            const expr = object(object(node.count).expr);
            const parameter = expr.version === 1 && expr.op === 'param' ? (Array.isArray(method.parameters) ? method.parameters as MethodValue[] : []).find(p => p.id === expr.id && p.type === 'integer') : undefined;
            const id = parameter ? String(parameter.id) : undefined;
            const value = id ? Object.hasOwn(bindings, id) ? bindings[id] : parameter?.default : node.count;
            const editable = value === undefined || typeof value === 'number' || typeof value === 'string' || isMethodNumber(value);
            return <section aria-label="Repeated sequence settings"><label>Repeat count<input aria-label="Repeat count" inputMode="numeric" type="text" disabled={!editable || !!id && !onBindingsChange || !id && !!expr.op} value={isMethodNumber(value) ? value.expr.value : editable && value !== undefined ? String(value) : ''} placeholder={editable ? 'Not set' : 'Retained expression / null'} onChange={e => { const next = isMethodNumber(value) ? methodNumber(e.target.value) : e.target.value; if (id) onBindingsChange?.({ ...bindings, [id]: next }); else change({ ...node, count: next }); }} /></label><p>{id ? 'Count edits use this experiment’s binding; the parameter expression is retained.' : 'Only this ordered sequence is repeated.'} Count is total passes; zero omits these steps.</p></section>;
        }
        const bound = methodInputBinding(method, node, bindings);
        if (!bound.editable || bound.id && !onBindingsChange) return actionProperties?.(node, change);
        const projected = { ...node, inputs: bound.inputs };
        const edit = (next: MethodValue) => {
            // Structural lowering keeps the original binding on its native-profile child.
            if (next.type !== node.type || next.action !== node.action) { change(bound.id ? retainThermalBinding(node, next, bound.id, bound.inputs) : next); return; }
            if (bound.id && onBindingsChange) { if (next.inputs !== bound.inputs) onBindingsChange({ ...bindings, [bound.id]: next.inputs }); change({ ...next, inputs: node.inputs }); }
            else change(next);
        };
        const editor = actionProperties?.(projected, edit) ?? (thermalMethodActions.has(String(node.action)) ? <BioXpMethodThermalEditor embedded onDuplicateScope={(source, replace) => { const result = duplicateCanvasNode(method, source === projected ? node : source, bindings, !!onBindingsChange); onChange({ ...method, ...(result.changed ? { parameters: result.parameters } : {}), steps: editCanvasNode(nodes, here!, () => { const next = replace(result.node); return Array.isArray(next.steps) ? { ...next, steps: next.steps.map(child => child === projected ? node : child) } : next; }) }); if (result.changed) onBindingsChange?.(result.bindings); }} existingTimer={!!start} node={projected} onChange={edit} catalog={catalog} compact expanded={expanded} onExpandedChange={setExpanded} /> : ['move', 'transfer', 'lower', 'lift', 'mix'].includes(String(node.action === 'native_intent' ? object(bound.inputs).operation : node.action)) ? <BioXpMethodPipettingEditor node={projected} onChange={edit} catalog={catalog} selection={selection} onSelect={setSelection} endpointLabels={Object.fromEntries((['source', 'destination'] as const).flatMap(key => { const name = plan.labware.find(l => l.id === object(object(bound.inputs)[key]).labware_id)?.name; return name ? [[key, name]] : []; }))} /> : custodyMethodActions.has(String(node.action)) ? <BioXpMethodCustodyEditor node={projected} onChange={edit} catalog={catalog} plan={plan} selection={selection} /> : undefined);
        const bindingSchema = bound.id ? methodBindingsSchema(method, catalog) : undefined;
        const content = editor ?? (bound.id ? <MethodFields label={bound.label || 'Step settings'} schema={bindingSchema?.properties?.[bound.id]} rootSchema={bindingSchema} value={bound.inputs} onChange={inputs => edit({ ...projected, inputs })} /> : undefined);
        return content ? <>{timing}{bound.id && <small className="bioxp-binding-note">{bound.inherited ? 'Inherited parameter default; editing creates a binding.' : 'Edits are saved in this experiment’s bindings.'}</small>}{content}{node.action === 'transfer' && <details><summary>Planned labware associations</summary><fieldset><legend>Named source & destination</legend>{['source', 'destination'].map(key => {
            const endpoint = object(object(bound.inputs)[key]), retained = Object.hasOwn(endpoint, 'labware_id') && !plan.labware.some(l => l.id === endpoint.labware_id);
            return <label key={key}>{key === 'source' ? 'Source labware' : 'Destination labware'}<select aria-label={key === 'source' ? 'Source labware' : 'Destination labware'} disabled={Object.hasOwn(object(bound.inputs), key) && (object(bound.inputs)[key] === null || typeof object(bound.inputs)[key] !== 'object' || Array.isArray(object(bound.inputs)[key]) || Object.hasOwn(endpoint, 'expr'))} value={retained ? '__retained' : String(endpoint.labware_id ?? '')} onChange={e => { if (e.target.value === '__retained') return; const next = { ...endpoint }; if (e.target.value) next.labware_id = e.target.value; else delete next.labware_id; edit({ ...projected, inputs: { ...object(bound.inputs), [key]: next } }); }}><option value="">Not associated</option>{retained && <option value="__retained">Retained identity / null / expression</option>}{plan.labware.map(l => <option key={l.id} value={l.id}>{l.name || l.id}</option>)}</select></label>;
        })}<small>Stable planned identities can follow a carried plate between stations; associations do not verify inventory or custody.</small></fieldset></details>}{node.action === 'transfer' && <details><summary>Depth & handling</summary><p>Ordinary Transfer lowers to calibrated depth. Move-position flags and post-stroke lift heights do not set aspiration depth or a lateral pellet offset; pellet avoidance is not automatic.</p></details>}</> : undefined;
    };
    const duplicate = (original: MethodValue) => {
        const duplicated = duplicateCanvasNode(method, original, bindings, !!onBindingsChange);
        const copied = duplicated.node;
        const insert = (rows: MethodValue[], path = '/steps'): MethodValue[] => rows.flatMap((node, index) => `${path}/${index}` === selectedPath ? [node, copied] : [{ ...node, ...Object.fromEntries(['steps', 'then', 'else'].filter(k => Array.isArray(node[k])).map(k => [k, insert(node[k] as MethodValue[], `${path}/${index}/${k}`)])) }]);
        onChange({ ...method, ...(duplicated.changed ? { parameters: duplicated.parameters } : {}), steps: insert(nodes) });
        if (duplicated.changed) onBindingsChange?.(duplicated.bindings);
        setSelectedId(String(copied.step_id));
    };
    const remove = (removed: MethodValue) => {
        const without = (rows: MethodValue[], path = '/steps'): MethodValue[] => rows.flatMap((node, index) => `${path}/${index}` === selectedPath ? [] : [{ ...node, ...Object.fromEntries(['steps', 'then', 'else'].filter(key => Array.isArray(node[key])).map(key => [key, without(node[key] as MethodValue[], `${path}/${index}/${key}`)])) }]);
        const next = removeMethodInputParameters({ ...method, steps: without(nodes) }, removed, bindings);
        onChange(next.method);
        if (next.changed) onBindingsChange?.(next.bindings);
        setSelectedId('');
    };
    const plannedContents: Record<string, Record<string, string>> = {};
    for (const a of plan.assignments) {
        const where = String(plateBoundEndpoint({}, a.labware_id, plan, stageState)?.station ?? '');
        const material = plan.materials.find(m => m.id === a.material_id);
        if (where) (plannedContents[where] ??= {})[a.well] = `${material?.name || 'Material'}${a.volume_ul !== null && a.volume_ul !== '' ? ` · ${a.volume_ul} µL` : ''}`;
    }
    const localPlate = plan.labware.find(l => l.id === plateId && plateBoundEndpoint({}, l.id, plan, stageState)?.station === selection.station) ?? (plan.labware.filter(l => plateBoundEndpoint({}, l.id, plan, stageState)?.station === selection.station).length === 1 ? plan.labware.find(l => plateBoundEndpoint({}, l.id, plan, stageState)?.station === selection.station) : undefined);
    const plateAddition = () => ({ ...(transferMode === 'class' ? { liquid: {}, recipe: {}, liquid_detection: {} } : {}), ...(endpointReady ? { destination: { station: station!.id, location_id: station!.locationId, wells: [...selection.wells], ...(localPlate ? { labware_id: localPlate.id } : {}) } } : localPlate ? { destination: plateBoundEndpoint({}, localPlate.id, plan, stageState) } : {}) });
    const transferInputs = () => ({ ...(endpointReady ? { source: { station: station!.id, location_id: station!.locationId, wells: [...selection.wells] } } : {}), ...(transferMode === 'class' ? { liquid: {}, recipe: {}, liquid_detection: {} } : {}) });
    const allNodes = entries.map(e => e.node);
    const nodePath = (node: MethodValue) => entries.find(e => e.node === node)?.path ?? String(node.step_id);
    const carryLinks = methodCarryLinks(method, bindings, plan, catalog).filter(l => drawnInPage(l.path));
    const timers = entries.filter(e => e.node.action === 'timer_start').map(e => ({ ...e, inputs: object(methodInputBinding(method, e.node, bindings).inputs) })).filter(e => typeof e.inputs.timer_id === 'string' && e.inputs.timer_id !== '').filter((e, index, all) => all.findIndex(other => other.inputs.timer_id === e.inputs.timer_id) === index);
    const destinations = custodyMetadata(catalog).destinations.filter(d => d.plate_destination != null);
    const carry = (id: string, target: string) => {
        const destination = destinations.find(d => d.station === target);
        if (!destination) { setCarryNotice('No published plate placement for this station. Choose a listed destination or retain a native target in the placement editor.'); return; }
        const plate = object(plan.labware.find(l => l.id === id));
        append('plate_move', { ...(id ? { labware_id: id } : {}), ...(typeof plate.native_plate_id === 'string' && plate.native_plate_id !== '' ? { plate_id: plate.native_plate_id } : {}), target_location: destination.token }, 'Move plate');
        setCarryPlate(null); setCarryNotice('');
    };
    const preparePlate = (id: string, station: string) => { setWellContents(false); setPlateId(id); setSelection({ station, wells: [] }); setSetupOpen(true); setCarryPlate(null); setCarryNotice(''); openEditor(); };
    const chooseObject = (next: BioXpDeckSelection) => {
        if (carryPlate !== null) { carry(carryPlate, next.station); return; }
        setSelection(next); setWellMenu(null);
        if (next.station !== selection.station) setPlateId('');
        if (connecting && next.wells.length) {
            if (!connectionSource) { setConnectionSource(next); return; }
            const endpoint = (s: BioXpDeckSelection) => {
                const location = deckStations.find(d => d.id === s.station);
                const labware = plan.labware.filter(l => plateBoundEndpoint({}, l.id, plan, stageState)?.station === s.station);
                return { station: s.station, location_id: location?.locationId, wells: [...s.wells], ...(labware.length === 1 ? { labware_id: labware[0].id } : {}) };
            };
            append('transfer', { ...transferInputs(), source: endpoint(connectionSource), destination: endpoint(next) }, 'Add reagent');
            setConnecting(false); setConnectionSource(null); return;
        }
        setEmptyInstrument('');
        if (isBeta && view === 'tips') {
            const clickedRack = deckStations.find(s => s.id === next.station)?.tipTray;
            if (clickedRack && clickedRack >= 1 && clickedRack <= 4) {
                setSelectedTray(clickedRack as TipTrayNumber);
                setEditorOpen(false);
                return;
            }
        }
        if (next.wells.length && view === 'steps') {
            // On the Steps tab a well offers its actions next to it instead of opening the plate sheet.
            const host = mapRef.current, target = host?.querySelector(`[data-station="${next.station}"][data-well="${next.wells[next.wells.length - 1]}"]`) ?? host?.querySelector(`[data-holder-target="${next.station}"]`);
            const box = host?.getBoundingClientRect(), at = target?.getBoundingClientRect();
            setWellMenu(box && at ? { left: 12, top: 12, at: [at.left - box.left + at.width / 2, at.top - box.top + at.height / 2] } : { left: 12, top: 12 });
            return;
        }
        if (next.wells.length) { setWellContents(true); setSetupOpen(true); openEditor(); return; }
        setWellContents(false);
        if (next.station === 'LOC_TC') {
            const programs = entries.filter(e => isThermalProgram(e.node)).filter(e => !entries.some(parent => e.path.startsWith(parent.path + '/') && isThermalProgram(parent.node)));
            const retained = programs.find(e => e.path === selectedPath || selectedPath.startsWith(e.path + '/'));
            if (programs.length) setSelectedId((retained ?? programs[0]).path);
            else setEmptyInstrument('LOC_TC');
            setSetupOpen(false); openEditor(); return;
        }
        const candidates = allNodes.filter(n => {
            const i = object(methodInputBinding(method, n, bindings).inputs);
            return next.station === 'LOC_TC' ? thermalMethodActions.has(String(n.action)) && n.action !== 'chiller_setpoint'
                : ['LOC_RC', 'LOC_OC'].includes(next.station) && !next.wells.length ? n.action === 'chiller_setpoint' && i.bank === (next.station === 'LOC_RC' ? 'rc' : 'oc')
                : n.action === 'transfer' && [i.source, i.destination].some(e => object(e).station === next.station);
        });
        if (candidates.length) { if (!candidates.some(n => nodePath(n) === selectedPath)) setSelectedId(nodePath(candidates[0])); setSetupOpen(false); }
        else if (['LOC_RC', 'LOC_OC'].includes(next.station)) { setEmptyInstrument(next.station); setSetupOpen(false); }
        else setSetupOpen(true);
        openEditor();
    };
    const additions = entries.filter(({ node }) => {
        const i = object(methodInputBinding(method, node, bindings).inputs);
        return node.action === 'transfer' && (localPlate && object(i.destination).labware_id ? object(i.destination).labware_id === localPlate.id : object(i.destination).station === selection.station);
    }).map(({ node, path }) => {
        const b = methodInputBinding(method, node, bindings), i = object(b.inputs), source = object(i.source), destination = object(i.destination);
        const sourceName = plan.labware.find(l => l.id === source.labware_id)?.name || deckStations.find(s => s.id === source.station)?.label || 'Choose source';
        const editable = b.editable && (!b.id || !!onBindingsChange);
        return { path, name: String(node.label || 'Add reagent'), source: `${sourceName}${Array.isArray(source.wells) ? ` · ${source.wells.join(', ')}` : ''}`, wells: Array.isArray(destination.wells) ? destination.wells as string[] : [], amount: i.volume_ul, settings: `${Array.isArray(i.channels) ? i.channels.join(', ') : 'Channels not set'} · ${i.liquid !== undefined ? 'Liquid class & recipe' : 'Manual speeds'}`, editable, wellsEditable: editable && (i.destination === undefined || i.destination !== null && typeof i.destination === 'object' && !Array.isArray(i.destination) && !destination.expr) };
    });
    const editAddition = (path: string, change: (inputs: MethodValue) => MethodValue) => {
        const n = entries.find(e => e.path === path)?.node;
        if (!n) return;
        const b = methodInputBinding(method, n, bindings);
        if (!b.editable || b.id && !onBindingsChange) return;
        const inputs = change(object(b.inputs));
        if (b.id) onBindingsChange?.({ ...bindings, [b.id]: inputs });
        else onChange({ ...method, steps: editCanvasNode(nodes, path, n => ({ ...n, inputs })) });
    };
    const referenceLinks = allNodes.filter(n => n.action === 'transfer' && n.enabled !== false && drawnInPage(nodePath(n))).flatMap(n => {
        const i = object(methodInputBinding(method, n, bindings).inputs);
        const point = (endpoint: unknown, pair: number) => {
            const e = object(endpoint), resource = deckResources.find(r => r.locationId != null && String(r.locationId) === String(e.location_id));
            return resource?.points.find(p => Array.isArray(e.wells) && p.well === e.wells[pair]);
        };
        const source = object(i.source), destination = object(i.destination);
        const pairs = Array.isArray(source.wells) && Array.isArray(destination.wells) ? Math.min(source.wells.length, destination.wells.length) : 0;
        return Array.from({ length: pairs }, (_, pair) => ({ node: n, pair, source: point(source, pair), destination: point(destination, pair) }));
    });
    const referenceOnly = !preview?.document || alignment == null;
    const holder = holderMarkers(holderTargets);
    // Display endpoints: plate/strip wells, holder tubes/wells from the robot catalog, the waste bin centre.
    const endpoint = (station: string, well: string) => {
        const point = deckResources.find(r => r.id === station)?.points.find(p => p.well === well);
        if (point) return point;
        const marker = holder.find(m => m.target === station);
        if (marker) { const at = marker.kind === 'micro' ? marker.channels[Number(well) - 1] : { x: marker.x, y: marker.y }; return at && { ...at, well }; }
        const region = deckRegions.find(r => r.id === station)?.bounds;
        return region ? { x: region.x + region.width / 2, y: region.y + region.height / 2, well } : undefined;
    };
    const nativeLinks = manipulations.links.filter(l => pageActionIds.has(l.actionId)).map((l, pair) => ({
        node: entries.find(e => e.path === l.path)?.node ?? { step_id: l.actionId, label: l.actionId }, path: l.path, pair, channel: l.channel,
        source: endpoint(l.source.station, l.source.well),
        destination: endpoint(l.destination.station, l.destination.well),
        sourceStation: l.source.station, destinationStation: l.destination.station,
    }));
    const links = referenceOnly ? referenceLinks.map(l => ({ ...l, path: nodePath(l.node), channel: null, sourceStation: '', destinationStation: '' })) : nativeLinks;
    // Everything below is presentation of the compiled plan; none of it is a run input or gate.
    const allActions = (Array.isArray(preview?.document?.stages) ? preview!.document!.stages as MethodValue[] : []).flatMap(s => Array.isArray(s.actions) ? s.actions as MethodValue[] : []);
    const lastIndex = Math.max(-1, ...pageActions.map(a => allActions.indexOf(a)));
    const throughActions = page.id === 'starting-deck' ? [] : allActions.slice(0, lastIndex + 1);
    const deckAfter = preview?.document ? stageDeck(plan, preview, initialState, manipulations, new Set(throughActions.map(a => String(a.action_id)))) : null;
    const startingTips = startingTipOccupancy(method, plan);
    const mergedStartingTips = startingTips || deckAfter?.tips ? { ...(deckAfter?.tips ?? {}), ...(startingTips ?? {}) } : undefined;
    const deckTipOccupancy = page.id === 'starting-deck' || view === 'deck' || view === 'tips' ? mergedStartingTips : (deckAfter?.tips ?? startingTips);
    const pageCustody = custodySteps(preview, initialState, pageActions);
    // Display-only time/temperature view of this stage's waits, holds and operator pauses.
    const timeline = preview?.document && page.id !== 'starting-deck' ? stageTimeline(page.label, pageActions, allActions.slice(0, Math.max(0, allActions.indexOf(pageActions[0]))),
        action => { const path = String(object(object(action.metadata).bms_method).path ?? '').replace(/^\/method(?=\/)/, ''); return String(entries.find(e => e.path === path)?.node.label ?? ''); },
        well => {
            const holder = plan.materials.find(m => well.station.startsWith('LOC_TROUGH_MICRO') && new RegExp(`tube ${well.well}\\b`, 'i').test(m.name ?? ''));
            return holder ? String(holder.name).replace(/\s*[—-].*$/, '').replace(/^80% ethanol$/i, 'EtOH').replace(/^AMPure XP$/i, 'AXP').replace(/^Elution Buffer$/i, 'EB') : undefined; }) : null;
    const plannedOrStage: Record<string, Record<string, string>> = deckAfter?.contents ?? plannedContents;
    const reactionCounts = Object.fromEntries(Object.entries(deckAfter?.contents ?? {}).map(([station, wells]) => [station, Object.keys(wells).length]));
    const coversAfter = Object.fromEntries(Object.entries(object(object(stageState ?? methodInitialState(preview?.simulation, initialState)).object_locations)).filter(([name, at]) => name.endsWith('_COVER') && typeof at === 'string')) as Record<string, string>;
    const hazards = [...pageEvents.reduce((all, e) => e.hazard ? all.set(e.hazard, (all.get(e.hazard) ?? 0) + 1) : all, new Map<string, number>())];
    const activity: Record<string, string[]> = {}, activityLabels: Record<string, Record<string, string>> = {};
    const activityKinds: Record<string, Record<string, 'source' | 'destination' | 'tip' | 'touch'>> = {};
    const rank = { touch: 0, tip: 1, source: 2, destination: 3 } as const;
    for (const event of pageEvents) for (const w of event.wells) {
        activity[w.station] = [...new Set([...(activity[w.station] ?? []), w.well])];
        const station = activityLabels[w.station] ??= {};
        const label = `P${w.channel + 1}: ${event.operation}`;
        station[w.well] = [...new Set([...(station[w.well]?.split('; ') ?? []), label])].join('; ');
        // A well's role is its first liquid operation on this stage: mixing back into a
        // destination, or conditioning back into a source, does not flip its direction.
        const kind = event.liquid === 'aspirate' ? 'source' : event.liquid === 'dispense' ? 'destination' : /tip/.test(event.operation) ? 'tip' : 'touch';
        const kinds = activityKinds[w.station] ??= {}, prior = kinds[w.well];
        const liquidPrior = prior === 'source' || prior === 'destination';
        if (!prior || !liquidPrior && rank[kind] > rank[prior]) kinds[w.well] = kind;
    }
    // Frame the drawn deck, widened when this stage draws time and temperature chips beside a station.
    const chipRight = (timeline?.markers ?? []).reduce((right, m) => {
        const r = deckResources.find(d => d.id === m.station);
        if (!r) return right;
        const cycler = m.station === 'LOC_TC' && m.tone === 'heat';
        const chars = Math.max(m.title.length + (cycler ? 16 : 0), m.detail?.length ?? 0);
        return Math.max(right, (cycler ? r.bounds.x - 17 : r.bounds.x + r.bounds.width + 24) + chars * 7.9 + 26);
    }, 1147);
    const deckFit = { x: 88, y: 50, width: Math.round(chipRight) - 78, height: 1036 };
    const leaves = (paths: string[]) => entries.filter(e => !Array.isArray(e.node.steps) && paths.some(root => e.path === root || e.path.startsWith(root + '/'))).length;
    const count = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;
    const adv = (node: ReactNode) => advancedHost === undefined ? node : advancedHost ? createPortal(node, advancedHost) : null;
    const insertGeneric = (node: MethodValue) => { onChange({ ...method, steps: insertMethodAction(nodes, node, selectedPath, insertion) }); setToolsOpen(false); selectStep(String(node.step_id)); };
    // An arrow starts and ends on a well; a click there belongs to the well, anywhere else to the arrow.
    const wellUnder = (x: number, y: number): BioXpDeckSelection | null => {
        const hit = (document.elementsFromPoint?.(x, y) ?? []).map(el => el.closest('[data-station][data-well]')).find(Boolean);
        return hit ? { station: hit.getAttribute('data-station')!, wells: [hit.getAttribute('data-well')!] } : null;
    };
    const startConnection = () => { setConnecting(true); setConnectionSource(selection); setEditorOpen(false); setWellMenu(null); };
    const selectionText = `${station?.label ?? 'Select a station or well'}${selection.wells.length ? ` · ${selection.wells.join(', ')}` : ''}`;
    const selectBetaTray = (tray: TipTrayNumber) => {
        setSelectedTray(tray);
        const rackStation = deckResources.find(r => r.tipTray === tray)?.id ?? `TECANRACK${tray}`;
        setSelection({ station: rackStation, wells: [] });
        setEditorOpen(false);
    };
    const visibleViews = isBeta ? BETA_VIEWS : CLASSIC_VIEWS;
    return <div ref={frameRef} className={`bioxp-method-workbench bxw is-${view}${sequenceOnly ? ' is-sequence-only' : ''}${editorOpen && expanded ? ' is-wide-editor' : ''}`} style={{ '--bxw-aspect': String(deckFit.width / deckFit.height) } as CSSProperties} onClickCapture={e => { const origin = (e.target as Element).closest<HTMLElement>('[role="button"],button'); activationOrigin.current = origin && !sheetRef.current?.contains(origin) ? origin : null; }}>
        {viewProp === undefined && <div className="bxw-views" role="group" aria-label="Workflow view">{visibleViews.map(([id, label], i) => <button key={id} type="button" aria-pressed={view === id} onClick={() => setView(id)}>{i + 1} {label}</button>)}</div>}
        <div className="bxw-grid">
        <aside className="bxw-left" aria-label="Workflow outline">
            <div className="bxw-card" hidden={view !== 'deck'}><BioXpMethodDeckChecklist plan={plan} onChange={deck_plan => onChange({ ...method, deck_plan })} generation={executionContext?.generation ?? 0} station={selection.station} onSetup={() => { setSetupOpen(true); openEditor(); }} onPlate={preparePlate} onStation={target => chooseObject({ station: target, wells: [] })} /></div>
            {isBeta && view === 'tips' && <div className="bxw-card"><BioXpBetaTipsStep method={method} plan={plan} selectedTray={selectedTray} onSelectTray={selectBetaTray} onPlanChange={deck_plan => onChange({ ...method, deck_plan })} onMethodChange={onChange} generation={executionContext?.generation ?? 0} preview={preview} rootSchema={rootSchema} /></div>}
            <div className="bxw-card bxw-stages" hidden={view !== 'steps'}>
                <header><b>Stages <small>{pages.length}</small></b><nav aria-label="Workflow stage navigation"><button type="button" aria-label="Previous stage" disabled={pageIndex === 0} onClick={() => turnPage(pageIndex - 1)}>Previous</button><button type="button" aria-label="Next stage" disabled={pageIndex === pages.length - 1} onClick={() => turnPage(pageIndex + 1)}>Next</button></nav></header>
                <BioXpChoiceList className="bxc-rows" label="Workflow stage" value={page.id} options={pages.map((p, i) => ({ value: p.id, lead: <i>{i + 1}</i>, label: p.label, detail: p.id === 'starting-deck' ? 'start' : count(leaves(p.paths), 'action') }))} onChange={id => turnPage(pages.findIndex(p => p.id === id))} />
            </div>
            <div className="bxw-card" hidden={view !== 'check'}>{checkLeft}</div>
        </aside>
        <section ref={mapRef} aria-label="Method deck" className="bioxp-method-map bxw-centre" hidden={sequenceOnly} style={{ '--bwd-stage-color': stageColor } as CSSProperties}>
            <div className={`bioxp-method-canvas${connecting ? ' is-connecting' : ''}`} onContextMenu={e => { const target = (e.target as Element).closest('[data-station]'); if (target) { e.preventDefault(); chooseObject({ station: target.getAttribute('data-station')!, wells: target.getAttribute('data-well') ? [target.getAttribute('data-well')!] : [] }); } }}>
            <BioXpWorkflowDeck compact canvas fit={deckFit} toolsHost={deckToolsHost} navigationHost={navHost} holderTargets={holderTargets} selection={selection} onChange={chooseObject} contents={deckAfter?.contents ?? plannedContents} tipOccupancy={deckTipOccupancy} activity={activity} activityLabels={activityLabels} activityKinds={activityKinds} annotations={<><defs><marker id={`${arrowId}-liquid`} markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto" markerUnits="userSpaceOnUse"><path d="M0,0 L10,5 L0,10 Z" className="bioxp-liquid-arrowhead" /></marker><marker id={`${arrowId}-origin`} markerWidth="6" markerHeight="6" refX="3" refY="3" markerUnits="userSpaceOnUse"><circle cx="3" cy="3" r="2.4" className="bioxp-liquid-origin" /></marker></defs>{timeline && <BioXpMethodStageMarkers markers={timeline.markers} reactions={reactionCounts} />}{preview?.document && <BioXpMethodStageAnnotations steps={pageCustody} door={doorAfter(throughActions)} covers={coversAfter} markerId={arrowId} />}<g aria-label="Ordered liquid connections">{links.map(({ node, path, pair, channel, sourceStation, destinationStation, source, destination }, index) => source && destination && <g key={`${path}:${pair}`} data-transfer-channel={channel ?? undefined} data-source-station={sourceStation} data-source-well={source?.well} data-destination-station={destinationStation} data-destination-well={destination?.well} role="button" tabIndex={0} aria-label={`Edit connection ${String(node.label || node.step_id)}`} className={`bioxp-method-link${selectedPath === path ? ' is-selected' : ''}${referenceOnly ? ' is-reference-only' : ''}`} onClick={e => { const under = wellUnder(e.clientX, e.clientY); if (under) chooseObject(under); else selectStep(path); }} onKeyDown={e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); selectStep(path); } }}>
                {(() => { const lx = destination.x - source.x, ly = destination.y - source.y, span = Math.hypot(lx, ly) || 1; const side = Math.abs(lx) >= Math.abs(ly) ? (lx >= 0 ? 1 : -1) : (ly >= 0 ? -1 : 1); const bow = span < 200 ? 14 + span * 0.9 : Math.max(36, span * 0.45) + index % 4 * 8; /* Bow perpendicular to the path, scaled by length, so links sharing a line (e.g. down one column) nest instead of stacking. */ const mx = (source.x + destination.x) / 2 + ly / span * bow * side, my = (source.y + destination.y) / 2 - lx / span * bow * side; const dx = destination.x - mx, dy = destination.y - my, d = Math.hypot(dx, dy) || 1; return <><path className="bioxp-method-link-hit" d={`M ${source.x} ${source.y} Q ${mx} ${my} ${destination.x} ${destination.y}`} /><path className="bioxp-method-link-line" d={`M ${source.x} ${source.y} Q ${mx} ${my} ${destination.x - dx / d * 7} ${destination.y - dy / d * 7}`} markerStart={referenceOnly ? undefined : `url(#${arrowId}-origin)`} markerEnd={referenceOnly ? undefined : `url(#${arrowId}-liquid)`} /></>; })()}
                <title>{referenceOnly ? 'Draft reference only' : `P${channel! + 1}: ${sourceStation} ${source.well} → ${destinationStation} ${destination.well}`} · {String(node.label || 'Liquid operation')} · ordered, not concurrent flow</title>
            </g>)}</g></>} overlay={<BioXpMethodPlateLayer holderLeft={holder.length ? Math.min(...holder.map(m => m.x)) - 11 : undefined} plan={plan} stations={Object.fromEntries(plan.labware.map(l => [l.id, String(plateBoundEndpoint({}, l.id, plan, stageState)?.station ?? '')]))} selectedPlate={plateId} selectedPath={selectedPath} links={carryLinks} onPrepare={preparePlate} onCarry={carry} onSelect={selectStep} />} />
            </div>
            <div ref={popRef} role="dialog" aria-label="Selected well" className="bxw-pop" hidden={!wellMenu || view !== 'steps'} style={wellMenu ? { left: wellMenu.left, top: wellMenu.top, bottom: wellMenu.bottom } : undefined}>
                <button type="button" className="bxw-x" aria-label="Close well menu" onClick={() => setWellMenu(null)}>×</button>
                <b>{selectionText}</b>
                {selection.wells.length === 1 && plannedOrStage[selection.station]?.[selection.wells[0]] && <small>{plannedOrStage[selection.station][selection.wells[0]]}</small>}
                <div className="bxw-acts"><button type="button" disabled={!endpointReady || !hasAction('transfer')} title="Starts a transfer from here; click the destination wells next." onClick={startConnection}>Aspirate from</button><button type="button" disabled={!endpointReady || !hasAction('transfer')} title="Adds a transfer into these wells; choose its source in the step settings." onClick={() => append('transfer', plateAddition(), 'Add reagent')}>Dispense to</button>
                    <button type="button" disabled={!moveReady || !hasAction('move')} onClick={() => append('move', { location_id: station!.locationId, well: selection.wells[0] })}>Add move here</button><button type="button" onClick={() => { setWellContents(true); setSetupOpen(true); openEditor(); }}>Set contents</button></div>
                <div className="bxw-acts bxw-adopt" aria-label="Use deck selection">
                {boundInputs && <small>Retained expression or non-object input: edit Advanced action fields or Bindings. The original value is unchanged.</small>}
                {['plate_move', 'move_cover'].includes(String(action)) && !boundInputs && <button type="button" disabled={!custodyMetadata(catalog).destinations.some(d => d.station === selection.station && d[action === 'move_cover' ? 'cover_destination' : 'plate_destination'] != null)} onClick={() => updateInputs({ ...inputs, target_location: custodyMetadata(catalog).destinations.find(d => d.station === selection.station && d[action === 'move_cover' ? 'cover_destination' : 'plate_destination'] != null)!.token })}>Use as plate / cover destination</button>}
                {action === 'move' && !boundInputs && <button type="button" disabled={!moveReady} onClick={() => updateInputs({ ...inputs, location_id: station!.locationId, well: selection.wells[0] })}>Use as Move target</button>}
                {action === 'transfer' && !boundInputs && <><button type="button" disabled={!endpointReady} onClick={() => adoptEndpoint('source')}>Use as source</button><button type="button" disabled={!endpointReady} onClick={() => adoptEndpoint('destination')}>Use as destination</button><small>Source: {endpointText('source')} · Destination: {endpointText('destination')}</small></>}
                </div>
            </div>
            {carryNotice && <p role="status">{carryNotice}</p>}
        </section>
        <aside aria-label="Method sequence and Properties" className="bioxp-method-inspector bxw-right">
            <section ref={sheetRef} className={`bioxp-method-local-editor${expanded ? ' is-expanded' : ''}${setupOpen ? ' is-setup' : ''}${action === 'transfer' ? ' is-transfer' : ''}`} aria-label="On-deck editor" hidden={!editorOpen} onKeyDown={e => { if (e.key === 'Escape') { e.stopPropagation(); closeEditor(); } }}>
                <header><div className="bioxp-editor-heading"><h2>{!setupOpen && (emptyInstrument === 'LOC_TC' || !emptyInstrument && selected && isThermalProgram(selected)) ? 'Thermal cycler' : setupOpen ? station?.label || 'Labware & reagents' : String(selected?.label || selected?.action || 'Selected step').replaceAll('_', ' ')}</h2><p>{setupOpen ? 'Choose a plate, its contents and next action' : thermalEditing ? `${localPlate?.name || 'Method draft'} · temperature program` : action === 'plate_move' ? 'Same plate · next location' : action === 'transfer' ? 'Source → destination · exact amounts' : 'Edit this step in your method'}</p></div>{(thermalEditing || !setupOpen) && <button type="button" onClick={() => setSetupOpen(true)}>Plate, tips & contents</button>}<button type="button" aria-pressed={expanded} onClick={() => setExpanded(!expanded)}>{expanded ? 'Compact editor' : 'Expand editor'}</button><button className="bioxp-editor-close" type="button" aria-label="Close editor" onClick={closeEditor}>×</button></header><div className="bioxp-editor-body">
                {setupOpen && paintable && <BioXpPlateSheet plan={plan} station={selection.station} labwareId={plateId || undefined} selectedWells={selection.wells}
                    stationOf={id => String(plateBoundEndpoint({}, id, plan, stageState)?.station ?? '')} onChange={deck_plan => onChange({ ...method, deck_plan })} />}
                {setupOpen && !wellContents && localPlate && <BioXpMethodPreparation name={localPlate.name} station={selection.station} additions={additions} selected={selectedPath} onSelect={setSelectedId} onEdit={selectStep} onAdd={() => append('transfer', plateAddition(), 'Add reagent')} onMove={() => { setCarryPlate(localPlate.id); setCarryNotice(''); }} onAmount={(path, raw) => editAddition(path, i => ({ ...i, volume_ul: isMethodNumber(i.volume_ul) ? methodNumber(raw) : raw }))} onWells={(path, wells) => { setSelectedId(path); setSelection({ station: selection.station, wells }); editAddition(path, i => ({ ...i, destination: { ...object(i.destination), wells } })); }} />}
                {(setupOpen || ['LOC_RC', 'LOC_OC', 'LOC_TC'].includes(selection.station) && !selection.wells.length) && isStartingDeckStation(selection.station) && <BioXpMethodStartingDeck plan={plan} station={selection.station} wells={selection.wells} onChange={deck_plan => onChange({ ...method, deck_plan })} generation={executionContext?.generation ?? 0} />}
                <div hidden={!setupOpen || !!station?.tipTray || ['LOC_OC_COVER_STORAGE', 'LOC_RC_COVER_STORAGE'].includes(selection.station)}><details className="bioxp-plate-setup-details" open={!paintable && (!localPlate || selection.wells.length > 0)}><summary>{paintable ? 'Plate name, profile and the full well list' : 'Plate, profile & starting contents'}</summary><BioXpWorkflowMaterials displayStations={Object.fromEntries(plan.labware.map(l => [l.id, String(plateBoundEndpoint({}, l.id, plan, stageState)?.station ?? '')]))} selectedLabwareId={plateId} contextual methodAuthoring showImport={!paintable} plan={plan} selection={selection} profiles={Array.isArray(dependencies.labware_profiles) ? dependencies.labware_profiles as MethodValue[] : []} onChange={deck_plan => onChange({ ...method, deck_plan })} /></details></div>
                {setupOpen && selection.wells.length > 0 && <section aria-label="Actions touching selected well">{entries.filter(e => { const i = object(methodInputBinding(method, e.node, bindings).inputs); return e.node.action === 'transfer' && [i.source, i.destination].some(value => { const endpoint = object(value); return endpoint.station === selection.station && (!plateId || !endpoint.labware_id || endpoint.labware_id === plateId) && Array.isArray(endpoint.wells) && endpoint.wells.some(w => selection.wells.includes(String(w))); }); }).map(e => <button key={e.path} type="button" onClick={() => selectStep(e.path)}>Edit {String(e.node.label || e.node.step_id)} · {e.path}</button>)}</section>}
                {!setupOpen && emptyInstrument && <BioXpMethodThermalEditor embedded node={{ type: 'action', step_id: 'uncommitted-instrument', action: emptyInstrument === 'LOC_TC' ? 'thermal_profile' : 'chiller_setpoint', inputs: emptyInstrument === 'LOC_TC' ? { segments: [] } : { bank: emptyInstrument === 'LOC_RC' ? 'rc' : 'oc' } }} catalog={catalog} compact expanded={expanded} onExpandedChange={setExpanded} onChange={next => { const step_id = crypto.randomUUID(); onChange({ ...method, steps: [...nodes, { ...next, step_id }] }); setEmptyInstrument(''); setSelectedId(`/steps/${nodes.length}`); }} />}
                {thermalEditing && !emptyInstrument && selected && <div className="bioxp-thermal-program-identity">{expanded && onShowExamples && <button type="button" title="Browse published method examples; choosing one replaces the draft" onClick={() => { closeEditor(); onShowExamples(); }}>Examples</button>}<input aria-label="Temperature program name" value={String(selected.label ?? '')} placeholder={programTitle} onChange={e => onChange({ ...method, steps: editCanvasNode(nodes, selectedPath, n => ({ ...n, label: e.target.value })) })} />{thermalPrograms.length > 1 && <label>Temperature program<select aria-label="Temperature program" value={selectedPath} onChange={e => { selectStep(e.target.value); onChange({ ...method, editor_state: { ...object(method.editor_state), instrument_path: e.target.value } }); }}>{thermalPrograms.map((e, index) => <option key={e.path} value={e.path}>{String(e.node.label || `Temperature program ${index + 1}`)}</option>)}</select></label>}</div>}
                {!setupOpen && ['LOC_RC', 'LOC_OC'].includes(selection.station) && <label>Chiller task<select aria-label="Chiller task" value={selectedPath} onChange={e => selectStep(e.target.value)}>{entries.filter(e => e.node.action === 'chiller_setpoint' && object(methodInputBinding(method, e.node, bindings).inputs).bank === (selection.station === 'LOC_RC' ? 'rc' : 'oc')).map(e => <option key={e.path} value={e.path}>{String(e.node.label || e.node.step_id)} · {e.path}</option>)}</select></label>}
                <div ref={setEditorHost} hidden={setupOpen || !!emptyInstrument} />
                {!setupOpen && !emptyInstrument && selected && isThermalProgram(selected) && <details><summary>Program name, order & behavior</summary><button type="button" onClick={() => duplicate(selected)}>Duplicate program</button><button type="button" onClick={() => remove(selected)}>Remove program</button><small>Reorder the sequence with drag or Alt+Arrow keys. Full retained behavior is available in Advanced.</small></details>}
                {setupOpen && <div className="bioxp-method-object-actions"><button type="button" onClick={() => append('transfer', plateAddition(), 'Add reagent')}>Add reagent</button>{station?.id === 'LOC_TC' && <button type="button" onClick={() => append('thermal_profile', { segments: [] }, 'Temperature program')}>Temperature program</button>}{['LOC_RC', 'LOC_OC'].includes(station?.id ?? '') && <button type="button" onClick={() => append('chiller_setpoint', { bank: station?.id === 'LOC_RC' ? 'rc' : 'oc' })}>Temperature & timing</button>}<button type="button" aria-expanded={carryPlate !== null} onClick={() => { setCarryPlate(localPlate?.id ?? ''); setCarryNotice(''); }}>Move plate</button></div>}
                {(setupOpen || action === 'transfer' || action === 'plate_move') && <section aria-label="Planned plate endpoint"><label>Endpoint placement context<select aria-label="Endpoint placement context" value={occurrence} onChange={e => setOccurrence(e.target.value)}><option value="">After current stage (planned)</option>{(preview?.provenance ?? []).map(p => <option key={String(p.occurrence_id)} value={String(p.occurrence_id)}>After {String(p.step_id)} · {String(p.occurrence_id)}</option>)}</select></label>
                <small>{occurrence ? 'Planned after the selected compiled occurrence, not observed custody.' : 'Planned placement after this stage, or starting placement while compilation is unavailable.'} Retained targets change only when explicitly updated.</small>
                {action === 'transfer' && !boundInputs && ['source', 'destination'].map(key => {
                    const endpoint = object(inputs[key]), next = plateBoundEndpoint(inputs[key], String(endpoint.labware_id ?? ''), plan, stageState);
                    return next && (next.location_id !== endpoint.location_id || next.station !== endpoint.station) ? <button type="button" key={key} onClick={() => updateInputs({ ...inputs, [key]: next })}>Update {key} to planned plate location</button> : null;
                })}
                </section>}
                {carryPlate !== null && <section aria-label="Choose plate destination"><h4>Move {plan.labware.find(l => l.id === carryPlate)?.name || 'plate'} to…</h4>{destinations.map(d => <button key={String(d.token)} type="button" onClick={() => carry(carryPlate, String(d.station))}>Move to {String(d.label)}</button>)}<button type="button" onClick={() => { setCarryPlate(null); setCarryNotice(''); }}>Cancel plate move</button><p>Or select a destination on the deck. Adds one ordered custody step only; choose native object and handling details in its editor.</p></section>}
            </div><footer className="bioxp-editor-footer">{thermalEditing ? <nav className="bioxp-thermal-method-context" aria-label="Thermal program method context"><span>{selectedRootIndex > 0 ? contextName(nodes[selectedRootIndex - 1]) : 'Start of method'}</span><span aria-hidden="true">→</span><strong>{programTitle}</strong><span aria-hidden="true">→</span><span>{selectedRootIndex + 1 < nodes.length ? contextName(nodes[selectedRootIndex + 1]) : 'End of method'}</span></nav> : <span>{localPlate?.name || String(method.name || 'Method draft')}</span>}<button type="button" className="primary" onClick={closeEditor}>Done</button></footer></section>
            <div className="bxw-card bxw-hint" hidden={sequenceOnly || editorOpen || view !== 'deck'}><header><b>Set up the deck</b></header><p>Click a plate, strip or tip rack on the deck to set it up here. Drag a plate label to carry it to another station.</p><p>Nothing on this tab moves the robot.</p></div>
            {isBeta && view === 'tips' && !sequenceOnly && !editorOpen && <div className="bxw-card"><BioXpBetaTipRackPanel plan={plan} tray={selectedTray} onPlanChange={deck_plan => onChange({ ...method, deck_plan })} generation={executionContext?.generation ?? 0} /></div>}
            <div className="bxw-card bxw-steps" hidden={!sequenceOnly && (editorOpen || view !== 'steps')}>
                <header><b>{page.id === 'starting-deck' ? 'All steps' : `Stage ${pageIndex + 1} · ${page.label}`} <small>{count(page.id === 'starting-deck' ? entries.filter(e => !Array.isArray(e.node.steps)).length : leaves(page.paths), 'authored action')}{preview && page.id !== 'starting-deck' ? ` · ${count(pageActions.length, 'robot action')}` : ''}</small></b><button type="button" aria-expanded={toolsOpen} onClick={() => setToolsOpen(!toolsOpen)}>＋ Add step</button></header>
                <BioXpMethodPageSummary list={false} page={page} method={method} bindings={bindings} actions={pageActions} preview={preview} catalog={catalog} onSelect={selectStep} custody={pageCustody} hazards={hazards} />
                {timeline && <BioXpMethodStageTimeline timeline={timeline} />}
                <MethodOutline addHost={sequenceOnly ? undefined : addHost} insert={sequenceOnly ? undefined : insertGeneric} onOpenSettings={sequenceOnly ? undefined : selectStep} visible={sequenceOnly || page.id === 'starting-deck' ? undefined : inPage} editorHost={sequenceOnly ? undefined : editorHost} onDuplicate={duplicate} onRemove={remove} actionProperties={properties} nodes={nodes} onChange={steps => { const moved = methodCanvasEntries(steps).find(e => e.node === selected)?.path; onChange({ ...method, steps, ...(object(method.editor_state).instrument_path === selectedPath && moved && moved !== selectedPath ? { editor_state: { ...object(method.editor_state), instrument_path: moved } } : {}) }); }} catalog={catalog} rootSchema={rootSchema} nodeSchema={rootSchema.properties?.steps?.items} procedures={Array.isArray(method.procedures) ? method.procedures as MethodValue[] : []} findings={findings} flat={flat} selection={{ id: selectedPath, onSelect: pickStep }} />
            </div>
            <div className="bxw-card" hidden={sequenceOnly || editorOpen || view !== 'check'}>{checkRight}</div>
        </aside>
            <section className="bioxp-tools-popover" aria-label="Add step" hidden={!toolsOpen}>
                <header><h4>Add step</h4><button type="button" className="bxw-x" aria-label="Close add step" onClick={() => setToolsOpen(false)}>×</button></header>
                <div className="bioxp-add-row"><span>Where</span><BioXpChoiceList className="bxc-seg" label="Insert step" value={insertion} options={[{ value: 'before', label: 'Before selected step' }, { value: 'after', label: 'After selected step' }, { value: 'end', label: 'At end' }]} onChange={setInsertion} /><small>Deck selection: {selectionText}</small></div>
            <section aria-label="Reagent additions" className="bioxp-tools-group"><h5>Reagent / aliquot</h5><label>Addition name<input aria-label="Addition name" value={additionName} onChange={e => setAdditionName(e.target.value)} placeholder="e.g. Primer mix" /></label><button type="button" disabled={!hasAction('transfer')} onClick={() => { append('transfer', transferInputs(), additionName || 'Reagent addition'); setAdditionName(''); }}>Add reagent / aliquot</button><small>Choose source, reaction wells and volume in Properties. Each addition has its own settings.</small></section>
            <section aria-label="Cycling setup" className="bioxp-tools-group"><h5>Temperature program or hold</h5><button type="button" disabled={!hasAction('thermal_profile')} onClick={() => append('thermal_profile', { segments: [] }, 'Temperature program')}>Add repeated cycles</button><button type="button" disabled={!hasAction('thermal_hold')} onClick={() => append('thermal_hold', {}, 'Initial / final hold')}>Insert initial / final hold</button><small>Initial and final holds are separate steps, not repeated stages. Use Where, above, to place them.</small></section>
                <section className="bioxp-tools-group" aria-label="Deck actions"><h5>Deck action</h5><button type="button" disabled={!moveReady || !hasAction('move')} title={moveReady ? undefined : 'Select one well on the deck first.'} onClick={() => append('move', { location_id: station!.locationId, well: selection.wells[0] })}>Add Move</button>
                <span>Transfer settings</span><BioXpChoiceList className="bxc-seg" label="New Transfer settings" value={transferMode} options={[{ value: 'class', label: 'Liquid class & recipe' }, { value: 'manual', label: 'Manual speeds' }]} onChange={setTransferMode} />
                <button type="button" disabled={!hasAction('transfer')} onClick={() => append('transfer', transferInputs())}>Add Transfer</button>
                {(station?.id === 'LOC_RC' || station?.id === 'LOC_OC') && <button type="button" disabled={!hasAction('chiller_setpoint')} onClick={() => append('chiller_setpoint', { bank: station.id === 'LOC_RC' ? 'rc' : 'oc' })}>Add temperature step</button>}
                {station?.id === 'LOC_TC' && <><button type="button" disabled={!hasAction('thermal_setpoint')} onClick={() => append('thermal_setpoint', {})}>Add temperature step</button><button type="button" disabled={!hasAction('thermal_hold')} onClick={() => append('thermal_hold', {})}>Add hold</button><button type="button" disabled={!hasAction('thermal_profile')} onClick={() => append('thermal_profile', { segments: [] })}>Add temperature program</button><button type="button" disabled={!hasAction('thermal_door')} onClick={() => append('thermal_door', { door_command: 'DO' })}>Add door Open</button><button type="button" disabled={!hasAction('thermal_door')} onClick={() => append('thermal_door', { door_command: 'DC' })}>Add door Close</button><small>Door Open also initializes pipettes when run.</small></>}
                </section>
                <section className="bioxp-tools-group" aria-label="Move plate or cover"><h5>Move plate / cover</h5>{[['plate_move', 'Move plate', 'Move plate'], ['move_cover', 'Move cover', 'Move cover'], ['inspect', 'Inspect covers', 'Inspect covers']].map(([action, label, step]) => <button type="button" key={action} disabled={!hasAction(action)} onClick={() => append(action, {}, step)}>{label}</button>)}<small>Carries physical labware. Inspect covers checks both covers and returns them to storage, as the OEM run start does.</small></section>
                <section className="bioxp-tools-group" aria-label="Placement and operator stages"><h5>Plate handling or operator stage</h5>{[['plate_prepare', 'Add plate preparation'], ['plate_catch', 'Add plate pickup'], ['plate_release', 'Add plate release'], ['plate_press', 'Add plate press'], ['wait', 'Add timed wait'], ['checkpoint', 'Add operator checkpoint'], ['note', 'Add note']].map(([action, label]) => <button type="button" key={action} disabled={!hasAction(action)} onClick={() => append(action, {}, label.replace('Add ', ''))}>{label}</button>)}<small>External work remains an explicit checkpoint.</small></section>
                {timers.length > 0 && <fieldset className="bioxp-method-later-wait"><legend>Wait for an earlier timer</legend><label>Elapsed timer<select aria-label="Elapsed timer to wait for" value={waitTimer} onChange={e => setWaitTimer(e.target.value)}><option value="">Choose timer…</option>{timers.map(t => <option key={String(t.inputs.timer_id)} value={String(t.inputs.timer_id)}>{String(t.inputs.timer_id)} · {String(t.node.label || 'Elapsed conditioning')}</option>)}</select></label><button type="button" disabled={!timers.some(t => t.inputs.timer_id === waitTimer)} onClick={() => { const timer = timers.find(t => t.inputs.timer_id === waitTimer)!; const added = thermalTimerWait(String(timer.inputs.timer_id)); onChange({ ...method, steps: insertMethodAction(nodes, added, selectedPath, insertion) }); selectStep(String(added.step_id)); }}>Insert timer wait</button><small>Uses the selected insertion position and waits only for this timer’s remaining time. No automatic target reset.</small></fieldset>}
                <div className="bioxp-tools-generic" ref={setAddHost} />
            </section>
        </div>
        <footer className="bxw-foot">
            <button type="button" aria-pressed={connecting} onClick={() => { setConnecting(!connecting); setConnectionSource(null); setEditorOpen(false); setWellMenu(null); }}>{connecting ? 'Cancel connection' : 'Connect wells'}</button>
            {connecting && <p role="status">{connectionSource ? 'Choose destination wells. The new connection is inserted at the selected position.' : 'Choose source wells, then destination wells. No action is run.'}</p>}
            <ul className="bioxp-method-legend" aria-label="Map key">
                {referenceOnly ? <li><i className="is-reference" />Draft link (not compiled yet)</li> : <li><i className="is-liquid" />Liquid: source → destination, one arrow per channel</li>}
                <li><i className="is-source" />Aspirated from</li><li><i className="is-destination" />Dispensed into</li><li><i className="is-tip" />Tip picked up / returned</li>
                <li><i className="is-filled" />Contains liquid (after this stage)</li><li><i className="is-tip-present" />Tip present</li>
                <li><i className="is-plate" />Plate move</li><li><i className="is-cover" />Cover move · numbered in order</li>
            </ul>
            <div className="bxw-nav" ref={setNavHost} />
        </footer>
        {adv(<div className="bxw-advanced-items">
            <div className="bioxp-method-view" role="group" aria-label="Authoring view"><button type="button" aria-pressed={!sequenceOnly} onClick={() => setSequenceOnly(false)}>Deck & sequence</button><button type="button" aria-pressed={sequenceOnly} onClick={() => setSequenceOnly(true)}>Sequence only</button></div>
            <div className="bioxp-preview-reference"><label title="Fixes where the four tips land for preview drawings only. It is the robot's alignment reference, not the number of tips in use; each step still uses its own channels.">Preview head alignment<select aria-label="Preview head reference" value={previewReference} onChange={e => setPreviewReference(e.target.value)}><option value="recorded">{recordedAlignment == null ? 'Robot reading unavailable · showing P1 on the named well' : recordedAlignment === -1 ? 'From robot: P1 lines up with the named well' : `From robot: P${recordedAlignment + 1} lines up with the named well`}</option><option value="-1">P1 lines up with the named well (no tip offset)</option>{[1, 2, 3].map(c => <option key={c} value={String(c)}>P{c + 1} lines up with the named well</option>)}</select></label>{onRefreshAlignment && <button type="button" onClick={onRefreshAlignment}>Refresh recorded reference</button>}</div>
            <BioXpMethodExecutionText input={executionInput ?? { method, bindings, dependencies, initial_state: initialState }} result={preview} actions={pageActions} pageLabel={page.label} pageActivity={pageActivity} workflowActivity={workflowActivity} {...executionContext} />
            {allNodes.some(n => n.type === 'group' || n.type === 'repeat') && <details className="bioxp-method-process-stages"><summary>Process stages & generated children</summary><ol>{allNodes.map((n, index) => <li key={`${index}:${String(n.step_id)}`}><button type="button" onClick={() => selectStep(nodePath(n))}>{String(n.label || n.action || n.type)}{n.type === 'repeat' ? ' · repeated group' : ''}{n.enabled === false ? ' · disabled' : ''}</button></li>)}</ol><small>Source-owned ordered stages. Repeats enclose their authored children; external work remains an operator checkpoint.</small></details>}
            {projectionNotes.length > 0 && <details className="bioxp-projection-notes"><summary>Well projection notes ({projectionNotes.length})</summary>{projectionNotes.map(note => <p key={note}>{note}</p>)}</details>}
            {carryLinks.some(l => !l.source || !l.destination) && <details><summary>Carry steps with unresolved endpoints</summary>{carryLinks.filter(l => !l.source || !l.destination).map(l => <p key={l.path}><button type="button" onClick={() => selectStep(l.path)}>{String(l.node.label || l.node.step_id)}</button> {l.source || 'Unknown source'} → {l.destination || 'Unknown destination'}. Use compiled occurrence preview for conditional or repeated placement.</p>)}</details>}
            <div className="bxw-deck-tools" ref={setDeckToolsHost} />
        </div>)}
    </div>;
}
