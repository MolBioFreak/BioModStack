import type { ProtenixComponent } from './protenixChemistry';
import { protenixEntityKey } from './protenixChemistry';

// Native Boltz dialect: do not reinterpret Protenix PTMs or entity ordinals.
type Token = [string, number | string];
type Atom = [string, number, string];
export type BoltzConstraint = { bond: { atom1: Atom; atom2: Atom } }
    | { contact: { token1: Token; token2: Token; max_distance?: number; force?: boolean } }
    | { pocket: { binder: string; contacts: Token[]; max_distance?: number; force?: boolean } };
export type BoltzProperty = { affinity: { binder: string } };
type Component = Omit<ProtenixComponent, 'ccd' | 'msa' | 'modifications'> & {
    ccd?: string | string[]; msa?: string | { precomputed_msa_dir?: string }; cyclic?: boolean;
    modifications?: Array<{ position: number; ccd: string } | NonNullable<ProtenixComponent['modifications']>[number]>;
};

const detailsClass = 'rounded-xl border border-slate-700 bg-slate-900/50 p-4 space-y-3';
const summaryClass = 'cursor-pointer select-none text-sm font-semibold text-slate-200 hover:text-white';
const hintClass = 'text-xs text-slate-400 leading-relaxed';
const fieldsetClass = 'space-y-3 rounded-lg border border-slate-700/70 bg-slate-950/40 p-3';
const legendClass = 'px-1.5 text-xs font-semibold text-slate-200';
const labelClass = 'flex flex-col gap-1 text-xs text-slate-300';
const checkboxLabelClass = 'inline-flex items-center gap-2 text-xs text-slate-300 cursor-pointer';
const inputClass = 'bg-slate-900 border border-slate-600 text-slate-100 rounded px-2.5 py-1.5 text-xs focus:border-blue-500 focus:outline-none';
const checkboxClass = 'h-3.5 w-3.5 rounded border-slate-600 bg-slate-900 text-blue-500 focus:ring-blue-500';
const addButtonClass = 'inline-flex items-center rounded-md border border-slate-600 bg-slate-800/80 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 hover:text-white transition-colors';
const removeButtonClass = 'inline-flex items-center rounded-md border border-red-500/30 bg-red-500/10 px-2 py-1 text-xs font-medium text-red-300 hover:bg-red-500/20 transition-colors';

