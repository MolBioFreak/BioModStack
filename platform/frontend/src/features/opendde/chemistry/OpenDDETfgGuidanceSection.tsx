import type {
    OpenDDESettings,
    OpenDDETfgConstraint,
    OpenDDETfgParatope,
} from '../chemistryModel/types';
import {
    formatTfgParatopeWindows,
    parseTfgParatopeWindows,
} from '../chemistryModel/hydrationAndSerializers';
import {
    addButtonClass,
    checkboxClass,
    checkboxLabelClass,
    detailsClass,
    fieldsetClass,
    hintClass,
    inputClass,
    labelClass,
    legendClass,
    removeButtonClass,
    summaryClass,
} from './styles';

interface OpenDDETfgGuidanceSectionProps {
    settings: OpenDDESettings;
    onSettingsChange: (next: OpenDDESettings) => void;
    componentCount: number;
    tfgConstraint?: OpenDDETfgConstraint;
    onTfgConstraintChange: (next: OpenDDETfgConstraint | undefined) => void;
    disabled?: boolean;
}

export function OpenDDETfgGuidanceSection({
    settings,
    onSettingsChange,
    componentCount,
    tfgConstraint,
    onTfgConstraintChange,
    disabled = false,
}: OpenDDETfgGuidanceSectionProps) {
    const updateSettings = (patch: Partial<OpenDDESettings>) => {
        onSettingsChange({ ...settings, ...patch });
    };

    const tfgContacts = tfgConstraint?.contact ?? [];
    const tfgEpitope = tfgConstraint?.epitope;
    const tfgMovableChains = tfgConstraint?.movable_chains ?? [];
    const paratopeMode: 'all' | 'cdr' | 'windows' =
        !tfgEpitope?.paratope || tfgEpitope.paratope === 'all'
            ? 'all'
            : tfgEpitope.paratope === 'cdr'
                ? 'cdr'
                : 'windows';

    const updateTfg = (patch: Partial<OpenDDETfgConstraint>) => {
        const next: OpenDDETfgConstraint = { ...tfgConstraint, ...patch };
        const hasContent = Boolean(
            (next.movable_chains && next.movable_chains.length > 0)
            || (next.contact && next.contact.length > 0)
            || next.epitope,
        );
        onTfgConstraintChange(hasContent ? next : undefined);
    };

    return (
        <details className={detailsClass} data-opendde-section="tfg-guidance">
            <summary className={summaryClass}>
                TFG Constraint Guidance ({settings.opendde_use_tfg_guidance ? 'enabled' : 'disabled'} · movable_chains, contact, epitope)
            </summary>
            <p className={hintClass}>
                Training-Free Guidance steers coordinates during diffusion (--use_tfg_guidance). Tuned TFG recommends BF16 with TF32 disabled.
            </p>
            <div className="space-y-3">
                <label className={checkboxLabelClass}>
                    <input
                        aria-label="OpenDDE enable TFG guidance"
                        type="checkbox"
                        className={checkboxClass}
                        checked={settings.opendde_use_tfg_guidance}
                        disabled={disabled}
                        onChange={(e) => updateSettings({ opendde_use_tfg_guidance: e.target.checked })}
                    />
                    <span>Enable TFG guidance (--use_tfg_guidance)</span>
                </label>

                <label className={labelClass}>
                    Movable Chains (comma-separated chain IDs, e.g. H, L)
                    <input
                        aria-label="OpenDDE TFG movable chains"
                        type="text"
                        placeholder="H, L"
                        className={inputClass}
                        value={tfgMovableChains.join(', ')}
                        disabled={disabled}
                        onChange={(e) => {
                            const chains = e.target.value
                                .split(',')
                                .map((token) => token.trim())
                                .filter(Boolean);
                            updateTfg({ movable_chains: chains.length > 0 ? chains : undefined });
                        }}
                    />
                </label>

                <div className="space-y-2">
                    <h4 className="text-xs font-semibold text-slate-200">TFG Rigid Overrides (--tfg_rigid KEY=VALUE)</h4>
                    {settings.opendde_tfg_rigid.map((entry, index) => (
                        <div key={index} className="flex flex-wrap items-center gap-2">
                            <input
                                aria-label={`OpenDDE TFG rigid override ${index + 1}`}
                                type="text"
                                placeholder="contact=off"
                                className={`${inputClass} max-w-sm`}
                                value={entry}
                                disabled={disabled}
                                onChange={(e) =>
                                    updateSettings({
                                        opendde_tfg_rigid: settings.opendde_tfg_rigid.map((item, i) =>
                                            i === index ? e.target.value : item,
                                        ),
                                    })
                                }
                            />
                            <button
                                type="button"
                                className={removeButtonClass}
                                disabled={disabled}
                                onClick={() =>
                                    updateSettings({
                                        opendde_tfg_rigid: settings.opendde_tfg_rigid.filter((_, i) => i !== index),
                                    })
                                }
                            >
                                Remove TFG rigid override {index + 1}
                            </button>
                        </div>
                    ))}
                    <button
                        type="button"
                        className={addButtonClass}
                        disabled={disabled}
                        onClick={() => updateSettings({ opendde_tfg_rigid: [...settings.opendde_tfg_rigid, ''] })}
                    >
                        Add TFG rigid override
                    </button>
                </div>

                <div className="space-y-2 pt-2 border-t border-slate-800">
                    <h4 className="text-xs font-semibold text-slate-200">TFG Contact Restraints</h4>
                    {tfgContacts.map((contact, index) => (
                        <fieldset key={index} className={fieldsetClass}>
                            <legend className={legendClass}>TFG contact {index + 1}</legend>
                            <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
                                {([
                                    'entity1', 'copy1', 'position1', 'atom1',
                                    'entity2', 'copy2', 'position2', 'atom2',
                                    'min_distance', 'max_distance',
                                ] as const).map((field) => {
                                    const isAtom = field.startsWith('atom');
                                    const isDistance = field.endsWith('distance');
                                    return (
                                        <label key={field} className={labelClass}>
                                            {field}
                                            <input
                                                aria-label={`OpenDDE TFG contact ${index + 1} ${field}`}
                                                type={isAtom ? 'text' : 'number'}
                                                step={isDistance ? 'any' : 1}
                                                min={isAtom ? undefined : isDistance ? 0 : 1}
                                                className={inputClass}
                                                value={contact[field] ?? ''}
                                                disabled={disabled}
                                                onChange={(e) => {
                                                    const raw = e.target.value;
                                                    const nextVal = isAtom
                                                        ? (raw || undefined)
                                                        : (raw === '' ? undefined : Number(raw));
                                                    updateTfg({
                                                        contact: tfgContacts.map((item, i) =>
                                                            i === index ? { ...item, [field]: nextVal } : item,
                                                        ),
                                                    });
                                                }}
                                            />
                                        </label>
                                    );
                                })}
                            </div>
                            <button
                                type="button"
                                className={removeButtonClass}
                                disabled={disabled}
                                onClick={() => {
                                    const nextContacts = tfgContacts.filter((_, i) => i !== index);
                                    updateTfg({ contact: nextContacts.length > 0 ? nextContacts : undefined });
                                }}
                            >
                                Remove TFG contact {index + 1}
                            </button>
                        </fieldset>
                    ))}
                    <button
                        type="button"
                        className={addButtonClass}
                        disabled={disabled}
                        onClick={() =>
                            updateTfg({
                                contact: [
                                    ...tfgContacts,
                                    {
                                        entity1: 1,
                                        copy1: 1,
                                        position1: 1,
                                        atom1: 'CA',
                                        entity2: Math.min(2, Math.max(1, componentCount)),
                                        copy2: 1,
                                        position2: 1,
                                        atom2: 'CA',
                                        min_distance: 3.5,
                                        max_distance: 8.0,
                                    },
                                ],
                            })
                        }
                    >
                        Add TFG contact
                    </button>
                </div>

                <div className="space-y-2 pt-2 border-t border-slate-800">
                    <h4 className="text-xs font-semibold text-slate-200">TFG Epitope Guidance</h4>
                    {tfgEpitope ? (
                        <fieldset className={fieldsetClass}>
                            <legend className={legendClass}>TFG epitope specification</legend>
                            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                                <label className={labelClass}>
                                    Paratope Selection
                                    <select
                                        aria-label="OpenDDE TFG epitope paratope mode"
                                        className={inputClass}
                                        value={paratopeMode}
                                        disabled={disabled}
                                        onChange={(e) => {
                                            const mode = e.target.value as 'all' | 'cdr' | 'windows';
                                            const nextParatope: OpenDDETfgParatope =
                                                mode === 'windows'
                                                    ? { windows: typeof tfgEpitope.paratope === 'object' ? tfgEpitope.paratope.windows : {} }
                                                    : mode;
                                            updateTfg({ epitope: { ...tfgEpitope, paratope: nextParatope } });
                                        }}
                                    >
                                        <option value="all">All movable chain residues</option>
                                        <option value="cdr">CDR windows (24–40, 50–66, 88–115)</option>
                                        <option value="windows">Custom chain windows</option>
                                    </select>
                                </label>
                                <label className={labelClass}>
                                    Min Fraction (0–1)
                                    <input
                                        aria-label="OpenDDE TFG epitope min fraction"
                                        type="number"
                                        min={0}
                                        max={1}
                                        step={0.05}
                                        className={inputClass}
                                        value={tfgEpitope.min_fraction ?? ''}
                                        disabled={disabled}
                                        onChange={(e) =>
                                            updateTfg({
                                                epitope: {
                                                    ...tfgEpitope,
                                                    min_fraction: e.target.value === '' ? undefined : Number(e.target.value),
                                                },
                                            })
                                        }
                                    />
                                </label>
                                {paratopeMode === 'windows' && (
                                    <label className={labelClass}>
                                        Paratope Windows (e.g. H:95-108, L:89-97)
                                        <input
                                            aria-label="OpenDDE TFG paratope windows"
                                            type="text"
                                            placeholder="H:95-108, L:89-97"
                                            className={inputClass}
                                            value={typeof tfgEpitope.paratope === 'object' ? formatTfgParatopeWindows(tfgEpitope.paratope.windows) : ''}
                                            disabled={disabled}
                                            onChange={(e) =>
                                                updateTfg({
                                                    epitope: {
                                                        ...tfgEpitope,
                                                        paratope: { windows: parseTfgParatopeWindows(e.target.value) },
                                                    },
                                                })
                                            }
                                        />
                                    </label>
                                )}
                            </div>
                            <div className="space-y-2">
                                {tfgEpitope.residues.map((res, index) => (
                                    <div key={index} className="grid grid-cols-2 gap-2 sm:grid-cols-5 items-end">
                                        <label className={labelClass}>
                                            Entity
                                            <input
                                                aria-label={`OpenDDE TFG epitope residue ${index + 1} entity`}
                                                type="number"
                                                min={1}
                                                className={inputClass}
                                                value={res.entity ?? ''}
                                                disabled={disabled}
                                                onChange={(e) =>
                                                    updateTfg({
                                                        epitope: {
                                                            ...tfgEpitope,
                                                            residues: tfgEpitope.residues.map((item, i) =>
                                                                i === index ? { ...item, entity: e.target.value === '' ? undefined : Number(e.target.value) } : item,
                                                            ),
                                                        },
                                                    })
                                                }
                                            />
                                        </label>
                                        <label className={labelClass}>
                                            Copy
                                            <input
                                                aria-label={`OpenDDE TFG epitope residue ${index + 1} copy`}
                                                type="number"
                                                min={1}
                                                className={inputClass}
                                                value={res.copy ?? ''}
                                                disabled={disabled}
                                                onChange={(e) =>
                                                    updateTfg({
                                                        epitope: {
                                                            ...tfgEpitope,
                                                            residues: tfgEpitope.residues.map((item, i) =>
                                                                i === index ? { ...item, copy: e.target.value === '' ? undefined : Number(e.target.value) } : item,
                                                            ),
                                                        },
                                                    })
                                                }
                                            />
                                        </label>
                                        <label className={labelClass}>
                                            Position
                                            <input
                                                aria-label={`OpenDDE TFG epitope residue ${index + 1} position`}
                                                type="number"
                                                min={1}
                                                className={inputClass}
                                                value={res.position ?? ''}
                                                disabled={disabled}
                                                onChange={(e) =>
                                                    updateTfg({
                                                        epitope: {
                                                            ...tfgEpitope,
                                                            residues: tfgEpitope.residues.map((item, i) =>
                                                                i === index ? { ...item, position: e.target.value === '' ? undefined : Number(e.target.value) } : item,
                                                            ),
                                                        },
                                                    })
                                                }
                                            />
                                        </label>
                                        <label className={labelClass}>
                                            Residue (optional)
                                            <input
                                                aria-label={`OpenDDE TFG epitope residue ${index + 1} residue`}
                                                type="text"
                                                maxLength={3}
                                                placeholder="P"
                                                className={inputClass}
                                                value={res.residue ?? ''}
                                                disabled={disabled}
                                                onChange={(e) =>
                                                    updateTfg({
                                                        epitope: {
                                                            ...tfgEpitope,
                                                            residues: tfgEpitope.residues.map((item, i) =>
                                                                i === index ? { ...item, residue: e.target.value || undefined } : item,
                                                            ),
                                                        },
                                                    })
                                                }
                                            />
                                        </label>
                                        <div>
                                            <button
                                                type="button"
                                                className={removeButtonClass}
                                                disabled={disabled}
                                                onClick={() =>
                                                    updateTfg({
                                                        epitope: {
                                                            ...tfgEpitope,
                                                            residues: tfgEpitope.residues.filter((_, i) => i !== index),
                                                        },
                                                    })
                                                }
                                            >
                                                Remove epitope residue {index + 1}
                                            </button>
                                        </div>
                                    </div>
                                ))}
                            </div>
                            <div className="flex flex-wrap gap-2">
                                <button
                                    type="button"
                                    className={addButtonClass}
                                    disabled={disabled}
                                    onClick={() =>
                                        updateTfg({
                                            epitope: {
                                                ...tfgEpitope,
                                                residues: [...tfgEpitope.residues, { entity: 1, copy: 1, position: 1 }],
                                            },
                                        })
                                    }
                                >
                                    Add TFG epitope residue
                                </button>
                                <button
                                    type="button"
                                    className={removeButtonClass}
                                    disabled={disabled}
                                    onClick={() => updateTfg({ epitope: undefined })}
                                >
                                    Remove TFG epitope
                                </button>
                            </div>
                        </fieldset>
                    ) : (
                        <button
                            type="button"
                            className={addButtonClass}
                            disabled={disabled}
                            onClick={() =>
                                updateTfg({
                                    epitope: {
                                        residues: [{ entity: 1, copy: 1, position: 1 }],
                                        paratope: 'cdr',
                                        min_fraction: 0.5,
                                    },
                                })
                            }
                        >
                            Add TFG epitope
                        </button>
                    )}
                </div>
            </div>
        </details>
    );
}
