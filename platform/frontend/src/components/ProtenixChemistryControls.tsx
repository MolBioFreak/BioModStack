import { uploadFile, fetchModelById } from '../lib/api';
import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { protenixEntityKey, type ProtenixComponent, type ProtenixBond, type ProtenixConstraint } from './protenixChemistry';
import { formatBmsBlobRefSummary, isBmsBlobRef } from '../lib/blobRefs';

const style = 'bg-slate-900 border border-slate-700 rounded px-2 py-1 text-sm w-full';
type FieldSchema = { description?: string; default?: string | number; pattern?: string };
function Field({ label, value, onChange, numeric = false, multiline = false, schema, step = 1 }: {
    label: string; value: unknown; onChange: (value: string | number | undefined) => void; numeric?: boolean; multiline?: boolean; schema?: FieldSchema; step?: number | 'any';
}) {
    if (isBmsBlobRef(value)) {
        return (
            <div className="block text-xs text-slate-300">
                <div>{label}</div>
                <div className="mt-1 flex items-center justify-between gap-2 rounded border border-slate-700 bg-slate-900/70 px-2 py-1 text-slate-300">
                    <span className="truncate">{formatBmsBlobRefSummary(value)}</span>
                    <button type="button" className="shrink-0 text-cyan-300 hover:underline" onClick={() => onChange(undefined)}>Clear</button>
                </div>
            </div>
        );
    }
    const safeValue = typeof value === 'string' || typeof value === 'number' ? value : '';
    return <label title={schema?.description} className="block text-xs text-slate-300">{label}{multiline
        ? <textarea aria-label={label} className={style} value={safeValue} onChange={e => onChange(e.target.value)} />
        : <input aria-label={label} placeholder={schema?.default === undefined ? undefined : `Native default: ${schema.default}`} pattern={schema?.pattern} className={style} type={numeric ? 'number' : 'text'} step={numeric ? step : undefined} value={safeValue}
            onChange={e => onChange(numeric ? (e.target.value === '' ? undefined : Number(e.target.value)) : e.target.value)} />}</label>;
}