export function BoltzChemistryControls({ components, onComponentChange, constraints, onConstraintsChange, properties, onPropertiesChange, seed, onSeedChange, hideSeed = false }: {
    components: ProtenixComponent[]; onComponentChange: (key: string, patch: Partial<ProtenixComponent>) => void;
    constraints?: BoltzConstraint[]; onConstraintsChange: (value: BoltzConstraint[]) => void;
    properties?: BoltzProperty[]; onPropertiesChange: (value: BoltzProperty[]) => void;
    seed: string; onSeedChange: (value: string) => void;
    hideSeed?: boolean;
}) {
    const change = (c: Component, patch: Partial<Component>) => onComponentChange(protenixEntityKey(c as ProtenixComponent), patch as Partial<ProtenixComponent>);
    const token = (label: string, value: Token | Atom, update: (value: any) => void) => <span className="inline-flex flex-wrap items-center gap-1.5">
        <input aria-label={`${label} chain`} className={`${inputClass} w-20`} value={value[0]} onChange={e => update([e.target.value, ...value.slice(1)])} />
        <input aria-label={`${label} residue or atom`} className={`${inputClass} w-24`} value={value[1]} onChange={e => update([value[0], /^[0-9]+$/.test(e.target.value) ? Number(e.target.value) : e.target.value, ...value.slice(2)])} />
        {value.length === 3 && <input aria-label={`${label} atom`} className={`${inputClass} w-20`} value={value[2]} onChange={e => update([value[0], value[1], e.target.value])} />}
    </span>;
    return <details className={detailsClass}><summary className={summaryClass}>Boltz native chemistry and constraints</summary>
        <p className={hintClass}>Boltz uses chain/copy IDs and position/CCD modifications. Other model annotations are retained without conversion. Residue positions are 1-based; review endpoints after sequence or copy-ID edits.</p>
        {!hideSeed && <label className={`${labelClass} max-w-xs`}>Boltz random seed (optional)<input aria-label="Boltz seed" type="number" className={inputClass} value={seed} onChange={e => onSeedChange(e.target.value)} /></label>}
        {(components as Component[]).map((c, i) => <fieldset key={protenixEntityKey(c as ProtenixComponent)} className={fieldsetClass}><legend className={legendClass}>Boltz entity {i + 1}: {c.name || c.id}</legend>
            <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3 items-end">
                <input aria-label={`Boltz entity ${i + 1} name`} className={inputClass} value={c.name ?? ''} onChange={e => change(c, { name: e.target.value })} />
                <label className={labelClass}>Copies<input aria-label={`Boltz entity ${i + 1} count`} type="number" min={1} className={inputClass} value={c.count ?? 1} onChange={e => change(c, { count: e.target.value === '' ? undefined : Number(e.target.value) })} /></label>
                <label className={labelClass}>Ordered copy IDs<input aria-label={`Boltz entity ${i + 1} copy IDs`} className={inputClass} value={c.copy_ids?.join(',') ?? ''} onChange={e => change(c, { copy_ids: e.target.value === '' ? undefined : e.target.value.split(',').map(v => v.trim()) })} /></label>
            </div>
            {['protein', 'peptide', 'dna', 'rna'].includes(c.type) && <div className="space-y-2">
                <label className={checkboxLabelClass}><input aria-label={`Boltz entity ${i + 1} cyclic`} type="checkbox" className={checkboxClass} checked={c.cyclic ?? false} onChange={e => change(c, { cyclic: e.target.checked })} />Cyclic</label>
                {(c.modifications ?? []).map((m, j) => 'position' in m ? <div key={j} className="flex flex-wrap items-center gap-2">
                    <input aria-label={`Boltz entity ${i + 1} modification ${j + 1} position`} type="number" min={1} className={`${inputClass} w-24`} value={m.position} onChange={e => change(c, { modifications: c.modifications!.map((v, k) => k === j ? { ...m, position: Number(e.target.value) } : v) })} />
                    <input aria-label={`Boltz entity ${i + 1} modification ${j + 1} CCD`} className={`${inputClass} w-32`} value={m.ccd} onChange={e => change(c, { modifications: c.modifications!.map((v, k) => k === j ? { ...m, ccd: e.target.value } : v) })} />
                    <button type="button" className={removeButtonClass} onClick={() => change(c, { modifications: c.modifications!.filter((_, k) => k !== j) })}>Remove Boltz modification {j + 1}</button>
                </div> : <p key={j} className={hintClass}>Retained other-model modification; edit in its native controls.</p>)}
                <button type="button" className={addButtonClass} onClick={() => change(c, { modifications: [...(c.modifications ?? []), { position: 1, ccd: '' }] })}>Add Boltz modification to {c.id}</button>
            </div>}
            {['protein', 'peptide'].includes(c.type) && <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 items-end">
                <label className={labelClass}>MSA<select aria-label={`Boltz entity ${i + 1} MSA mode`} className={inputClass} value={typeof c.msa === 'string' ? c.msa === 'empty' ? 'empty' : c.msa === '' ? 'auto' : 'path' : 'inherit'} onChange={e => change(c, { msa: e.target.value === 'inherit' ? undefined : e.target.value === 'empty' ? 'empty' : '' })}>
                    <option value="inherit">Inherited / omitted</option><option value="auto">Native automatic (blank)</option><option value="empty">Explicit no MSA</option><option value="path">Supplied path</option>
                </select></label>
                <input aria-label={`Boltz entity ${i + 1} MSA path`} className={inputClass} value={typeof c.msa === 'string' && c.msa !== 'empty' ? c.msa : ''} onChange={e => change(c, { msa: e.target.value })} />
            </div>}
            {c.type === 'ligand' && <label className={labelClass}>CCD code or ordered CCD list<input aria-label={`Boltz entity ${i + 1} CCD`} className={inputClass} value={Array.isArray(c.ccd) ? c.ccd.join(',') : c.ccd ?? ''} onChange={e => change(c, { ccd: e.target.value.includes(',') ? e.target.value.split(',').map(v => v.trim()) : e.target.value })} /></label>}
        </fieldset>)}
        {(constraints ?? []).map((constraint, i) => {
            const update = (next: BoltzConstraint) => onConstraintsChange(constraints!.map((c, j) => j === i ? next : c));
            return <fieldset key={i} className={fieldsetClass}><legend className={legendClass}>Boltz constraint {i + 1}</legend>
                {'bond' in constraint && <div className="flex flex-wrap items-center gap-2">{token(`Boltz bond ${i + 1} atom1`, constraint.bond.atom1, atom1 => update({ bond: { ...constraint.bond, atom1 } }))}{token(`Boltz bond ${i + 1} atom2`, constraint.bond.atom2, atom2 => update({ bond: { ...constraint.bond, atom2 } }))}</div>}
                {'contact' in constraint && <div className="flex flex-wrap items-center gap-2">{token(`Boltz contact ${i + 1} token1`, constraint.contact.token1, token1 => update({ contact: { ...constraint.contact, token1 } }))}{token(`Boltz contact ${i + 1} token2`, constraint.contact.token2, token2 => update({ contact: { ...constraint.contact, token2 } }))}</div>}
                {'pocket' in constraint && <div className="space-y-2"><input aria-label={`Boltz pocket ${i + 1} binder`} className={`${inputClass} w-32`} value={constraint.pocket.binder} onChange={e => update({ pocket: { ...constraint.pocket, binder: e.target.value } })} />
                    {constraint.pocket.contacts.map((c, j) => <div key={j} className="flex flex-wrap items-center gap-2">{token(`Boltz pocket ${i + 1} contact ${j + 1}`, c, next => update({ pocket: { ...constraint.pocket, contacts: constraint.pocket.contacts.map((v, k) => k === j ? next : v) } }))}<button type="button" className={removeButtonClass} onClick={() => update({ pocket: { ...constraint.pocket, contacts: constraint.pocket.contacts.filter((_, k) => k !== j) } })}>Remove pocket contact {j + 1}</button></div>)}
                    <button type="button" className={addButtonClass} onClick={() => update({ pocket: { ...constraint.pocket, contacts: [...constraint.pocket.contacts, ['', 1]] } })}>Add pocket contact</button></div>}
                {('contact' in constraint || 'pocket' in constraint) && (() => { const key = 'contact' in constraint ? 'contact' : 'pocket'; const value = 'contact' in constraint ? constraint.contact : constraint.pocket; return <div className="flex flex-wrap items-end gap-3">
                    <label className={labelClass}>Maximum distance (Å)<input aria-label={`Boltz constraint ${i + 1} max distance`} type="number" className={`${inputClass} w-28`} value={value.max_distance ?? ''} onChange={e => update({ [key]: { ...value, max_distance: e.target.value === '' ? undefined : Number(e.target.value) } } as BoltzConstraint)} /></label>
                    <label className={checkboxLabelClass}><input aria-label={`Boltz constraint ${i + 1} force`} type="checkbox" className={checkboxClass} checked={value.force ?? false} onChange={e => update({ [key]: { ...value, force: e.target.checked } } as BoltzConstraint)} />Force</label>
                </div>; })()}
                <button type="button" className={removeButtonClass} onClick={() => onConstraintsChange(constraints!.filter((_, j) => j !== i))}>Remove Boltz constraint {i + 1}</button>
            </fieldset>;
        })}
        <div className="flex flex-wrap gap-2">
            <button type="button" className={addButtonClass} onClick={() => onConstraintsChange([...(constraints ?? []), { bond: { atom1: ['', 1, ''], atom2: ['', 1, ''] } }])}>Add Boltz bond</button>
            <button type="button" className={addButtonClass} onClick={() => onConstraintsChange([...(constraints ?? []), { contact: { token1: ['', 1], token2: ['', 1] } }])}>Add Boltz contact</button>
            <button type="button" className={addButtonClass} onClick={() => onConstraintsChange([...(constraints ?? []), { pocket: { binder: '', contacts: [] } }])}>Add Boltz pocket</button>
        </div>
        <div className="space-y-2">
            {(properties ?? []).map((property, i) => <label key={i} className="flex flex-wrap items-center gap-2 text-xs text-slate-300">Affinity ligand chain<input aria-label={`Boltz affinity ${i + 1} ligand`} className={`${inputClass} w-28`} value={property.affinity.binder} onChange={e => onPropertiesChange(properties!.map((p, j) => i === j ? { affinity: { binder: e.target.value } } : p))} /><button type="button" className={removeButtonClass} onClick={() => onPropertiesChange(properties!.filter((_, j) => i !== j))}>Remove affinity {i + 1}</button></label>)}
            <button type="button" className={addButtonClass} onClick={() => onPropertiesChange([...(properties ?? []), { affinity: { binder: '' } }])}>Add explicit affinity ligand</button>
        </div>
    </details>;
}
