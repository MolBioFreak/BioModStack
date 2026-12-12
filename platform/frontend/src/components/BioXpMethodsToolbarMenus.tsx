import type { ReactNode, RefObject } from 'react';
import type { BioXpOperatorJsonSchema as Schema } from '../lib/bioxpClient';
import { methodParameterSchema, methodTipPolicySchema } from '../lib/bioxpMethodEditorSchema';
import { methodsGet, methodsPost, methodsSave, methodRows, newMethod, type MethodCatalog, type MethodCollection, type MethodCompile, type MethodRecord, type MethodValue } from '../lib/bioxpMethods';
import { clone, download, enc } from '../lib/bioxpMethodWorkspaceHelpers';
import { workspaceHydrate, workspaceSnapshot } from '../lib/repairWorkspaceSnapshot';
import { BioXpChoiceList } from './BioXpChoiceList';
import { MethodFields, duplicateNode, methodBindingsSchema, object } from './BioXpMethodFields';
import { BioXpMethodProcedures } from './BioXpMethodProcedures';
import type { BioXpMethodView } from './BioXpMethodDeckWorkbench';

export interface BioXpMethodsToolbarMenusProps {
    menu: '' | 'open' | 'new' | 'settings' | 'advanced';
    setMenu: (next: '' | 'open' | 'new' | 'settings' | 'advanced') => void;
    isBeta: boolean;
    isLiquidTab: boolean;
    collection: MethodCollection;
    clearSaveTarget: () => void;
    getEditVersion: () => number;
    clearResetAck: () => void;
    examplesRef: RefObject<HTMLDetailsElement | null>;
    storageBusy: boolean;
    storage: (action: () => Promise<void>) => Promise<void>;
    activeDraft: MethodValue;
    draft: MethodValue;
    setActive: (v: MethodValue) => void;
    setValues: (v: { bindings: MethodValue; dependencies: MethodValue; initialState: unknown }) => void;
    bindings: MethodValue;
    dependencies: MethodValue;
    initialState: unknown;
    setBindings: (v: MethodValue) => void;
    setDependencies: (v: MethodValue) => void;
    setInitialState: (v: unknown) => void;
    setSavedMethod: (v: MethodRecord | null) => void;
    setSavedLiquid: (v: MethodRecord | null) => void;
    setAck: (v: boolean) => void;
    setNotice: (text: string, owner?: string) => void;
    setView: (v: BioXpMethodView) => void;
    libraryRows: MethodRecord[];
    libraryOffset: number;
    setLibraryOffset: (v: number) => void;
    librarySearch: string;
    setLibrarySearch: (v: string) => void;
    selected: string;
    setSelected: (v: string) => void;
    revision: string;
    setRevision: (v: string) => void;
    fromRevision: string;
    setFromRevision: (v: string) => void;
    revisionsData: unknown;
    diff: unknown;
    setDiff: (v: unknown) => void;
    open: (id?: string, exactRevision?: string) => Promise<void>;
    ex: MethodValue[];
    starter: MethodValue | undefined;
    variants: MethodValue[];
    workflowKind: string;
    setWorkflowKind: (v: string) => void;
    separation: string;
    setSeparation: (v: string) => void;
    createExperiment: (sample: MethodValue) => void;
    methodErrorPolicyControl: ReactNode;
    pressureTraceControl: ReactNode;
    previewOpen: boolean;
    setPreviewOpen: (v: boolean) => void;
    freshCheck: { result: MethodCompile; input: MethodValue } | null;
    currentInput: MethodValue;
    setAdvancedHost: (el: HTMLDivElement | null) => void;
    properties: Record<string, Schema>;
    rootSchema: Schema;
    catalogData: MethodCatalog | undefined;
    presetsData: unknown;
    refetchPresets: () => Promise<unknown>;
    advancedMethodVisited: boolean;
    setAdvancedMethodVisited: (v: boolean) => void;
}