export function ProtenixChemistryControls({ components, onComponentChange, bonds, onBondsChange, constraint, onConstraintChange }: {
    components: ProtenixComponent[]; onComponentChange: (id: string, patch: Partial<ProtenixComponent>) => void;
    bonds?: ProtenixBond[]; onBondsChange: (bonds: ProtenixBond[]) => void;
    constraint?: ProtenixConstraint; onConstraintChange: (constraint: ProtenixConstraint) => void;
}) {
    const [fileError, setFileError] = useState('');
    // Reuse the public model/mode discovery owner; metadata never enters params.
    const model = useQuery({ queryKey: ['model', 'protenix'], queryFn: () => fetchModelById('protenix') });
    const schema = model.data?.data?.modes?.find((mode: { id: string }) => mode.id === 'complex')?.parameter_schema;
    const componentFields = schema?.$defs?.Component?.properties;

    return <section aria-label="Protenix chemistry" className="space-y-4 border-t border-slate-700 pt-4">
        <h3>Protenix molecular chemistry</h3>
        {schema && <p className="text-xs text-slate-400">Native contract: {schema.schema_name} v{schema.schema_version}</p>}
        <p className="text-xs text-slate-400">1-based positions and entity order; CCD substitutions use CCD_ IDs.</p>
        {components.map((component, entity) => {
            const change = (patch: Partial<ProtenixComponent>) => onComponentChange(protenixEntityKey(component), patch);
            const nucleic = component.type === 'dna' || component.type === 'rna';
            const polymer = nucleic || component.type === 'protein' || component.type === 'peptide';
            return <details key={`${protenixEntityKey(component)}:${entity}`} open className="space-y-2"><summary>Entity {entity + 1}: {component.id} ({component.type})</summary>
                <div className="grid grid-cols-2 gap-2">
                    <Field label={`Entity ${entity + 1} ID`} value={component.id} onChange={value => change({ id: String(value ?? '') })} />
                    <Field label={`Entity ${entity + 1} name`} value={component.name} onChange={value => change({ name: String(value ?? '') })} />
                    <Field label={`Entity ${entity + 1} count`} schema={componentFields?.count} numeric value={component.count} onChange={value => change({ count: value as number | undefined })} />
                    <Field label={`Entity ${entity + 1} copy IDs (comma separated)`} value={component.copy_ids?.join(',')} onChange={value => change({ copy_ids: String(value).split(',').map(id => id.trim()) })} />
                    <button type="button" onClick={() => change({ copy_ids: undefined })}>Omit entity {entity + 1} copy IDs</button>
                </div>
                <p className="text-xs">One unique copy ID per copy; leave count blank for default.</p>
                {polymer && <div>
                    <Field label={`Entity ${entity + 1} sequence`} value={component.sequence} multiline onChange={value => change({ sequence: String(value ?? '') })} />
                    {(component.modifications ?? []).map((modification, index) => {
                        if ('position' in modification) return <p key={index}>Retained Boltz modification; edit in Boltz native controls.</p>;
                        const positionKey = nucleic ? 'basePosition' : 'ptmPosition';
                        const typeKey = nucleic ? 'modificationType' : 'ptmType';
                        const row = modification as unknown as Record<string, string | number>;
                        const update = (key: string, value: string | number | undefined) => change({ modifications: component.modifications!.map((item, i) => i === index ? { ...item, [key]: value } : item) });
                        return <div key={index} className="grid grid-cols-3 gap-2">
                            <Field label={`Entity ${entity + 1} modification ${index + 1} position`} numeric value={row[positionKey]} onChange={v => update(positionKey, v)} />
                            <Field label={`Entity ${entity + 1} modification ${index + 1} CCD`} schema={schema?.$defs?.[nucleic ? 'BaseModification' : 'ProteinModification']?.properties?.[typeKey]} value={row[typeKey]} onChange={v => update(typeKey, v)} />
                            <button type="button" onClick={() => change({ modifications: component.modifications!.filter((_, i) => i !== index) })}>Remove modification</button>
                        </div>;
                    })}
                    <button type="button" onClick={() => change({ modifications: [...component.modifications ?? [], nucleic ? { basePosition: 1, modificationType: 'CCD_' } : { ptmPosition: 1, ptmType: 'CCD_' }] })}>Add modification to entity {entity + 1}</button>
                </div>}
                <details><summary>Native alignment, template and ligand inputs</summary>
                    {(component.type === 'protein' || component.type === 'peptide' || component.type === 'rna') && <>
                        {(component.type === 'rna' ? ['unpairedMsa', 'unpairedMsaPath'] as const : ['pairedMsa', 'unpairedMsa', 'pairedMsaPath', 'unpairedMsaPath', 'templatesPath'] as const).map(key => <div key={key}><Field label={`Entity ${entity + 1} ${key}`} value={component[key]} multiline={key === 'pairedMsa' || key === 'unpairedMsa'} onChange={value => change({ [key]: value })} /><button type="button" onClick={() => change({ [key]: undefined })}>Omit {key}</button></div>)}
                        {component.type !== 'rna' && <><Field label={`Entity ${entity + 1} legacy MSA directory`} value={component.msa?.precomputed_msa_dir} onChange={value => change({ msa: { ...component.msa, precomputed_msa_dir: String(value) } })} /><button type="button" onClick={() => change({ msa: undefined })}>Omit legacy MSA directory</button></>}
                        <p className="text-xs">templatesPath takes a managed HHR/A3M file; empty inline MSA is explicit.</p>
                    </>}
                    {(component.type === 'ligand' || component.type === 'ion') && <>
                        {(component.type === 'ion' ? ['ccd', 'ion', 'element'] as const : ['ccd', 'smiles', 'ligand_file'] as const).map(key => {
                            const value = component[key];
                            // The shared roster also retains ESMFold2 CCD lists. Protenix
                            // takes a scalar; never implicitly join or select a list entry.
                            return <div key={key}>
                                {Array.isArray(value) && <div>
                                    <p>Retained ordered CCD list ({value.length} entries). Edit the list in ESMFold2 controls, or explicitly replace it with a Protenix scalar below. Unchanged lists remain retained.</p>
                                    <ol aria-label={`Entity ${entity + 1} retained CCD list`}>{value.map((ccd, index) => <li key={index}>{ccd}</li>)}</ol>
                                </div>}
                                <Field label={`Entity ${entity + 1} ${key}`} value={Array.isArray(value) ? undefined : value} onChange={next => change(component.type === 'ligand' ? { ccd: undefined, smiles: undefined, ligand_file: undefined, [key]: next || undefined } : { [key]: next || undefined })} />
                            </div>;
                        })}
                        {component.type === 'ligand' && <label>Upload managed ligand conformer<input aria-label={`Entity ${entity + 1} ligand upload`} type="file" accept=".mol,.mol2,.sdf,.pdb" onChange={async e => {
                            const file = e.target.files?.[0]; if (!file) return;
                            try { const response = await uploadFile('inputs/structure_prediction', file); change({ ccd: undefined, smiles: undefined, ligand_file: response.data.path }); setFileError(''); }
                            catch (error) { setFileError(error instanceof Error ? error.message : 'Ligand upload failed'); }
                        }} /></label>}
                    </>}
                </details>
            </details>;
        })}
        {fileError && <p role="alert">{fileError}</p>}
        <h4>Covalent bonds</h4>
        {(bonds ?? []).map((bond, index) => <div key={index} className="grid grid-cols-4 gap-2">
            {(['left', 'right'] as const).flatMap((side, sideIndex) => (['entity', 'position', 'atom', 'copy'] as const).map(part => {
                const canonical = `${side}_${part}` as keyof ProtenixBond;
                const legacy = `${part}${sideIndex + 1}` as keyof ProtenixBond;
                const key = canonical in bond || !(legacy in bond) ? canonical : legacy;
                return <Field key={canonical} label={`Bond ${index + 1} ${side} ${part}`} value={bond[key]} numeric={part !== 'atom'} onChange={value => onBondsChange(bonds!.map((item, i) => i === index ? { ...item, [key]: value } : item))} />;
            }))}
            <button type="button" onClick={() => onBondsChange(bonds!.filter((_, i) => i !== index))}>Remove bond {index + 1}</button>
        </div>)}
        <button type="button" onClick={() => onBondsChange([...bonds ?? [], {}])}>Add covalent bond</button>
        <details><summary>Native contact and pocket constraints</summary>
            {(constraint?.contact ?? []).map((contact, index) => <div key={index} className="grid grid-cols-4 gap-2">
                {(['entity1', 'copy1', 'position1', 'atom1', 'entity2', 'copy2', 'position2', 'atom2', 'min_distance', 'max_distance'] as const).map(key => <Field key={key} label={`Contact ${index + 1} ${key}`} value={contact[key]} numeric={!key.startsWith('atom')} step={key.endsWith('distance') ? 'any' : 1} onChange={value => onConstraintChange({ ...constraint, contact: constraint!.contact!.map((item, i) => i === index ? { ...item, [key]: value } : item) })} />)}
                <button type="button" onClick={() => onConstraintChange({ ...constraint, contact: constraint!.contact!.filter((_, i) => i !== index) })}>Remove contact {index + 1}</button>
            </div>)}
            <button type="button" onClick={() => onConstraintChange({ ...constraint, contact: [...constraint?.contact ?? [], {}] })}>Add contact</button>
            {constraint?.pocket ? <div>
                {(['entity', 'copy'] as const).map(key => <Field key={key} label={`Pocket binder ${key}`} numeric value={constraint.pocket!.binder_chain[key]} onChange={value => onConstraintChange({ ...constraint, pocket: { ...constraint.pocket!, binder_chain: { ...constraint.pocket!.binder_chain, [key]: value } } })} />)}
                <Field label="Pocket max distance" numeric step="any" value={constraint.pocket.max_distance} onChange={value => onConstraintChange({ ...constraint, pocket: { ...constraint.pocket!, max_distance: value as number } })} />
                {constraint.pocket.contact_residues.map((residue, index) => <div key={index}>
                    {(['entity', 'copy', 'position'] as const).map(key => <Field key={key} label={`Pocket residue ${index + 1} ${key}`} numeric value={residue[key]} onChange={value => onConstraintChange({ ...constraint, pocket: { ...constraint.pocket!, contact_residues: constraint.pocket!.contact_residues.map((item, i) => i === index ? { ...item, [key]: value } : item) } })} />)}
                    <button type="button" onClick={() => onConstraintChange({ ...constraint, pocket: { ...constraint.pocket!, contact_residues: constraint.pocket!.contact_residues.filter((_, i) => i !== index) } })}>Remove pocket residue {index + 1}</button>
                </div>)}
                <button type="button" onClick={() => onConstraintChange({ ...constraint, pocket: { ...constraint.pocket!, contact_residues: [...constraint.pocket!.contact_residues, {}] } })}>Add pocket residue</button>
                <button type="button" onClick={() => onConstraintChange({ ...constraint, pocket: undefined })}>Remove pocket</button>
            </div> : <button type="button" onClick={() => onConstraintChange({ ...constraint, pocket: { binder_chain: {}, contact_residues: [] } })}>Add pocket</button>}
        </details>
    </section>;
}
