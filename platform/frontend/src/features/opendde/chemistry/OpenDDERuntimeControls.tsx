import {
    OPENDDE_CHECKPOINT_LABELS,
    OPENDDE_V2_CHECKPOINTS,
    type OpenDDECheckpoint,
    type OpenDDEDtype,
    type OpenDDEKernelMode,
    type OpenDDELayerNormType,
    type OpenDDEMsaBackend,
    type OpenDDENumericMode,
    type OpenDDESettings,
    type OpenDDETriangleKernel,
} from '../chemistryModel/types';
import {
    checkboxClass,
    checkboxLabelClass,
    detailsClass,
    hintClass,
    inputClass,
    labelClass,
    summaryClass,
} from './styles';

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
                Protein MSAs run through BioModStack&apos;s controller-prepared Neurosnap or ColabFold API pipeline. User-supplied protein templates (.hhr/.a3m) and RNA MSAs are supported; local database searches remain disabled.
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
                    <label className={labelClass}>
                        LayerNorm Backend
                        <select
                            aria-label="OpenDDE LayerNorm backend"
                            className={inputClass}
                            value={settings.opendde_layernorm_type}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_layernorm_type: e.target.value as OpenDDELayerNormType })}
                        >
                            <option value="torch">PyTorch (default)</option>
                            <option value="fast_layernorm">fast_layernorm (falls back to PyTorch if unavailable)</option>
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
                    <label className={checkboxLabelClass}>
                        <input
                            aria-label="OpenDDE use supplied templates"
                            type="checkbox"
                            className={checkboxClass}
                            checked={settings.opendde_use_template}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_use_template: e.target.checked })}
                        />
                        <span>Use supplied protein templates (--use_template)</span>
                    </label>
                    <label className={checkboxLabelClass}>
                        <input
                            aria-label="OpenDDE use supplied RNA MSA"
                            type="checkbox"
                            className={checkboxClass}
                            checked={settings.opendde_use_rna_msa}
                            disabled={disabled}
                            onChange={(e) => updateSettings({ opendde_use_rna_msa: e.target.checked })}
                        />
                        <span>Use supplied RNA MSA (--use_rna_msa)</span>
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
