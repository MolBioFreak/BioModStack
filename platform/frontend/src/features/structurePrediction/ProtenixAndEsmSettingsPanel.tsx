import { Esmfold2SettingsControls } from '../../components/Esmfold2SettingsControls';
import type { Esmfold2Settings } from '../../components/esmfold2Settings';
import { OpenDDERuntimeControls } from '../../components/OpenDDEChemistryControls';
import type { OpenDDESettings } from '../../components/openddeChemistry';
import { ModelDocumentationLinks, type ModelDocumentationTopic } from '../../components/ModelDocumentationLinks';
import type { TargetGeometryMode } from './types';

interface Esmfold2SettingsPanelProps {
    structureDocumentationTopics: ModelDocumentationTopic[];
    esmfold2Settings: Esmfold2Settings;
    setEsmfold2Settings: (value: Esmfold2Settings) => void;
}

export function Esmfold2SettingsPanel({
    structureDocumentationTopics,
    esmfold2Settings,
    setEsmfold2Settings,
}: Esmfold2SettingsPanelProps) {
    return (
        <div className="border border-cyan-500/30 bg-cyan-500/5 rounded-lg p-4 space-y-4" data-bms-esmfold2-structure-variant="true">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-sm font-semibold text-cyan-300">ESMFold2 Settings</h3>
                <span className="rounded-full border border-cyan-400/25 bg-cyan-500/10 px-2.5 py-1 text-[11px] font-medium text-cyan-200">
                    Worker-local model files
                </span>
            </div>
            <ModelDocumentationLinks
                topics={structureDocumentationTopics}
                summary="Uses cached weights on the selected worker."
                compact
            />
            <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                <div className="md:col-span-2"><Esmfold2SettingsControls value={esmfold2Settings} onChange={setEsmfold2Settings} /></div>
                <div className="rounded-lg border border-slate-700/60 bg-slate-900/40 px-3 py-2 text-xs text-slate-400">
                    PDB import supplies sequence only; PDB coordinates are not structural templates.
                </div>
            </div>
        </div>
    );
}

interface ProtenixSettingsPanelProps {
    structureDocumentationTopics?: ModelDocumentationTopic[];
    protenixModelWeights: string;
    setProtenixModelWeights: (v: string) => void;
    protenixUseMsa: boolean;
    setProtenixUseMsa: (v: boolean) => void;
    protenixTargetGeometryMode: TargetGeometryMode;
    setProtenixTargetGeometryMode: (v: TargetGeometryMode) => void;
    protenixSeeds: string;
    setProtenixSeeds: (v: string) => void;
    protenixNSample: number;
    setProtenixNSample: (v: number) => void;
    protenixNStep: number;
    setProtenixNStep: (v: number) => void;
    protenixNCycle: number;
    setProtenixNCycle: (v: number) => void;
    protenixGpuCount?: number;
    setProtenixGpuCount?: (v: number) => void;
}

