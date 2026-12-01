import { useQuery } from '@tanstack/react-query';
import { useState } from 'react';
import { fetchModelById, uploadFile } from '../lib/api';
import {
    OPENDDE_CHECKPOINT_LABELS,
    OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM,
    OPENDDE_V2_CHECKPOINTS,
    OPENDDE_WEIGHTS_LICENSE,
    formatPositionList,
    formatTfgParatopeWindows,
    openddeChemistryErrors,
    openddeEntityKey,
    openddeSettingsErrors,
    parsePositionList,
    parseTfgParatopeWindows,
    type OpenDDEBond,
    type OpenDDECheckpoint,
    type OpenDDEComponent,
    type OpenDDEDistanceConstraint,
    type OpenDDEDistanceSelector,
    type OpenDDEDtype,
    type OpenDDEKernelMode,
    type OpenDDEMsaBackend,
    type OpenDDENumericMode,
    type OpenDDEPairConstraint,
    type OpenDDESettings,
    type OpenDDESiteConstraint,
    type OpenDDETfgConstraint,
    type OpenDDETfgParatope,
    type OpenDDETriangleKernel,
} from './openddeChemistry';

const detailsClass = 'rounded-xl border border-slate-700 bg-slate-900/50 p-4 space-y-3';
const summaryClass = 'cursor-pointer select-none text-sm font-semibold text-slate-200 hover:text-white';
const hintClass = 'text-xs text-slate-400 leading-relaxed';
const fieldsetClass = 'space-y-3 rounded-lg border border-slate-700/70 bg-slate-950/40 p-3';
const legendClass = 'px-1.5 text-xs font-semibold text-slate-200';
const labelClass = 'flex flex-col gap-1 text-xs text-slate-300';
const checkboxLabelClass = 'inline-flex items-center gap-2 text-xs text-slate-200 cursor-pointer';
const inputClass = 'bg-slate-900 border border-slate-600 text-slate-100 rounded px-2.5 py-1.5 text-xs focus:border-indigo-500 focus:outline-none w-full';
const checkboxClass = 'h-3.5 w-3.5 rounded border-slate-600 bg-slate-900 text-indigo-500 focus:ring-indigo-500';
const addButtonClass = 'inline-flex items-center rounded-md border border-slate-600 bg-slate-800/80 px-2.5 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-700 hover:text-white transition-colors';
const removeButtonClass = 'inline-flex items-center rounded-md border border-red-500/30 bg-red-500/10 px-2 py-1 text-xs font-medium text-red-300 hover:bg-red-500/20 transition-colors';

export interface OpenDDERuntimeControlsProps {
    settings: OpenDDESettings;
    onSettingsChange: (next: OpenDDESettings) => void;
    disabled?: boolean;
    showTfgControls?: boolean;
}

