import { useContext, useState } from 'react';
import { RepairWorkspaceContext, RepairWorkspaceClassSelection } from './repairWorkspaceClasses';
import { transferMode, switchTransferMode, transferFootprint, holderTransferFootprint } from '../lib/repairWorkspaceTransfer';
import type { MethodCatalog, MethodValue } from '../lib/bioxpMethods';
import type { BioXpOperatorJsonSchema as Schema } from '../lib/bioxpClient';
import { HOLDER_TARGET_OPTIONS, microSlot, deckResources, deckStations, type BioXpDeckSelection } from '../lib/bioxpWorkflowDeck';
import { BioXpSchemaVariantContext } from './BioXpSchemaInput';
import { MethodFields, object } from './BioXpMethodFields';
import './BioXpMethodPipettingEditor.css';
import { BioXpTransferSpeeds } from './BioXpTransferSpeeds';
import { BioXpLiquidDetection } from './BioXpLiquidDetection';

const scalar = (value: unknown) => typeof value === 'string' || typeof value === 'number' ? value : '';
/** OEM ClassStrip: 8-well strip, head reference at the start well, channels every second row (num, num+2, num+4, num+6). */
const OEM_STRIP_ADDRESSING = { row_increment: 2, column_increment: 0, reference_channel: 0 };
const stripAddressing = (station: unknown) => typeof station === 'string' && /^LOC_STRIP[1-4]$/.test(station) ? OEM_STRIP_ADDRESSING : undefined;
const display = (value: unknown): string => value === undefined ? 'Not set' : typeof value === 'string' ? value || 'Blank' : JSON.stringify(value);
const TABS = [['wells', 'Wells and amount'], ['class', 'Liquid class'], ['speeds', 'Speeds and timing'], ['detect', 'Liquid detection'], ['heights', 'Heights'], ['channels', 'Channels'], ['more', 'More']] as const;
/** Friendly projections change only edited fields; typed advanced inputs remain lossless. */
export function BioXpMethodPipettingEditor({ node, onChange, catalog, selection, onSelect, endpointLabels }: {
    node: MethodValue; onChange: (next: MethodValue) => void; catalog: MethodCatalog;
    selection: BioXpDeckSelection; onSelect: (next: BioXpDeckSelection) => void;
    /** Presentation only: planned labware names, never persisted into native inputs. */
    endpointLabels?: Partial<Record<'source' | 'destination', string>>;
}) {
    const workspace = useContext(RepairWorkspaceContext);
    const [tab, setTab] = useState('wells');
    const inputs = object(node.inputs);
    const action = node.action === 'native_intent' ? inputs.operation : node.action;
    if (!['move', 'transfer', 'lower', 'lift', 'mix'].includes(String(action)) || inputs.expr) return null;
    const entry = catalog.actions?.find(a => (a.action ?? a.id) === action);
    const sourceSchema = entry?.input_schema ?? entry?.inputs;
    const inputSchema = sourceSchema ? { ...sourceSchema, ...(action === 'transfer' && sourceSchema.oneOf ? { oneOf: sourceSchema.oneOf.map(s => ({ ...s, title: s.properties?.liquid || s.properties?.recipe ? 'Liquid class & recipe' : 'Manual speeds' })) } : {}), $defs: { ...object(catalog.native_definitions) as Record<string, Schema>, ...sourceSchema.$defs } } : undefined;
    const patch = (next: MethodValue) => onChange({ ...node, inputs: { ...inputs, ...next } });
    const variantIndex = (mode: 'manual' | 'class') => inputSchema?.oneOf?.findIndex(s => Boolean(s.properties?.liquid || s.properties?.recipe) === (mode === 'class'));
    const variantOwner = action === 'transfer' && inputSchema?.oneOf ? { selection: (label: string) => label === `Inputs ${node.step_id}` ? variantIndex(transferMode(node)) : undefined, change: (label: string, index: number) => { if (label !== `Inputs ${node.step_id}`) return false; onChange(switchTransferMode(node, index === variantIndex('class') ? 'class' : 'manual')); return true; } } : null;
    const advanced = <details><summary>Advanced input fields & expressions</summary><BioXpSchemaVariantContext.Provider value={variantOwner}><MethodFields label={`Inputs ${node.step_id}`} schema={inputSchema} value={inputs} onChange={next => onChange({ ...node, inputs: next })} /></BioXpSchemaVariantContext.Provider></details>;
    if (['lower', 'lift', 'mix'].includes(String(action))) {
        const station = deckStations.find(s => s.locationId != null && String(s.locationId) === String(inputs.location_id));
        const numeric = (key: string, title: string) => {
            const editable = inputs[key] === undefined || typeof inputs[key] === 'string' || typeof inputs[key] === 'number';
            return <label>{title}<input aria-label={title} inputMode="decimal" value={scalar(inputs[key])} disabled={!editable} placeholder={!editable ? 'Retained value — see Advanced' : 'Not set'} onChange={e => patch({ [key]: e.target.value })} /></label>;
        };
        const channels = Array.isArray(inputs.channels) ? inputs.channels : [];
        return <section aria-label="Pipetting step settings" className="bioxp-plan-leaf"><h3>{action === 'mix' ? 'Mix at current position' : action === 'lower' ? 'Lower pipettes' : 'Lift pipettes'}</h3>
            {action !== 'mix' ? <label>Station<select aria-label="Pipetting station" value={station?.id ?? ''} onChange={e => { const target = deckStations.find(s => s.id === e.target.value); if (target?.locationId != null) patch({ location_id: target.locationId }); }}><option value="">{inputs.location_id != null ? `Saved location ${String(inputs.location_id)}` : 'Choose station…'}</option>{deckStations.filter(s => s.locationId != null).map(s => <option key={s.id} value={s.id}>{s.label}</option>)}</select></label> : <><p>Mix uses the current head position; authored Move / Lower / Lift steps remain separate.</p><fieldset><legend>Plunger channels</legend>{[0, 1, 2, 3].map(channel => <label key={channel}><input aria-label={`Mix pipette ${channel + 1}`} type="checkbox" disabled={inputs.channels !== undefined && !Array.isArray(inputs.channels)} checked={channels.includes(channel)} onChange={e => patch({ channels: e.target.checked ? [...channels, channel] : channels.filter(c => c !== channel) })} />Pipette {channel + 1}</label>)}</fieldset>{numeric('volume_ul', 'Mix volume per plunger (µL)')}{numeric('aspirate_speed', 'Mix aspirate speed')}{numeric('dispense_speed', 'Mix dispense speed')}{numeric('cycles', 'Mix cycles')}</>}
            {action !== 'mix' && String(inputs.location_id) === '16' && <label>Holder row<select aria-label="Holder row" value={typeof inputs.holder_row === 'string' ? inputs.holder_row : ''} onChange={e => { const { holder_row: _row, ...rest } = inputs; onChange({ ...node, inputs: e.target.value ? { ...rest, holder_row: e.target.value } : rest }); }}><option value="">Bulk reagent holder fallback heights</option><option value="micro_row_1">Micro (4x) row 1</option><option value="micro_row_2">Micro (4x) row 2</option><option value="pcr_row_1">PCR (8x) row 1</option><option value="pcr_row_2">PCR (8x) row 2</option></select></label>}
            {action === 'lift' && numeric('height_steps', inputs.holder_row ? 'Height above holder row bottom (steps; empty = travel height)' : 'Lift height (steps)')}{advanced}
        </section>;
    }
    if (action === 'move') {
        const station = deckStations.find(s => s.locationId != null && String(s.locationId) === String(inputs.location_id));
        const flag = scalar(inputs.position_flag);
        const holderTarget = typeof inputs.target === 'string' ? inputs.target : '';
        const choose = (value: string) => {
            const { location_id: _location, well, position_flag, target: _target, ...rest } = inputs;
            if (value.startsWith('holder:')) { onChange({ ...node, inputs: { ...rest, target: value.slice(7) } }); return; }
            const next = deckStations.find(s => s.id === value);
            if (next?.locationId == null) return;
            const kept = holderTarget ? {} : { ...(well !== undefined ? { well } : {}), ...(position_flag !== undefined ? { position_flag } : {}) };
            onChange({ ...node, inputs: { ...rest, ...kept, location_id: next.locationId } });
        };
        return <section aria-label="Move settings" className="bioxp-plan-leaf">
            <label>Station<select aria-label="Move station" value={holderTarget ? `holder:${holderTarget}` : station?.id ?? ''} onChange={e => choose(e.target.value)}><option value="">{inputs.location_id != null ? `Saved location ${String(inputs.location_id)}` : 'Choose a station…'}</option>{deckStations.filter(s => s.locationId != null).map(s => <option key={s.id} value={s.id}>{s.label}</option>)}
                <optgroup label="Bulk reagent holder">{HOLDER_TARGET_OPTIONS.map(o => <option key={o.target} value={`holder:${o.target}`}>{o.label}</option>)}</optgroup></select></label>
            {holderTarget ? <p className="text-xs">Holder travel uses the saved XY at travel height. Lower/Lift and Transfer use the row's saved Z.</p> : <>
            <label>Reference well<input aria-label="Move reference well" value={scalar(inputs.well)} onChange={e => patch({ well: e.target.value })} /></label>
            <label>Move height<select aria-label="Move height" value={flag} onChange={e => patch({ position_flag: e.target.value })}><option value="">Choose height…</option><option value="0">Clearance height</option><option value="1">Calibrated high</option><option value="2">Calibrated low</option>{flag !== '' && !['0', '1', '2'].includes(String(flag)) && <option value={flag}>Saved value: {flag}</option>}</select></label>
            </>}
            <label>Movement<select aria-label="Movement" value={inputs.movement === undefined ? 'full' : String(inputs.movement)} onChange={e => patch({ movement: e.target.value })}><option value="full">Full</option><option value="fast">Fast lane</option>{inputs.movement !== undefined && !['full', 'fast'].includes(String(inputs.movement)) && <option value={String(inputs.movement)}>Saved value: {String(inputs.movement)}</option>}</select></label>
            {advanced}
        </section>;
    }
    const selectedStation = deckStations.find(s => s.id === selection.station);
    const endpoints = ['source', 'destination'] as const;
    const references = (side: typeof endpoints[number]): unknown[] => Array.isArray(object(inputs[side]).wells) ? object(inputs[side]).wells as unknown[] : [];
    const editEndpoint = (side: typeof endpoints[number], change: MethodValue) => patch({ [side]: { ...object(inputs[side]), ...change } });
    const channels = Array.isArray(inputs.channels) ? inputs.channels : [];
    const deckPlan = object(workspace.method.deck_plan);
    const materials = (Array.isArray(deckPlan.materials) ? deckPlan.materials as MethodValue[] : []).map(object);
    const assignments = (Array.isArray(deckPlan.assignments) ? deckPlan.assignments as MethodValue[] : []).map(object);
    const explicitChannel = endpoints.some(side => microSlot(object(inputs[side]).target));
    const boundChannels = inputs.channels !== undefined && !Array.isArray(inputs.channels);
    const planLabware = (Array.isArray(deckPlan.labware) ? deckPlan.labware as MethodValue[] : []).map(object);
    const volumeEditable = inputs.volume_ul === undefined || typeof inputs.volume_ul === 'string' || typeof inputs.volume_ul === 'number';
    const classResolved = transferMode(node) === 'class';
    const recipe = object(inputs.recipe);
    const recipeSchema = inputSchema?.oneOf?.find(s => s.properties?.recipe)?.properties?.recipe;
    const recipeModes = recipeSchema?.properties?.mode?.enum?.filter((v): v is string => typeof v === 'string') ?? [];
    const recipeEditable = (inputs.recipe === undefined || inputs.recipe !== null && typeof inputs.recipe === 'object' && !Array.isArray(inputs.recipe) && !recipe.expr) && (recipe.mode === undefined || typeof recipe.mode === 'string');
    return <section className="bioxp-transfer-scene" aria-label="Transfer editor">
        <div className="bxw-subtabs" role="tablist" aria-label="Step sections">{TABS.filter(([id]) => id !== 'detect' || classResolved).map(([id, label]) => <button key={id} type="button" role="tab" aria-selected={tab === id} onClick={() => setTab(id)}>{label}</button>)}</div>
        <div role="tabpanel" aria-label="Wells and amount" className="bioxp-transfer-tab is-wells" hidden={tab !== 'wells'}>
        <div className="bioxp-transfer-top">
        <div className="bioxp-transfer-amount"><label>Volume per channel<div><input aria-label="Volume per channel (µL)" inputMode="decimal" value={scalar(inputs.volume_ul)} disabled={!volumeEditable} placeholder={volumeEditable ? '—' : 'Retained'} onChange={e => patch({ volume_ul: e.target.value })} /><span>µL / channel / pair</span></div></label><div><strong>Ordered head-reference pairs</strong><ol aria-label="Transfer pairs">{Array.from({ length: Math.max(references('source').length, references('destination').length) }, (_, i) => <li key={i}>{display(references('source')[i])} → {display(references('destination')[i])}</li>)}</ol><small>No source broadcasting. Each source pairs with the destination at the same index.</small>{!volumeEditable && <small>Volume: {display(inputs.volume_ul)} · edit in Advanced.</small>}</div></div>
        <label>Transfer mode<select aria-label="Transfer mode" value={transferMode(node)} onChange={e => onChange(switchTransferMode(node, e.target.value as 'manual' | 'class'))}><option value="manual">Manual speeds</option><option value="class">Liquid class &amp; recipe</option></select></label>
        </div>
        <div className="bioxp-transfer-link">{endpoints.map((side, index) => {
            const current = object(inputs[side]);
            const station = deckStations.find(s => s.id === current.station);
            const resource = deckResources.find(s => s.id === current.station);
            const wells = references(side);
            const title = side === 'source' ? 'Source' : 'Destination';
            const nativeStation = deckStations.find(s => s.locationId != null && String(s.locationId) === String(current.location_id));
            const labware = (Array.isArray(object(workspace.method.deck_plan).labware) ? object(workspace.method.deck_plan).labware as MethodValue[] : []).map(object).filter(l => Object.hasOwn(current, 'labware_id') ? l.id === current.labware_id : nativeStation !== undefined && String(l.station) === nativeStation.id);
            const profile = (Array.isArray(workspace.dependencies.labware_profiles) ? workspace.dependencies.labware_profiles as MethodValue[] : []).map(object).find(p => labware.length === 1 && p.id === labware[0].profile_id);
            const holder = HOLDER_TARGET_OPTIONS.find(o => o.target === current.target);
            const footprints = wells.map(well => holder ? holderTransferFootprint(holder.target, channels) : transferFootprint(well, channels, profile?.native_addressing ?? stripAddressing(current.station)));
            const opposite = microSlot(object(inputs[endpoints[1 - index]]).target);
            const chooseHolder = (target: string) => {
                const { target: _target, holder_row: _row, material_id: _material, labware_id: _labware, ...rest } = current;
                const explicit = microSlot(target);
                patch({ ...(explicit ? { channels: [explicit.channel] } : {}), [side]: target ? { ...rest, station: 'LOC_TROUGH', location_id: 16, target, wells: wells.length ? wells : ['A1'] } : rest });
            };
            const columns = resource ? Math.max(...resource.points.map(p => p.column)) + 1 : 0;
            const byMaterial = Object.hasOwn(current, 'material_id');
            const material = materials.find(m => m.id === current.material_id);
            const materialLabware = byMaterial ? [...new Set(assignments.filter(a => a.material_id === current.material_id).map(a => String(a.labware_id)))] : [];
            return <div className="bioxp-transfer-endpoint" key={side}>
                {index === 1 && <span className="bioxp-transfer-arrow" aria-hidden="true">→</span>}
                <header><small>{title}</small><h3>{byMaterial ? String(material?.name || current.material_id || 'Choose material') : holder?.label || endpointLabels?.[side] || station?.label || display(current.station)}</h3><span>{byMaterial ? 'by material' : `${wells.length} reference${wells.length === 1 ? '' : 's'}`}</span></header>
                <div className="bioxp-endpoint-mode" role="group" aria-label={`${title} by`}><button type="button" aria-pressed={byMaterial} onClick={() => { if (!byMaterial) patch({ [side]: { material_id: material?.id ?? materials[0]?.id ?? '', ...(typeof current.labware_id === 'string' ? { labware_id: current.labware_id } : {}) } }); }}>Material</button><button type="button" aria-pressed={!byMaterial} onClick={() => { if (byMaterial) { const rest = { ...current }; delete rest.material_id; patch({ [side]: { station: '', location_id: '', wells: [], ...rest } }); } }}>Wells</button></div>
                {byMaterial && <div className="bioxp-endpoint-material"><label>{title} material<select aria-label={`${title} material`} value={String(current.material_id ?? '')} onChange={e => patch({ [side]: { ...current, material_id: e.target.value } })}><option value="">Choose material…</option>{!!current.material_id && !material && <option value={String(current.material_id)}>Saved: {String(current.material_id)}</option>}{materials.map(m => <option key={String(m.id)} value={String(m.id)}>{String(m.name || m.id)}</option>)}</select></label>
                    {materialLabware.length > 1 && <label>{title} labware<select aria-label={`${title} material labware`} value={String(current.labware_id ?? '')} onChange={e => { const next = { ...current }; if (e.target.value) next.labware_id = e.target.value; else delete next.labware_id; patch({ [side]: next }); }}><option value="">Choose which labware…</option>{materialLabware.map(id => <option key={id} value={id}>{String(planLabware.find(l => l.id === id)?.name || id)}</option>)}</select></label>}
                    <small>{materials.length ? 'Wells come from the starting deck when the method is compiled.' : 'Add samples or reagents to the starting deck first.'}</small></div>}
                {!byMaterial && <label>{title} holder position<select aria-label={`${title} holder position`} value={typeof current.target === 'string' ? current.target : ''} onChange={e => chooseHolder(e.target.value)}><option value="">Ordinary station / well addressing</option>{typeof current.target === 'string' && !holder && <option value={current.target}>Saved: {current.target}</option>}{HOLDER_TARGET_OPTIONS.map(o => {
                    const slot = microSlot(o.target);
                    return <option key={o.target} value={o.target} disabled={!!slot && (boundChannels || !!opposite && slot.channel !== opposite.channel)}>{o.label}</option>;
                })}</select></label>}
                {holder && <p>{microSlot(holder.target) ? 'This alignment places the named pipette over the selected tube slot and fixes the transfer channel.' : holder.target.includes('_MICRO_') ? 'One row alignment: P1–P4 address tubes 1–4. Select the pipette channel(s) below; no separate tube XY is needed.' : 'Named PCR alignment; pipette channels follow every second well from this head position.'} Holder transfers use the saved row Z, including liquid detection. References retain the ordered transfer-pair count.</p>}
                {byMaterial || holder ? null : resource ? <div className="bioxp-transfer-plate" role="group" aria-label={`${title} wells`} style={{ gridTemplateColumns: `1.2em repeat(${columns}, minmax(0, 1.4rem))` }}>
                    <span />{Array.from({ length: columns }, (_, i) => <small key={i}>{i + 1}</small>)}
                    {Array.from({ length: 8 }, (_, row) => <div className="bioxp-transfer-row" key={row}><small>{String.fromCharCode(65 + row)}</small>{resource.points.filter(p => p.row === row).map(p => <button key={p.well} type="button" aria-label={`${title} well ${p.well}`} aria-pressed={selection.station === resource.id && selection.wells.includes(p.well)} data-authored={wells.includes(p.well)} data-footprint={footprints.flatMap(rows => rows ?? []).some(row => row.well === p.well)} title={`${p.well} · ${footprints.flatMap((rows, pair) => (rows ?? []).filter(row => row.well === p.well).map(row => `pair ${pair + 1} P${row.channel + 1}`)).join(', ')}${wells.includes(p.well) ? ` · reference ${wells.indexOf(p.well) + 1}` : ''}`} onClick={() => onSelect({ station: resource.id, wells: selection.station !== resource.id ? [p.well] : selection.wells.includes(p.well) ? selection.wells.filter(w => w !== p.well) : [...selection.wells, p.well] })}><span>{wells.includes(p.well) ? wells.indexOf(p.well) + 1 : ''}</span></button>)}</div>)}
                </div> : <div className="bioxp-transfer-unmapped">{display(inputs[side])}<p>Select a deck station to view its wells.</p></div>}
                {!byMaterial && nativeStation?.id !== current.station && <small>Retained native endpoint: {nativeStation?.label ?? 'Unknown location'} ({display(current.location_id)}). Planning label is unchanged.</small>}
                <ol aria-label={`${title} per-channel footprints`}>{wells.map((well, i) => <li key={i}>Pair {i + 1} · reference {display(well)}: {footprints[i] ? footprints[i]!.map(p => `P${p.channel + 1} ${p.well}${resource && !resource.points.some(point => point.well === p.well) ? ' (outside displayed plate)' : ''}`).join(', ') : 'Mapping unavailable'} · {display(inputs.volume_ul)} µL per channel</li>)}</ol>
                <p className="bioxp-transfer-reference-summary">{wells.length ? wells.map(display).join(' → ') : 'No authored references'}<small>{station?.label || display(current.station)} · location {display(current.location_id)}</small></p>
                <div className="bioxp-transfer-tools"><button type="button" disabled={selectedStation?.locationId == null} onClick={() => { if (selectedStation?.locationId != null) { const rest = { ...current }; delete rest.material_id; delete rest.target; delete rest.holder_row; patch({ [side]: { ...rest, station: selectedStation.id, location_id: selectedStation.locationId, wells: [...selection.wells] } }); } }}>Use deck selection as {side}</button><button type="button" disabled={typeof current.station !== 'string'} onClick={() => onSelect({ station: String(current.station), wells: wells.filter((w): w is string => typeof w === 'string') })}>Show {side} on deck</button></div>
            </div>;
        })}</div>
        <div className="bioxp-transfer-selection" role="status">Selection: {selectedStation?.label || selection.station || 'None'} · {selection.wells.join(', ') || 'No wells'}<small>Click wells to select; use an endpoint button to adopt. Filled wells and numbers show authored order.</small></div>
        </div>
        <div role="tabpanel" aria-label="Liquid class" className="bioxp-transfer-tab is-class" hidden={tab !== 'class'}>
        {classResolved && <RepairWorkspaceClassSelection owner={node} value={inputs.liquid} schema={inputSchema?.oneOf?.find(s => s.properties?.liquid)?.properties?.liquid} onChange={liquid => patch({ liquid })} />}
        {classResolved && recipeModes.length > 0 && <label className="bioxp-transfer-recipe-mode">Native recipe mode<select aria-label="Native recipe mode" disabled={!recipeEditable} value={typeof recipe.mode === 'string' ? recipe.mode : ''} onChange={e => { if (e.target.value) patch({ recipe: { ...recipe, mode: e.target.value } }); }}><option value="">{recipeEditable ? 'Not authored' : 'Retained value — Advanced'}</option>{typeof recipe.mode === 'string' && !recipeModes.includes(recipe.mode) && <option value={recipe.mode}>Saved: {recipe.mode}</option>}{recipeModes.map(mode => <option key={mode} value={mode}>{mode}</option>)}</select></label>}
        <p className="bioxp-transfer-recipe"><strong>Liquid class & recipe</strong><span>{classResolved ? `Liquid mode: ${display(object(object(inputs.liquid).context).mode)} · Recipe mode: ${display(recipe.mode)}` : 'Explicit native settings · no liquid class or recipe authored'}</span><small>Choose or edit the declared native recipe and liquid settings in Advanced; no implicit tips or mixing.</small></p>
        </div>
        <div role="tabpanel" aria-label="Speeds and timing" className="bioxp-transfer-tab is-speeds" hidden={tab !== 'speeds'}>
        {classResolved && !!object(inputs.liquid).liquid_class && <BioXpTransferSpeeds liquid={object(inputs.liquid)} recipe={recipe} onLiquid={liquid => patch({ liquid })} onRecipe={next => patch({ recipe: next })} />}
        <div className="bioxp-transfer-motion">
            {!classResolved && (['aspirate_speed', 'dispense_speed'] as const).map(key => { const title = key === 'aspirate_speed' ? 'Aspirate speed' : 'Dispense speed'; const editable = inputs[key] === undefined || typeof inputs[key] === 'string' || typeof inputs[key] === 'number'; return <label key={key}>{title}<input aria-label={title} inputMode="decimal" value={scalar(inputs[key])} disabled={!editable} placeholder={editable ? 'Not set' : 'Retained value — see Advanced'} onChange={e => patch({ [key]: e.target.value })} /></label>; })}
        </div>
        {classResolved && !object(inputs.liquid).liquid_class && <small>Choose a liquid class first; its speeds and delays appear here.</small>}
        </div>
        <div role="tabpanel" aria-label="Liquid detection" className="bioxp-transfer-tab is-detect" hidden={tab !== 'detect'}>
        {classResolved && <BioXpLiquidDetection value={inputs.liquid_detection} onChange={next => patch({ liquid_detection: next })} />}
        </div>
        <div role="tabpanel" aria-label="Heights" className="bioxp-transfer-tab is-heights" hidden={tab !== 'heights'}>
        <div className="bioxp-transfer-motion" aria-label="Pipetting speeds and heights">
            {endpoints.map(side => {
                const title = side === 'source' ? 'Source' : 'Destination';
                const flagKey = `${side}_position_flag`, liftKey = `${side}_lift_height_steps`;
                const holderEndpoint = typeof object(inputs[side]).target === 'string' && HOLDER_TARGET_OPTIONS.some(o => o.target === object(inputs[side]).target);
                const flag = scalar(inputs[flagKey]), lift = inputs[liftKey];
                const flagEditable = inputs[flagKey] === undefined || typeof inputs[flagKey] === 'string' || typeof inputs[flagKey] === 'number';
                const liftEditable = lift === undefined || lift === null || typeof lift === 'string' || typeof lift === 'number';
                return <fieldset key={side}><legend>{title}</legend>
                    {holderEndpoint && <small>Holder XY travel remains at clearance; lowering, lift and pLLD use this row's saved Z, not bulk reagent holder fallback heights.</small>}
                    <label>{title} move Z position<select disabled={!flagEditable} value={flag} onChange={e => patch({ [flagKey]: e.target.value })}><option value="">Choose move height</option><option value="0">Clearance height</option><option value="1">Calibrated high</option><option value="2">Calibrated low</option>{flag !== '' && !['0', '1', '2'].includes(String(flag)) && <option value={flag}>Saved value: {flag}</option>}</select></label>
                    <label>{title} lift target<select disabled={!liftEditable} value={lift === null ? 'high' : ''} onChange={e => patch({ [liftKey]: e.target.value === 'high' ? null : '' })}><option value="">Explicit height (steps)</option><option value="high">Calibrated high</option></select></label>
                    <label>{title} lift height (steps above calibrated low)<input inputMode="decimal" disabled={!liftEditable || lift === null} value={scalar(lift)} onChange={e => patch({ [liftKey]: e.target.value })} /></label>
                    <small>{lift === null ? 'Deliberate calibrated-high lift.' : lift === undefined || lift === '' ? 'Blank height is incomplete, not calibrated high.' : `Lift ${display(lift)} steps.`}</small>
                </fieldset>;
            })}
            <div className="bioxp-transfer-tools"><button type="button" onClick={() => patch({ source: inputs.destination, destination: inputs.source, source_position_flag: inputs.destination_position_flag, destination_position_flag: inputs.source_position_flag, source_lift_height_steps: inputs.destination_lift_height_steps, destination_lift_height_steps: inputs.source_lift_height_steps })}>Swap source and destination</button>{endpoints.map(side => <button key={side} type="button" onClick={() => { const { target: _target, holder_row: _row, ...rest } = object(inputs[side]); patch({ [side]: { ...rest, station: '', location_id: '', wells: [] } }); }}>Clear {side}</button>)}</div>
        </div>
        </div>
        <div role="tabpanel" aria-label="Channels" className="bioxp-transfer-tab is-channels" hidden={tab !== 'channels'}>
        <fieldset className="bioxp-transfer-channels"><legend>Plunger channels</legend>{[0, 1, 2, 3].map(channel => <label key={channel}><input type="checkbox" aria-label={`Transfer pipette ${channel + 1}`} checked={channels.includes(channel)} disabled={explicitChannel || boundChannels} onChange={e => patch({ channels: e.target.checked ? [...channels, channel] : channels.filter(c => c !== channel) })} />Pipette {channel + 1}</label>)}<small>Shared head positioning · native TipLocation alignment. Saved channels: {display(inputs.channels)}</small></fieldset>
        <details className="bioxp-transfer-order"><summary>Reference order</summary>{endpoints.map(side => <div key={side}><h4>{side === 'source' ? 'Source' : 'Destination'}</h4><ol>{references(side).map((well, index, wells) => <li key={index}>{display(well)}<button type="button" aria-label={`Move ${side} reference ${index + 1} earlier`} disabled={index === 0} onClick={() => { const next = [...wells]; [next[index - 1], next[index]] = [next[index], next[index - 1]]; editEndpoint(side, { wells: next }); }}>↑</button><button type="button" aria-label={`Move ${side} reference ${index + 1} later`} disabled={index === wells.length - 1} onClick={() => { const next = [...wells]; [next[index + 1], next[index]] = [next[index], next[index + 1]]; editEndpoint(side, { wells: next }); }}>↓</button></li>)}</ol></div>)}</details>
        </div>
        <div role="tabpanel" aria-label="More" className="bioxp-transfer-tab is-more" hidden={tab !== 'more'}>
        {advanced}
        </div>
    </section>;
}