export function ProtenixSettingsPanel({
    structureDocumentationTopics = ['protenix'],
    protenixModelWeights,
    setProtenixModelWeights,
    protenixUseMsa,
    setProtenixUseMsa,
    protenixTargetGeometryMode,
    setProtenixTargetGeometryMode,
    protenixSeeds,
    setProtenixSeeds,
    protenixNSample,
    setProtenixNSample,
    protenixNStep,
    setProtenixNStep,
    protenixNCycle,
    setProtenixNCycle,
    protenixGpuCount = 1,
    setProtenixGpuCount,
}: ProtenixSettingsPanelProps) {
    return (
        <div className="border border-slate-700/50 rounded-lg p-4 space-y-4">
            <h3 className="text-sm font-semibold text-violet-400">Protenix Settings</h3>
            <ModelDocumentationLinks
                topics={structureDocumentationTopics}
                summary="Protenix v2 runtime settings below; upstream code and paper linked above."
                compact
            />

            <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
                <div className="col-span-2">
                    <label className="text-xs text-slate-400 block mb-1">Model Variant</label>
                    <select
                        value={protenixModelWeights}
                        onChange={(e) => setProtenixModelWeights(e.target.value)}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    >
                        <option value="protenix-v2">Protenix v2 (required)</option>
                    </select>
                </div>
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Use MSA</label>
                    <select
                        value={protenixUseMsa ? 'true' : 'false'}
                        onChange={(e) => setProtenixUseMsa(e.target.value === 'true')}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    >
                        <option value="true">Yes</option>
                        <option value="false">No (V2 sequence-only mode)</option>
                    </select>
                </div>
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Geometry Mode</label>
                    <select
                        value={protenixTargetGeometryMode}
                        onChange={(e) => setProtenixTargetGeometryMode(e.target.value as TargetGeometryMode)}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    >
                        <option value="flexible">Flexible</option>
                        <option value="conditioned">Conditioned</option>
                        <option value="frozen">Hard Frozen</option>
                    </select>
                </div>
            </div>
            {protenixTargetGeometryMode !== 'flexible' && (
                <p className="text-xs text-amber-300/90">
                    Conditioned and frozen Protenix runs use the imported target structure as a template source.
                </p>
            )}

            <div className="grid grid-cols-2 md:grid-cols-5 gap-4">
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Seeds</label>
                    <input
                        type="text"
                        value={protenixSeeds}
                        onChange={(e) => setProtenixSeeds(e.target.value.replace(/[^0-9,]/g, ''))}
                        placeholder="42,123,456"
                        title="Comma-separated random seeds"
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    />
                </div>
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Samples/Seed</label>
                    <input
                        type="number"
                        value={protenixNSample}
                        onChange={(e) => setProtenixNSample(Math.max(1, Math.min(32, parseInt(e.target.value) || 5)))}
                        min={1}
                        max={32}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    />
                </div>
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Diffusion Steps</label>
                    <input
                        type="number"
                        value={protenixNStep}
                        onChange={(e) => setProtenixNStep(Math.max(10, Math.min(1000, parseInt(e.target.value) || 200)))}
                        min={10}
                        max={1000}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    />
                </div>
                <div>
                    <label className="text-xs text-slate-400 block mb-1">Recycle Iter.</label>
                    <input
                        type="number"
                        value={protenixNCycle}
                        onChange={(e) => setProtenixNCycle(Math.max(1, Math.min(20, parseInt(e.target.value) || 10)))}
                        min={1}
                        max={20}
                        className="w-full bg-slate-900 border border-slate-700 rounded px-2 py-1.5 text-white text-sm"
                    />
                </div>
                <div>
                    <label className="text-xs text-content-muted block mb-1">GPUs (Sharded)</label>
                    <input
                        type="number"
                        aria-label="Protenix GPUs (Sharded)"
                        value={protenixGpuCount}
                        onChange={(e) => setProtenixGpuCount?.(Math.max(1, Math.min(16, Number.parseInt(e.target.value, 10) || 1)))}
                        min={1}
                        max={16}
                        step={1}
                        className="w-full bg-surface border border-border-primary rounded px-2 py-1.5 text-content-primary text-sm"
                    />
                </div>
            </div>
        </div>
    );
}

interface OpenDDESettingsPanelProps {
    structureDocumentationTopics: ModelDocumentationTopic[];
    openddeSettings: OpenDDESettings;
    onOpenddeSettingsChange: (next: OpenDDESettings) => void;
}

export function OpenDDESettingsPanel({
    structureDocumentationTopics,
    openddeSettings,
    onOpenddeSettingsChange,
}: OpenDDESettingsPanelProps) {
    return (
        <div className="border border-indigo-500/30 bg-indigo-500/5 rounded-lg p-4 space-y-4" data-bms-opendde-structure-variant="true">
            <div className="flex flex-wrap items-center justify-between gap-3">
                <h3 className="text-sm font-semibold text-indigo-300">OpenDDE v2 Settings</h3>
                <span className="rounded-full border border-indigo-400/25 bg-indigo-500/10 px-2.5 py-1 text-[11px] font-medium text-indigo-200">
                    1B all-atom · OpenDDE-v2 Community License
                </span>
            </div>
            <ModelDocumentationLinks
                topics={structureDocumentationTopics}
                summary="OpenDDE v2 (opendde_v2 / opendde_v2_co). Internal R&amp;D only; excluded from public guest surfaces."
                compact
            />
            <OpenDDERuntimeControls
                settings={openddeSettings}
                onSettingsChange={onOpenddeSettingsChange}
            />
        </div>
    );
}