export function OpenDDERuntimeControls({
    settings,
    onSettingsChange,
    disabled = false,
    showTfgControls = false,
}: OpenDDERuntimeControlsProps) {
    const updateSettings = (patch: Partial<OpenDDESettings>) => {
        onSettingsChange({ ...settings, ...patch });
    };

    return (
        <div className="space-y-4">
            <div className="grid grid-cols-1 gap-3 md:grid-cols-3">
                <label className={`${labelClass} md:col-span-2`}>
                    OpenDDE v2 Checkpoint
                    <select
                        aria-label="OpenDDE v2 checkpoint"
                        className={inputClass}
                        value={settings.opendde_checkpoint}
                        disabled={disabled}
                        onChange={(e) => updateSettings({ opendde_checkpoint: e.target.value as OpenDDECheckpoint })}
                    >
                        {OPENDDE_V2_CHECKPOINTS.map((ckpt) => (
                            <option key={ckpt} value={ckpt}>
                                {OPENDDE_CHECKPOINT_LABELS[ckpt]}
                            </option>
                        ))}
                    </select>
                </label>
                <label className={labelClass}>
                    Inference Precision
                    <select
                        aria-label="OpenDDE precision"
                        className={inputClass}
                        value={settings.opendde_dtype}
                        disabled={disabled}
                        onChange={(e) => updateSettings({ opendde_dtype: e.target.value as OpenDDEDtype })}
                    >
                        <option value="bf16">BF16 (default)</option>
                        <option value="fp32">FP32 (full precision)</option>
                    </select>
                </label>
            </div>

            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
                <label className={labelClass}>
                    Use MSA
                    <select
                        aria-label="OpenDDE Use MSA"
                        className={inputClass}
                        value={settings.opendde_use_msa ? 'true' : 'false'}
                        disabled={disabled}
                        onChange={(e) => updateSettings({ opendde_use_msa: e.target.value === 'true' })}
                    >
                        <option value="true">Yes</option>
                        <option value="false">No (sequence-only mode)</option>
                    </select>
                </label>
                <label className={labelClass}>
                    MSA Backend
                    <select
                        aria-label="OpenDDE MSA backend"
                        className={inputClass}
                        value={settings.opendde_msa_backend}
                        disabled={disabled}
                        onChange={(e) => updateSettings({ opendde_msa_backend: e.target.value as OpenDDEMsaBackend })}
                    >
                        <option value="auto">Auto (ColabFold API)</option>
                        <option value="colabfold_api">ColabFold API</option>
                        <option value="neurosnap_api">Neurosnap API</option>
                        <option value="none">None (sequence-only)</option>
                    </select>
                </label>
                <label className={labelClass}>
                    Random Seeds
                    <input
                        aria-label="OpenDDE seeds"
                        type="text"
                        placeholder="101,202"
                        className={inputClass}
                        value={settings.opendde_seeds}
                        disabled={disabled}
                        onChange={(e) => updateSettings({ opendde_seeds: e.target.value })}
                    />
                </label>
                <label className={labelClass}>
                    Samples / Seed
                    <input
                        aria-label="OpenDDE samples per seed"
                        type="number"
                        min={1}
                        max={32}
                        step={1}
                        className={inputClass}
                        value={Number.isFinite(settings.opendde_n_sample) ? settings.opendde_n_sample : ''}
                        disabled={disabled}
                        onChange={(e) => updateSettings({ opendde_n_sample: e.target.value === '' ? Number.NaN : Number(e.target.value) })}
                    />
                </label>
                <label className={labelClass}>
                    Diffusion Steps
                    <input
                        aria-label="OpenDDE diffusion steps"
                        type="number"
                        min={1}
                        max={1000}
                        step={1}
                        className={inputClass}
                        value={Number.isFinite(settings.opendde_n_step) ? settings.opendde_n_step : ''}
                        disabled={disabled}
                        onChange={(e) => updateSettings({ opendde_n_step: e.target.value === '' ? Number.NaN : Number(e.target.value) })}
                    />
                    <span className="text-[11px] text-slate-500">200 full quality · 25 fast</span>
                </label>
                <label className={labelClass}>
                    Recycling Cycles
                    <input
                        aria-label="OpenDDE recycling cycles"
                        type="number"
                        min={1}
                        max={20}
                        step={1}
                        className={inputClass}
                        value={Number.isFinite(settings.opendde_n_cycle) ? settings.opendde_n_cycle : ''}
                        disabled={disabled}
                        onChange={(e) => updateSettings({ opendde_n_cycle: e.target.value === '' ? Number.NaN : Number(e.target.value) })}
                    />
                </label>
                <div className="col-span-2 flex items-center pt-3">
                    <label className={checkboxLabelClass}>
                        <input
                            aria-label="OpenDDE emit atom confidence and PAE"
                            type="checkbox"
                            className={checkboxClass}
                            checked={settings.opendde_need_atom_confidence}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_need_atom_confidence: e.target.checked })}
                        />
                        <span>Emit atom confidence &amp; PAE (full_data_sample_*.json)</span>
                    </label>
                </div>
            </div>
            <p className={hintClass}>
                Protein MSAs run through BioModStack&apos;s controller-prepared Neurosnap or ColabFold API pipeline. Local MSA search, template search, and RNA MSA search are disabled.
            </p>

            <details className={detailsClass} data-opendde-section="runtime">
                <summary className={summaryClass}>
                    Kernel &amp; Runtime Controls (OpenDDE-Kernel: {settings.opendde_kernel_mode}, CP: {settings.opendde_cp_size})
                </summary>
                <p className={hintClass}>
                    Control OpenDDE-Kernel acceleration, multi-GPU context parallelism (torchrun), precision flags, and triangle backends.
                </p>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 md:grid-cols-3">
                    <label className={labelClass}>
                        OpenDDE-Kernel Mode
                        <select
                            aria-label="OpenDDE kernel mode"
                            className={inputClass}
                            value={settings.opendde_kernel_mode}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_kernel_mode: e.target.value as OpenDDEKernelMode })}
                        >
                            <option value="auto">Auto</option>
                            <option value="1">Enabled (1)</option>
                            <option value="0">Disabled (0 — PyTorch fallback)</option>
                        </select>
                    </label>
                    <label className={labelClass}>
                        Kernel Numeric Mode
                        <select
                            aria-label="OpenDDE numeric mode"
                            className={inputClass}
                            value={settings.opendde_numeric_mode}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_numeric_mode: e.target.value as OpenDDENumericMode })}
                        >
                            <option value="default">Default</option>
                            <option value="compat">Compat (tighter CP parity)</option>
                        </select>
                    </label>
                    <label className={labelClass}>
                        Context-Parallel GPUs (1–8)
                        <input
                            aria-label="OpenDDE context-parallel GPU count"
                            type="number"
                            min={1}
                            max={8}
                            step={1}
                            className={inputClass}
                            value={Number.isFinite(settings.opendde_cp_size) ? settings.opendde_cp_size : ''}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_cp_size: e.target.value === '' ? Number.NaN : Number(e.target.value) })}
                        />
                    </label>
                    <label className={labelClass}>
                        Triangle Attention Kernel
                        <select
                            aria-label="OpenDDE triangle attention kernel"
                            className={inputClass}
                            value={settings.opendde_triatt_kernel}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_triatt_kernel: e.target.value as OpenDDETriangleKernel })}
                        >
                            <option value="auto">Auto</option>
                            <option value="cuequivariance">cuEquivariance</option>
                            <option value="torch">PyTorch</option>
                        </select>
                    </label>
                    <label className={labelClass}>
                        Triangle Multiplication Kernel
                        <select
                            aria-label="OpenDDE triangle multiplication kernel"
                            className={inputClass}
                            value={settings.opendde_trimul_kernel}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_trimul_kernel: e.target.value as OpenDDETriangleKernel })}
                        >
                            <option value="auto">Auto</option>
                            <option value="cuequivariance">cuEquivariance</option>
                            <option value="torch">PyTorch</option>
                        </select>
                    </label>
                </div>
                <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 md:grid-cols-3 pt-1">
                    <label className={checkboxLabelClass}>
                        <input
                            aria-label="OpenDDE low-memory kernel mode"
                            type="checkbox"
                            className={checkboxClass}
                            checked={settings.opendde_low_memory}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_low_memory: e.target.checked })}
                        />
                        <span>Low-memory kernel mode</span>
                    </label>
                    <label className={checkboxLabelClass}>
                        <input
                            aria-label="OpenDDE enable diffusion cache"
                            type="checkbox"
                            className={checkboxClass}
                            checked={settings.opendde_enable_cache}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_enable_cache: e.target.checked })}
                        />
                        <span>Enable diffusion cache</span>
                    </label>
                    <label className={checkboxLabelClass}>
                        <input
                            aria-label="OpenDDE enable kernel fusion"
                            type="checkbox"
                            className={checkboxClass}
                            checked={settings.opendde_enable_fusion}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_enable_fusion: e.target.checked })}
                        />
                        <span>Enable kernel fusion</span>
                    </label>
                    <label className={checkboxLabelClass}>
                        <input
                            aria-label="OpenDDE enable TF32"
                            type="checkbox"
                            className={checkboxClass}
                            checked={settings.opendde_enable_tf32}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_enable_tf32: e.target.checked })}
                        />
                        <span>Enable TF32</span>
                    </label>
                    <label className={checkboxLabelClass}>
                        <input
                            aria-label="OpenDDE deterministic mode"
                            type="checkbox"
                            className={checkboxClass}
                            checked={settings.opendde_deterministic}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_deterministic: e.target.checked })}
                        />
                        <span>Deterministic mode</span>
                    </label>
                </div>
                {showTfgControls && (
                    <div className="space-y-2 pt-2 border-t border-slate-800">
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
                            TFG Rigid Overrides (comma-separated KEY=VALUE)
                            <input
                                aria-label="OpenDDE TFG rigid overrides"
                                type="text"
                                placeholder="contact=off, late_start=150"
                                className={inputClass}
                                value={settings.opendde_tfg_rigid.join(', ')}
                                disabled={disabled}
                                onChange={(e) =>
                                    updateSettings({
                                        opendde_tfg_rigid: e.target.value
                                            .split(',')
                                            .map((item) => item.trim())
                                            .filter(Boolean),
                                    })
                                }
                            />
                        </label>
                    </div>
                )}
            </details>
        </div>
    );
}