export function BioXpMethodsToolbarMenus(p: BioXpMethodsToolbarMenusProps) {
    const {
        menu, setMenu, isBeta, isLiquidTab, collection, clearSaveTarget, getEditVersion, clearResetAck,
        examplesRef, storageBusy, storage, activeDraft, draft, setActive, setValues, bindings, dependencies,
        initialState, setBindings, setDependencies, setInitialState, setSavedMethod, setSavedLiquid, setAck,
        setNotice, setView, libraryRows, libraryOffset, setLibraryOffset, librarySearch, setLibrarySearch,
        selected, setSelected, revision, setRevision, fromRevision, setFromRevision, revisionsData, diff, setDiff,
        open, ex, starter, variants, workflowKind, setWorkflowKind, separation, setSeparation, createExperiment,
        methodErrorPolicyControl, pressureTraceControl, previewOpen, setPreviewOpen, freshCheck, currentInput,
        setAdvancedHost, properties, rootSchema, catalogData, presetsData, refetchPresets,
        advancedMethodVisited, setAdvancedMethodVisited,
    } = p;
    return <>
        <section className="bxw-menu bxw-menu-open" data-menu="open" aria-label={isLiquidTab ? 'Open a saved liquid class' : 'Open a saved method'} hidden={menu !== 'open'}>
            <header><b>Saved {isLiquidTab ? 'liquid classes' : 'methods'} <small>{libraryRows.length} on this page</small></b>
                <span><button type="button" disabled={libraryOffset === 0} onClick={() => setLibraryOffset(Math.max(0, libraryOffset - 25))}>Previous library page</button><button type="button" disabled={libraryRows.length < 25} onClick={() => setLibraryOffset(libraryOffset + 25)}>Next library page</button>
                    <input aria-label="Library search" placeholder={isLiquidTab ? 'Search saved liquid classes' : 'Search saved methods'} value={librarySearch} onChange={e => { setLibrarySearch(e.target.value); setLibraryOffset(0); }} /><button type="button" className="bxw-x" aria-label="Close menu" onClick={() => setMenu('')}>×</button></span></header>
            <div className="bxw-menu-cols">
                <div><h5>{isLiquidTab ? 'Liquid class' : 'Method'}</h5><BioXpChoiceList className="bxc-rows" label="Library entry" value={selected} options={libraryRows.map(row => ({ value: row.id, label: row.name, detail: `r${row.revision}` }))} onChange={id => { setSelected(id); setRevision(''); }} onCommit={id => { setSelected(id); setRevision(''); void open(id, ''); }} />{libraryRows.length === 0 && <small>Nothing saved yet.</small>}</div>
                <div><h5>{isLiquidTab ? 'Revisions of the selected liquid class' : 'Revisions of the selected method'}</h5>{selected ? <BioXpChoiceList className="bxc-pills" label="Revision" value={revision} options={[{ value: '', label: 'Latest exact read' }, ...methodRows<MethodRecord>(revisionsData).map(row => ({ value: String(row.revision), label: String(row.revision) }))]} onChange={setRevision} /> : <small>Pick a {isLiquidTab ? 'liquid class' : 'method'} to list its revisions.</small>}</div>
            </div>
            <footer><button type="button" className="primary" disabled={!selected || storageBusy} onClick={() => void open()}>Open</button>
                <button type="button" disabled={storageBusy} onClick={() => { clearSaveTarget(); setActive({ ...clone(activeDraft), ...(Array.isArray(activeDraft.steps) ? { steps: (activeDraft.steps as MethodValue[]).map(duplicateNode), ...(Array.isArray(activeDraft.procedures) ? { procedures: (activeDraft.procedures as MethodValue[]).map(pr => ({ ...pr, ...(Array.isArray(pr.steps) ? { steps: (pr.steps as MethodValue[]).map(duplicateNode) } : {}) })) } : {}) } : {}) }); if (isLiquidTab) setSavedLiquid(null); else { setSavedMethod(null); setAck(false); clearResetAck(); } setNotice('Duplicated as an unsaved draft with new step identities.'); setMenu(''); }}>Duplicate</button>
                <button type="button" onClick={() => download(collection === 'library' ? workspaceSnapshot(activeDraft, { bindings, dependencies, initialState }) : activeDraft, `${String(activeDraft.name || 'method')}.json`)}>Export draft JSON</button>
                <button type="button" disabled={!selected || storageBusy} onClick={() => void storage(async () => download(await methodsGet(`${collection}/${enc(selected)}/export`, revision ? { revision } : undefined), 'method-export.json'))}>Export saved revision</button>
                <label className="bxw-file">Import JSON<input aria-label="Import JSON" disabled={storageBusy} type="file" accept="application/json,.json" onChange={e => { const file = e.target.files?.[0], version = getEditVersion(); try { e.target.value = ''; } catch { /* ignore */ } if (file) void storage(async () => { const value = JSON.parse(await file.text()); if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Import must contain an object.'); if (version !== getEditVersion()) { setNotice('Import completed after an edit or tab change; editable draft retained. Import again explicitly.'); return; } const hydrated = workspaceHydrate(value); clearSaveTarget(); setActive(hydrated.method); if (collection === 'library') { setValues(hydrated.inputs); setAck(false); clearResetAck(); } if (collection === 'liquid-classes') setSavedLiquid(null); else setSavedMethod(null); setNotice('Imported into a new unsaved draft; existing identities were not overwritten.'); setMenu(''); }); }} /></label>
                <span className="bxw-end"><label>Compare from revision<input aria-label="Compare from revision" placeholder="number" value={fromRevision} onChange={e => setFromRevision(e.target.value)} /></label><button type="button" disabled={!selected || !revision || !fromRevision || storageBusy} onClick={() => void storage(async () => setDiff(await methodsGet(`${collection}/${enc(selected)}/diff`, { from_revision: fromRevision, to_revision: revision })))}>Revision diff</button></span>
            </footer>
            {diff !== undefined && <section aria-label="Revision changes"><h4>Changes</h4><ul>{methodRows<MethodValue>(object(diff).changes).map((c, i) => <li key={i}>{String(c.op)} {String(c.path)}</li>)}</ul></section>}
        </section>
        <section className="bxw-menu bxw-menu-new" data-menu="new" aria-label={isLiquidTab ? 'New liquid class' : 'New method'} hidden={menu !== 'new'}>
            <button type="button" disabled={storageBusy} onClick={() => { clearSaveTarget(); if (!isLiquidTab) { setValues({ bindings: {}, dependencies: {}, initialState: {} }); setAck(false); clearResetAck(); } setActive(isLiquidTab ? { schema: 'bms.bioxp-liquid-class.v1', name: '' } : newMethod()); if (isLiquidTab) setSavedLiquid(null); else setSavedMethod(null); setMenu(''); setView('deck'); }}>New</button>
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
<label>Scientific example<select aria-label="Scientific example" disabled={storageBusy} value="" onChange={e => { const sample = ex[Number(e.target.value)]; if (sample) { clearSaveTarget(); setActive(clone(object(sample.method ?? sample))); setValues({ bindings: clone(object(sample.bindings)), dependencies: clone(object(sample.dependencies)), initialState: clone(object(sample.initial_state)) }); setSavedMethod(null); setAck(false); clearResetAck(); } }}><option value="">Choose a skeleton…</option>{ex.map((sample, i) => <option key={i} value={i}>{String(sample.name ?? object(sample.method).name ?? i)}</option>)}</select></label>
<label>Bound software fixture<select aria-label="Bound software fixture" disabled={storageBusy} value="" onChange={e => { const fixture = object(ex[Number(e.target.value)]?.bound_fixture); if (fixture.method) { clearSaveTarget(); setActive(clone(object(fixture.method))); setValues({ bindings: clone(object(fixture.bindings)), dependencies: clone(object(fixture.dependencies)), initialState: clone(object(fixture.initial_state)) }); setSavedMethod(null); setAck(false); clearResetAck(); setNotice(String(fixture.fixture_provenance ?? 'Software fixture only; not scientific or physical qualification.')); } }}><option value="">Choose explicit test inputs…</option>{ex.map((sample, i) => sample.bound_fixture ? <option key={i} value={i}>{String(sample.name ?? object(sample.method).name ?? i)} · software fixture only</option> : null)}</select></label>
</details>
            <details><summary>Parameters, expressions and bindings</summary><MethodFields label="Parameters" schema={properties.parameters ?? methodParameterSchema} rootSchema={rootSchema} value={activeDraft.parameters ?? []} onChange={v => setActive({ ...activeDraft, parameters: v })} /><MethodFields label="Bindings" schema={methodBindingsSchema(activeDraft, catalogData ?? {})} value={bindings} onChange={v => setBindings(object(v))} />
<select aria-label="Parameter preset" value="" onChange={e => void storage(async () => { const preset = await methodsGet<MethodRecord>(`presets/${enc(e.target.value)}`); setBindings(clone(object(preset.method.bindings))); setDependencies(clone(object(preset.method.dependencies))); })}><option value="">Load preset…</option>{methodRows<MethodRecord>(presetsData).map(pr => <option key={pr.id} value={pr.id}>{pr.name}</option>)}</select>
<button type="button" disabled={storageBusy} onClick={() => void storage(async () => { const preset = await methodsSave('presets', { schema: 'bms.bioxp-method-preset.v1', name: String(activeDraft.name), bindings: clone(bindings), dependencies: clone(dependencies) }, null); await methodsGet(`presets/${enc(preset.id)}/revisions/${preset.revision}`); await refetchPresets(); setNotice('Parameter preset saved.'); })}>Save parameter preset</button>
</details>
            <details><summary>Procedures and pinned dependencies</summary><BioXpMethodProcedures catalog={catalogData ?? {}} rootSchema={rootSchema} value={activeDraft.procedures} onChange={v => setActive({ ...activeDraft, procedures: v })} /><MethodFields label="Dependencies" value={dependencies} onChange={v => setDependencies(object(v))} /></details>
            <details><summary>Tip policy and initial assumptions</summary><MethodFields label="Tip policy" schema={properties.tip_policy ?? methodTipPolicySchema} rootSchema={rootSchema} value={activeDraft.tip_policy} onChange={v => setActive({ ...activeDraft, tip_policy: v })} /><MethodFields label="Initial assumptions" value={initialState} onChange={setInitialState} /><p>Planned contents are not observed robot state.</p></details>
            <details onToggle={e => { if (e.currentTarget.open) setAdvancedMethodVisited(true); }}><summary>All method fields and advanced controls</summary>{advancedMethodVisited && <MethodFields label="Method" schema={rootSchema} value={activeDraft} onChange={v => setActive(object(v))} />}</details>
            {String(activeDraft.schema).startsWith('bms.bioxp-workflow-draft.') && <button type="button" disabled={storageBusy} onClick={() => void storage(async () => { const migrated = await methodsPost<MethodValue>('migrate', { method: clone(activeDraft) }); setActive(object(migrated.method ?? migrated)); setNotice('Migrated into an editable method; original legacy content is retained by the migration contract. Save explicitly to create a revision.'); })}>Migrate legacy draft</button>}
        </section>}
    </>;
}
