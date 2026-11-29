import { DEFAULT_MAP_SETTINGS, MAP_SETTING_LIMITS, type MapSettings } from './mapSettings';

interface MapSettingsPanelProps {
    settings: MapSettings;
    onChange: (patch: Partial<MapSettings>) => void;
    onReset: () => void;
    complementStrand: boolean;
    onToggleComplementStrand: () => void;
}

function SliderRow({ label, value, display, min, max, step, onChange }: {
    label: string; value: number; display: string; min: number; max: number; step: number; onChange: (value: number) => void;
}) {
    return (
        <label className="block py-1.5 text-xs text-slate-300">
            <span className="flex justify-between"><span>{label}</span><span className="text-sky-300">{display}</span></span>
            <input
                type="range" min={min} max={max} step={step} value={value}
                onChange={event => onChange(Number(event.target.value))}
                className="mt-1 w-full accent-sky-400"
            />
        </label>
    );
}

function CheckRow({ label, checked, onChange }: { label: string; checked: boolean; onChange: () => void }) {
    return (
        <label className="flex items-center gap-2 py-1 text-xs text-slate-300">
            <input type="checkbox" checked={checked} onChange={onChange} className="accent-sky-400" />
            {label}
        </label>
    );
}

const Heading = ({ children }: { children: string }) => (
    <h4 className="mb-1 mt-4 border-b border-slate-700 pb-1 text-xs font-semibold text-slate-100 first:mt-0">{children}</h4>
);

export function MapSettingsPanel({ settings, onChange, onReset, complementStrand, onToggleComplementStrand }: MapSettingsPanelProps) {
    const L = MAP_SETTING_LIMITS;
    return (
        <div className="p-3" data-testid="map-settings-panel">
            <Heading>Circular map</Heading>
            <SliderRow label="Map size" value={settings.mapScale} display={`${Math.round(settings.mapScale * 100)}%`} {...L.mapScale} onChange={mapScale => onChange({ mapScale })} />
            <SliderRow label="Feature thickness" value={settings.featureThickness} display={`${settings.featureThickness} px`} {...L.featureThickness} onChange={featureThickness => onChange({ featureThickness })} />
            <SliderRow label="Feature spacing" value={settings.featureSpacing} display={`${settings.featureSpacing} px`} {...L.featureSpacing} onChange={featureSpacing => onChange({ featureSpacing })} />
            <CheckRow label="Show frame tags (+1 / +2)" checked={settings.showFrameTags} onChange={() => onChange({ showFrameTags: !settings.showFrameTags })} />
            <CheckRow label="Show tick numbers" checked={settings.showTickNumbers} onChange={() => onChange({ showTickNumbers: !settings.showTickNumbers })} />
            <CheckRow label="Show linear break marker" checked={settings.showLinearBreak} onChange={() => onChange({ showLinearBreak: !settings.showLinearBreak })} />
            <CheckRow label="Show base letters on ring" checked={settings.showRingBases} onChange={() => onChange({ showRingBases: !settings.showRingBases })} />
            <Heading>Linear view</Heading>
            <SliderRow label="Zoom" value={settings.linearZoom} display={String(settings.linearZoom)} {...L.linearZoom} onChange={linearZoom => onChange({ linearZoom })} />
            <CheckRow label="Show complement strand" checked={complementStrand} onChange={onToggleComplementStrand} />
            <Heading>General</Heading>
            <CheckRow label="Remember settings on this device" checked={settings.remember} onChange={() => onChange({ remember: !settings.remember })} />
            <button
                type="button" onClick={onReset}
                disabled={JSON.stringify({ ...settings, remember: true }) === JSON.stringify({ ...DEFAULT_MAP_SETTINGS })}
                className="mt-3 rounded border border-slate-600 px-3 py-1 text-xs text-slate-200 hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-40"
            >
                Reset to defaults
            </button>
        </div>
    );
}