export interface OpenDDEChemistryControlsProps {
    settings: OpenDDESettings;
    onSettingsChange: (next: OpenDDESettings) => void;
    components: OpenDDEComponent[];
    onComponentChange: (key: string, patch: Partial<OpenDDEComponent>) => void;
    bonds?: OpenDDEBond[];
    onBondsChange: (bonds: OpenDDEBond[]) => void;
    distanceConstraint?: OpenDDEDistanceConstraint;
    onDistanceConstraintChange: (next: OpenDDEDistanceConstraint | undefined) => void;
    tfgConstraint?: OpenDDETfgConstraint;
    onTfgConstraintChange: (next: OpenDDETfgConstraint | undefined) => void;
    disabled?: boolean;
    hideRuntimeControls?: boolean;
    hideValidationAlerts?: boolean;
}

function DistanceSelectorList({
    labelPrefix,
    selectors,
    onChange,
    disabled,
}: {
    labelPrefix: string;
    selectors: OpenDDEDistanceSelector[];
    onChange: (next: OpenDDEDistanceSelector[]) => void;
    disabled?: boolean;
}) {
    const update = (index: number, patch: Partial<OpenDDEDistanceSelector>) => {
        onChange(selectors.map((item, i) => (i === index ? { ...item, ...patch } : item)));
    };
    return (
        <div className="space-y-2">
            {selectors.map((selector, index) => (
                <div key={index} className="grid grid-cols-1 gap-2 sm:grid-cols-4 items-end">
                    <label className={labelClass}>
                        Entity (1-based)
                        <input
                            aria-label={`${labelPrefix} ${index + 1} entity`}
                            type="number"
                            min={1}
                            className={inputClass}
                            value={selector.entity ?? ''}
                            disabled={disabled}
                            onChange={(e) => update(index, { entity: e.target.value === '' ? undefined : Number(e.target.value) })}
                        />
                    </label>
                    <label className={labelClass}>
                        Copy (optional)
                        <input
                            aria-label={`${labelPrefix} ${index + 1} copy`}
                            type="number"
                            min={1}
                            className={inputClass}
                            value={selector.copy ?? ''}
                            disabled={disabled}
                            onChange={(e) => update(index, { copy: e.target.value === '' ? undefined : Number(e.target.value) })}
                        />
                    </label>
                    <label className={labelClass}>
                        Positions (blank = whole entity)
                        <input
                            aria-label={`${labelPrefix} ${index + 1} positions`}
                            type="text"
                            placeholder="e.g. 69, 72"
                            className={inputClass}
                            value={formatPositionList(selector.positions)}
                            disabled={disabled}
                            onChange={(e) => update(index, { positions: parsePositionList(e.target.value) })}
                        />
                    </label>
                    <div>
                        <button
                            type="button"
                            className={removeButtonClass}
                            disabled={disabled}
                            onClick={() => onChange(selectors.filter((_, i) => i !== index))}
                        >
                            Remove {labelPrefix} {index + 1}
                        </button>
                    </div>
                </div>
            ))}
            <button
                type="button"
                className={addButtonClass}
                disabled={disabled}
                onClick={() => onChange([...selectors, { entity: 1 }])}
            >
                Add {labelPrefix}
            </button>
        </div>
    );
}

