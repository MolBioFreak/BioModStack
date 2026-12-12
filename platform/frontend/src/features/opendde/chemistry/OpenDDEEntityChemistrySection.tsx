import { useState } from 'react';
import { FileBrowser } from '../../../components/FileBrowser';
import { uploadFile } from '../../../lib/api';
import { formatBmsBlobRefSummary, isBmsBlobRef } from '../../../lib/blobRefs';
import {
    openddeEntityKey,
    type OpenDDEBond,
    type OpenDDEComponent,
} from '../chemistryModel/types';
import {
    addButtonClass,
    detailsClass,
    fieldsetClass,
    hintClass,
    inputClass,
    labelClass,
    legendClass,
    removeButtonClass,
    summaryClass,
} from './styles';

interface OpenDDEEntityChemistrySectionProps {
    components: OpenDDEComponent[];
    onComponentChange: (key: string, patch: Partial<OpenDDEComponent>) => void;
    bonds?: OpenDDEBond[];
    onBondsChange: (bonds: OpenDDEBond[]) => void;
    disabled?: boolean;
}

export function OpenDDEEntityChemistrySection({
    components,
    onComponentChange,
    bonds,
    onBondsChange,
    disabled = false,
}: OpenDDEEntityChemistrySectionProps) {
    const [fileError, setFileError] = useState('');
    const [browsingAux, setBrowsingAux] = useState<{ key: string; field: 'pairedMsaPath' | 'unpairedMsaPath' | 'templatesPath'; accept: string; title: string } | null>(null);

    return (
        <details className={detailsClass} data-opendde-section="chemistry">
            <summary className={summaryClass}>
                OpenDDE Entity Chemistry &amp; Covalent Bonds ({components.length} {components.length === 1 ? 'entity' : 'entities'}{bonds?.length ? ` · ${bonds.length} ${bonds.length === 1 ? 'bond' : 'bonds'}` : ''})
            </summary>
            <p className={hintClass}>
                1-based entity order and residue positions. Supports proteinChain + PTMs, dnaSequence/rnaSequence + CCD modifications, ligand (SMILES/CCD/file), ion, and covalent_bonds.
            </p>
            {components.map((component, entity) => {
                const key = openddeEntityKey(component);
                const change = (patch: Partial<OpenDDEComponent>) => onComponentChange(key, patch);
                const nucleic = component.type === 'dna' || component.type === 'rna';
                const polymer = nucleic || component.type === 'protein' || component.type === 'peptide';
                return (
                    <fieldset key={`${key}:${entity}`} className={fieldsetClass}>
                        <legend className={legendClass}>
                            OpenDDE entity {entity + 1}: {component.id} ({component.type})
                        </legend>
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-4 items-end">
                            <label className={labelClass}>
                                Entity ID
                                <input
                                    aria-label={`OpenDDE entity ${entity + 1} ID`}
                                    className={inputClass}
                                    value={component.id}
                                    disabled={disabled}
                                    onChange={(e) => change({ id: e.target.value })}
                                />
                            </label>
                            <label className={labelClass}>
                                Name
                                <input
                                    aria-label={`OpenDDE entity ${entity + 1} name`}
                                    className={inputClass}
                                    value={component.name ?? ''}
                                    disabled={disabled}
                                    onChange={(e) => change({ name: e.target.value })}
                                />
                            </label>
                            <label className={labelClass}>
                                Copies
                                <input
                                    aria-label={`OpenDDE entity ${entity + 1} count`}
                                    type="number"
                                    min={1}
                                    className={inputClass}
                                    value={component.count ?? ''}
                                    disabled={disabled}
                                    onChange={(e) => change({ count: e.target.value === '' ? undefined : Number(e.target.value) })}
                                />
                            </label>
                            <label className={labelClass}>
                                Copy IDs (comma separated)
                                <input
                                    aria-label={`OpenDDE entity ${entity + 1} copy IDs`}
                                    className={inputClass}
                                    value={component.copy_ids?.join(',') ?? ''}
                                    disabled={disabled}
                                    onChange={(e) => change({ copy_ids: e.target.value === '' ? undefined : e.target.value.split(',').map((id) => id.trim()) })}
                                />
                            </label>
                        </div>
                        {polymer && (
                            <div className="space-y-2">
                                <label className={labelClass}>
                                    Sequence
                                    <textarea
                                        aria-label={`OpenDDE entity ${entity + 1} sequence`}
                                        rows={2}
                                        className={`${inputClass} font-mono`}
                                        value={component.sequence ?? ''}
                                        disabled={disabled}
                                        onChange={(e) => change({ sequence: e.target.value })}
                                    />
                                </label>
                                {(component.modifications ?? []).map((modification, index) => {
                                    if ('position' in modification) {
                                        return (
                                            <p key={index} className={hintClass}>
                                                Retained Boltz modification; edit in Boltz native controls.
                                            </p>
                                        );
                                    }
                                    const positionKey = nucleic ? 'basePosition' : 'ptmPosition';
                                    const typeKey = nucleic ? 'modificationType' : 'ptmType';
                                    const row = modification as unknown as Record<string, string | number>;
                                    const updateMod = (field: string, value: string | number | undefined) =>
                                        change({
                                            modifications: component.modifications!.map((item, i) =>
                                                i === index ? { ...item, [field]: value } : item,
                                            ),
                                        });
                                    return (
                                        <div key={index} className="grid grid-cols-1 gap-2 sm:grid-cols-3 items-end">
                                            <label className={labelClass}>
                                                Modification {index + 1} position
                                                <input
                                                    aria-label={`OpenDDE entity ${entity + 1} modification ${index + 1} position`}
                                                    type="number"
                                                    min={1}
                                                    className={inputClass}
                                                    value={row[positionKey] ?? ''}
                                                    disabled={disabled}
                                                    onChange={(e) => updateMod(positionKey, e.target.value === '' ? undefined : Number(e.target.value))}
                                                />
                                            </label>
                                            <label className={labelClass}>
                                                Modification {index + 1} CCD
                                                <input
                                                    aria-label={`OpenDDE entity ${entity + 1} modification ${index + 1} CCD`}
                                                    className={inputClass}
                                                    value={row[typeKey] ?? ''}
                                                    disabled={disabled}
                                                    onChange={(e) => updateMod(typeKey, e.target.value)}
                                                />
                                            </label>
                                            <div>
                                                <button
                                                    type="button"
                                                    className={removeButtonClass}
                                                    disabled={disabled}
                                                    onClick={() => change({ modifications: component.modifications!.filter((_, i) => i !== index) })}
                                                >
                                                    Remove modification {index + 1}
                                                </button>
                                            </div>
                                        </div>
                                    );
                                })}
                                <button
                                    type="button"
                                    className={addButtonClass}
                                    disabled={disabled}
                                    onClick={() =>
                                        change({
                                            modifications: [
                                                ...(component.modifications ?? []),
                                                nucleic
                                                    ? { basePosition: 1, modificationType: 'CCD_' }
                                                    : { ptmPosition: 1, ptmType: 'CCD_' },
                                            ],
                                        })
                                    }
                                >
                                    Add OpenDDE modification to entity {entity + 1}
                                </button>
                            </div>
                        )}
                        {(component.type === 'protein' || component.type === 'peptide' || component.type === 'rna') && (
                            <details className="rounded-lg border border-slate-800 bg-slate-900/40 p-2.5 space-y-2">
                                <summary className="cursor-pointer text-xs font-medium text-slate-300">
                                    Per-chain alignment &amp; template inputs
                                </summary>
                                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                                    {(component.type === 'rna'
                                        ? (['unpairedMsa', 'unpairedMsaPath'] as const)
                                        : (['pairedMsa', 'unpairedMsa', 'pairedMsaPath', 'unpairedMsaPath', 'templatesPath'] as const)
                                    ).map((field) => (
                                        <div key={field} className="space-y-1">
                                            <label className={labelClass}>
                                                {field === 'templatesPath' ? 'templatesPath (.hhr / .a3m)' : field}
                                                {isBmsBlobRef(component[field]) ? (
                                                    <div className="flex items-center justify-between gap-2 rounded border border-slate-700 bg-slate-900/70 px-2 py-1 text-xs text-slate-300">
                                                        <span className="truncate">{formatBmsBlobRefSummary(component[field])}</span>
                                                        <button
                                                            type="button"
                                                            className="shrink-0 text-cyan-300 hover:underline"
                                                            disabled={disabled}
                                                            onClick={() => change({ [field]: undefined })}
                                                        >
                                                            Clear
                                                        </button>
                                                    </div>
                                                ) : field === 'pairedMsa' || field === 'unpairedMsa' ? (
                                                    <textarea
                                                        aria-label={`OpenDDE entity ${entity + 1} ${field}`}
                                                        rows={2}
                                                        className={`${inputClass} font-mono`}
                                                        value={typeof component[field] === 'string' ? component[field] : ''}
                                                        disabled={disabled}
                                                        onChange={(e) => change({ [field]: e.target.value })}
                                                    />
                                                ) : (
                                                    <div className="flex gap-1.5">
                                                        <input
                                                            aria-label={`OpenDDE entity ${entity + 1} ${field}`}
                                                            className={inputClass}
                                                            value={typeof component[field] === 'string' ? component[field] : ''}
                                                            disabled={disabled}
                                                            onChange={(e) => change({ [field]: e.target.value || undefined })}
                                                        />
                                                        <button
                                                            type="button"
                                                            aria-label={`Browse OpenDDE entity ${entity + 1} ${field}`}
                                                            className={addButtonClass}
                                                            disabled={disabled}
                                                            onClick={() => setBrowsingAux({
                                                                key,
                                                                field,
                                                                accept: field === 'templatesPath' ? '.hhr,.a3m,.a3m.gz' : '.a3m,.a3m.gz',
                                                                title: field === 'templatesPath' ? 'Select template file (.hhr / .a3m)' : `Select ${field} (.a3m)`,
                                                            })}
                                                        >
                                                            Browse
                                                        </button>
                                                    </div>
                                                )}
                                            </label>
                                            <button
                                                type="button"
                                                className="text-[11px] text-slate-400 hover:text-slate-200"
                                                disabled={disabled}
                                                onClick={() => change({ [field]: undefined })}
                                            >
                                                Omit {field}
                                            </button>
                                        </div>
                                    ))}
                                </div>
                            </details>
                        )}
                        {(component.type === 'ligand' || component.type === 'ion') && (
                            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                                {(component.type === 'ion'
                                    ? (['ion', 'ccd', 'element'] as const)
                                    : (['smiles', 'ccd', 'ligand_file'] as const)
                                ).map((field) => {
                                    const value = component[field];
                                    return (
                                        <label key={field} className={labelClass}>
                                            {field}
                                            <input
                                                aria-label={`OpenDDE entity ${entity + 1} ${field}`}
                                                className={inputClass}
                                                value={Array.isArray(value) ? value.join(',') : (value ?? '')}
                                                disabled={disabled}
                                                onChange={(e) => {
                                                    const raw = e.target.value;
                                                    if (component.type === 'ligand') {
                                                        const parsed = field === 'ccd' && raw.includes(',')
                                                            ? raw.split(',').map((token) => token.trim()).filter(Boolean)
                                                            : raw || undefined;
                                                        change({ ccd: undefined, smiles: undefined, ligand_file: undefined, [field]: parsed });
                                                    } else {
                                                        change({ [field]: raw || undefined });
                                                    }
                                                }}
                                            />
                                        </label>
                                    );
                                })}
                                {component.type === 'ligand' && (
                                    <label className={`${labelClass} sm:col-span-3`}>
                                        Upload managed ligand conformer
                                        <input
                                            aria-label={`OpenDDE entity ${entity + 1} ligand upload`}
                                            type="file"
                                            accept=".mol,.mol2,.sdf,.pdb"
                                            disabled={disabled}
                                            onChange={async (e) => {
                                                const file = e.target.files?.[0];
                                                if (!file) return;
                                                try {
                                                    const response = await uploadFile('inputs/structure_prediction', file);
                                                    change({ ccd: undefined, smiles: undefined, ligand_file: response.data.path });
                                                    setFileError('');
                                                } catch (error) {
                                                    setFileError(error instanceof Error ? error.message : 'Ligand upload failed');
                                                }
                                            }}
                                        />
                                    </label>
                                )}
                            </div>
                        )}
                    </fieldset>
                );
            })}
            {fileError && <p role="alert" className="text-xs text-red-300">{fileError}</p>}

            <div className="space-y-2 pt-2 border-t border-slate-800">
                <h4 className="text-xs font-semibold text-slate-200">Covalent Bonds (1-based entity / copy / position / atom)</h4>
                {(bonds ?? []).map((bond, index) => (
                    <fieldset key={index} className={fieldsetClass}>
                        <legend className={legendClass}>Covalent bond {index + 1}</legend>
                        <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
                            {(['left', 'right'] as const).flatMap((side, sideIndex) =>
                                (['entity', 'copy', 'position', 'atom'] as const).map((part) => {
                                    const canonical = `${side}_${part}` as keyof OpenDDEBond;
                                    const legacy = `${part}${sideIndex + 1}` as keyof OpenDDEBond;
                                    const fieldKey = canonical in bond || !(legacy in bond) ? canonical : legacy;
                                    const isNumeric = part !== 'atom';
                                    return (
                                        <label key={canonical} className={labelClass}>
                                            {side} {part}
                                            <input
                                                aria-label={`OpenDDE bond ${index + 1} ${side} ${part}`}
                                                type={isNumeric ? 'number' : 'text'}
                                                min={isNumeric ? 1 : undefined}
                                                className={inputClass}
                                                value={bond[fieldKey] ?? ''}
                                                disabled={disabled}
                                                onChange={(e) =>
                                                    onBondsChange(
                                                        bonds!.map((item, i) =>
                                                            i === index
                                                                ? {
                                                                    ...item,
                                                                    [fieldKey]: isNumeric
                                                                        ? (e.target.value === '' ? undefined : Number(e.target.value))
                                                                        : e.target.value,
                                                                }
                                                                : item,
                                                        ),
                                                    )
                                                }
                                            />
                                        </label>
                                    );
                                }),
                            )}
                        </div>
                        <button
                            type="button"
                            className={removeButtonClass}
                            disabled={disabled}
                            onClick={() => onBondsChange(bonds!.filter((_, i) => i !== index))}
                        >
                            Remove OpenDDE bond {index + 1}
                        </button>
                    </fieldset>
                ))}
                <button
                    type="button"
                    className={addButtonClass}
                    disabled={disabled}
                    onClick={() => onBondsChange([...(bonds ?? []), { left_entity: 1, right_entity: Math.min(2, Math.max(1, components.length)) }])}
                >
                    Add OpenDDE covalent bond
                </button>
            </div>
            {browsingAux && (
                <FileBrowser
                    title={browsingAux.title}
                    accept={browsingAux.accept}
                    onSelect={(selectedPath) => {
                        onComponentChange(browsingAux.key, { [browsingAux.field]: selectedPath });
                        setBrowsingAux(null);
                    }}
                    onCancel={() => setBrowsingAux(null)}
                />
            )}
        </details>
    );
}