export function OpenDDEChemistryControls({
    settings,
    onSettingsChange,
    components,
    onComponentChange,
    bonds,
    onBondsChange,
    distanceConstraint,
    onDistanceConstraintChange,
    tfgConstraint,
    onTfgConstraintChange,
    disabled = false,
    hideRuntimeControls = false,
    hideValidationAlerts = false,
}: OpenDDEChemistryControlsProps) {
    const [fileError, setFileError] = useState('');
    const modelQuery = useQuery({
        queryKey: ['model', 'opendde'],
        queryFn: () => fetchModelById('opendde'),
    });
    const schema = modelQuery.data?.data?.modes?.find((mode: { id: string }) => mode.id === 'complex')?.parameter_schema;

    const updateSettings = (patch: Partial<OpenDDESettings>) => {
        onSettingsChange({ ...settings, ...patch });
    };

    const siteConstraints = distanceConstraint?.site ?? [];
    const pairConstraints = distanceConstraint?.pair ?? [];
    const totalDistanceConstraints = siteConstraints.length + pairConstraints.length;

    const updateSites = (site: OpenDDESiteConstraint[]) => {
        const next: OpenDDEDistanceConstraint = { ...distanceConstraint, site };
        if (site.length === 0 && pairConstraints.length === 0) {
            onDistanceConstraintChange(undefined);
        } else {
            onDistanceConstraintChange(next);
        }
    };

    const updatePairs = (pair: OpenDDEPairConstraint[]) => {
        const next: OpenDDEDistanceConstraint = { ...distanceConstraint, pair };
        if (siteConstraints.length === 0 && pair.length === 0) {
            onDistanceConstraintChange(undefined);
        } else {
            onDistanceConstraintChange(next);
        }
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

    const validationErrors = [
        ...openddeSettingsErrors(settings),
        ...openddeChemistryErrors(
            components.map((component) => component.id),
            bonds,
            distanceConstraint,
            tfgConstraint,
        ),
    ];

    return (
        <section aria-label="OpenDDE v2 settings and chemistry" className="space-y-4">
            {!hideRuntimeControls && (
                <>
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                            <h3 className="text-sm font-semibold text-indigo-300">OpenDDE v2 Settings</h3>
                            <p className={hintClass}>
                                1B all-atom co-folding · {OPENDDE_WEIGHTS_LICENSE} (internal R&amp;D only; excluded from public guest surfaces).
                            </p>
                        </div>
                        {schema && (
                            <span className="text-[11px] text-slate-400">
                                Native contract: {schema.schema_name} v{schema.schema_version}
                            </span>
                        )}
                    </div>

                    <OpenDDERuntimeControls
                        settings={settings}
                        onSettingsChange={onSettingsChange}
                        disabled={disabled}
                    />
                </>
            )}

            {/* Collapsible Entity Chemistry & Covalent Bonds (collapsed by default) */}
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
                                        Per-chain alignment inputs
                                    </summary>
                                    <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                                        {(component.type === 'rna'
                                            ? (['unpairedMsa', 'unpairedMsaPath'] as const)
                                            : (['pairedMsa', 'unpairedMsa', 'pairedMsaPath', 'unpairedMsaPath'] as const)
                                        ).map((field) => (
                                            <div key={field} className="space-y-1">
                                                <label className={labelClass}>
                                                    {field}
                                                    {field === 'pairedMsa' || field === 'unpairedMsa' ? (
                                                        <textarea
                                                            aria-label={`OpenDDE entity ${entity + 1} ${field}`}
                                                            rows={2}
                                                            className={`${inputClass} font-mono`}
                                                            value={component[field] ?? ''}
                                                            disabled={disabled}
                                                            onChange={(e) => change({ [field]: e.target.value })}
                                                        />
                                                    ) : (
                                                        <input
                                                            aria-label={`OpenDDE entity ${entity + 1} ${field}`}
                                                            className={inputClass}
                                                            value={component[field] ?? ''}
                                                            disabled={disabled}
                                                            onChange={(e) => change({ [field]: e.target.value || undefined })}
                                                        />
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
            </details>

            {/* Collapsible Native distance_constraint (collapsed by default) */}
            <details className={detailsClass} data-opendde-section="distance-constraint">
                <summary className={summaryClass}>
                    Distance Constraints — Trunk Embedder ({totalDistanceConstraints} active · site &amp; pair up to {OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM} Å)
                </summary>
                <p className={hintClass}>
                    Conditions the OpenDDE v2 trunk pair representation directly (no extra CLI flag). Distances are measured in Å between representative atoms up to {OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM} Å (6–12 Å trained range).
                </p>

                <div className="space-y-3">
                    <h4 className="text-xs font-semibold text-slate-200">Site Constraints (epitope / pocket)</h4>
                    {siteConstraints.map((entry, index) => (
                        <fieldset key={index} className={fieldsetClass}>
                            <legend className={legendClass}>Site constraint {index + 1}</legend>
                            <div className="space-y-2">
                                <p className="text-[11px] font-medium text-slate-300">Source selectors (binder / partner)</p>
                                <DistanceSelectorList
                                    labelPrefix={`OpenDDE site ${index + 1} source`}
                                    selectors={entry.source}
                                    disabled={disabled}
                                    onChange={(source) => updateSites(siteConstraints.map((item, i) => (i === index ? { ...item, source } : item)))}
                                />
                            </div>
                            <div className="space-y-2">
                                <p className="text-[11px] font-medium text-slate-300">Site selectors (target epitope / pocket residues)</p>
                                <DistanceSelectorList
                                    labelPrefix={`OpenDDE site ${index + 1} site`}
                                    selectors={entry.site}
                                    disabled={disabled}
                                    onChange={(site) => updateSites(siteConstraints.map((item, i) => (i === index ? { ...item, site } : item)))}
                                />
                            </div>
                            <div className="flex flex-wrap items-end justify-between gap-3">
                                <label className={`${labelClass} max-w-xs`}>
                                    Max distance (Å, up to {OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM})
                                    <input
                                        aria-label={`OpenDDE site ${index + 1} max distance`}
                                        type="number"
                                        min={0.1}
                                        max={OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM}
                                        step="any"
                                        className={inputClass}
                                        value={entry.max_distance ?? ''}
                                        disabled={disabled}
                                        onChange={(e) =>
                                            updateSites(
                                                siteConstraints.map((item, i) =>
                                                    i === index
                                                        ? { ...item, max_distance: e.target.value === '' ? undefined : Number(e.target.value) }
                                                        : item,
                                                ),
                                            )
                                        }
                                    />
                                </label>
                                <button
                                    type="button"
                                    className={removeButtonClass}
                                    disabled={disabled}
                                    onClick={() => updateSites(siteConstraints.filter((_, i) => i !== index))}
                                >
                                    Remove site constraint {index + 1}
                                </button>
                            </div>
                        </fieldset>
                    ))}
                    <button
                        type="button"
                        className={addButtonClass}
                        disabled={disabled}
                        onClick={() =>
                            updateSites([
                                ...siteConstraints,
                                {
                                    source: [{ entity: Math.min(2, Math.max(1, components.length)) }],
                                    site: [{ entity: 1, positions: [1] }],
                                    max_distance: 8,
                                },
                            ])
                        }
                    >
                        Add site constraint
                    </button>
                </div>

                <div className="space-y-3 pt-2 border-t border-slate-800">
                    <h4 className="text-xs font-semibold text-slate-200">Pair Constraints (residue-residue / residue-ligand)</h4>
                    {pairConstraints.map((entry, index) => (
                        <fieldset key={index} className={fieldsetClass}>
                            <legend className={legendClass}>Pair constraint {index + 1}</legend>
                            <div className="space-y-2">
                                <p className="text-[11px] font-medium text-slate-300">Left selectors</p>
                                <DistanceSelectorList
                                    labelPrefix={`OpenDDE pair ${index + 1} left`}
                                    selectors={entry.left}
                                    disabled={disabled}
                                    onChange={(left) => updatePairs(pairConstraints.map((item, i) => (i === index ? { ...item, left } : item)))}
                                />
                            </div>
                            <div className="space-y-2">
                                <p className="text-[11px] font-medium text-slate-300">Right selectors</p>
                                <DistanceSelectorList
                                    labelPrefix={`OpenDDE pair ${index + 1} right`}
                                    selectors={entry.right}
                                    disabled={disabled}
                                    onChange={(right) => updatePairs(pairConstraints.map((item, i) => (i === index ? { ...item, right } : item)))}
                                />
                            </div>
                            <div className="grid grid-cols-1 gap-3 sm:grid-cols-3 items-end">
                                <label className={labelClass}>
                                    Min distance (Å, optional)
                                    <input
                                        aria-label={`OpenDDE pair ${index + 1} min distance`}
                                        type="number"
                                        min={0}
                                        max={OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM}
                                        step="any"
                                        className={inputClass}
                                        value={entry.min_distance ?? ''}
                                        disabled={disabled}
                                        onChange={(e) =>
                                            updatePairs(
                                                pairConstraints.map((item, i) =>
                                                    i === index
                                                        ? { ...item, min_distance: e.target.value === '' ? undefined : Number(e.target.value) }
                                                        : item,
                                                ),
                                            )
                                        }
                                    />
                                </label>
                                <label className={labelClass}>
                                    Max distance (Å, up to {OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM})
                                    <input
                                        aria-label={`OpenDDE pair ${index + 1} max distance`}
                                        type="number"
                                        min={0.1}
                                        max={OPENDDE_MAX_DISTANCE_CONSTRAINT_ANGSTROM}
                                        step="any"
                                        className={inputClass}
                                        value={entry.max_distance ?? ''}
                                        disabled={disabled}
                                        onChange={(e) =>
                                            updatePairs(
                                                pairConstraints.map((item, i) =>
                                                    i === index
                                                        ? { ...item, max_distance: e.target.value === '' ? undefined : Number(e.target.value) }
                                                        : item,
                                                ),
                                            )
                                        }
                                    />
                                </label>
                                <div>
                                    <button
                                        type="button"
                                        className={removeButtonClass}
                                        disabled={disabled}
                                        onClick={() => updatePairs(pairConstraints.filter((_, i) => i !== index))}
                                    >
                                        Remove pair constraint {index + 1}
                                    </button>
                                </div>
                            </div>
                        </fieldset>
                    ))}
                    <button
                        type="button"
                        className={addButtonClass}
                        disabled={disabled}
                        onClick={() =>
                            updatePairs([
                                ...pairConstraints,
                                {
                                    left: [{ entity: 1, positions: [1] }],
                                    right: [{ entity: Math.min(2, Math.max(1, components.length)) }],
                                    max_distance: 12,
                                },
                            ])
                        }
                    >
                        Add pair constraint
                    </button>
                </div>
            </details>

            {/* Collapsible TFG Constraint Guidance (collapsed by default) */}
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
                                            entity2: Math.min(2, Math.max(1, components.length)),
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

            {!hideValidationAlerts && validationErrors.length > 0 && (
                <div className="space-y-1">
                    {validationErrors.map((error) => (
                        <p key={error} role="alert" className="rounded-lg border border-red-500/40 bg-red-950/40 px-3 py-2 text-xs text-red-200">
                            {error}
                        </p>
                    ))}
                </div>
            )}
        </section>
    );
}
