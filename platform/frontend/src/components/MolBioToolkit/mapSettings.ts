import { useCallback, useEffect, useState } from 'react';

/** Display-only preferences for the Mol Bio sequence map. Never touches sequence data. */
export interface MapSettings {
    mapScale: number;
    featureThickness: number;
    featureSpacing: number;
    showFrameTags: boolean;
    showTickNumbers: boolean;
    showLinearBreak: boolean;
    showRingBases: boolean;
    linearZoom: number;
    remember: boolean;
}

export const DEFAULT_MAP_SETTINGS: MapSettings = {
    mapScale: 1,
    featureThickness: 5,
    featureSpacing: 2,
    showFrameTags: true,
    showTickNumbers: true,
    showLinearBreak: true,
    showRingBases: false,
    linearZoom: 62,
    remember: true,
};

export const MAP_SETTING_LIMITS = {
    mapScale: { min: 0.5, max: 1.5, step: 0.05 },
    featureThickness: { min: 2, max: 18, step: 1 },
    featureSpacing: { min: 0, max: 10, step: 1 },
    linearZoom: { min: 20, max: 100, step: 2 },
} as const;

export const MAP_SETTINGS_STORAGE_KEY = 'bms.molbio.mapSettings.v1';

const clamp = (value: unknown, min: number, max: number, fallback: number): number => (
    typeof value === 'number' && Number.isFinite(value) ? Math.min(max, Math.max(min, value)) : fallback
);
const bool = (value: unknown, fallback: boolean): boolean => (typeof value === 'boolean' ? value : fallback);

export function normalizeMapSettings(raw: unknown): MapSettings {
    const r = (raw && typeof raw === 'object' ? raw : {}) as Record<string, unknown>;
    const d = DEFAULT_MAP_SETTINGS;
    const L = MAP_SETTING_LIMITS;
    return {
        mapScale: clamp(r.mapScale, L.mapScale.min, L.mapScale.max, d.mapScale),
        featureThickness: clamp(r.featureThickness, L.featureThickness.min, L.featureThickness.max, d.featureThickness),
        featureSpacing: clamp(r.featureSpacing, L.featureSpacing.min, L.featureSpacing.max, d.featureSpacing),
        showFrameTags: bool(r.showFrameTags, d.showFrameTags),
        showTickNumbers: bool(r.showTickNumbers, d.showTickNumbers),
        showLinearBreak: bool(r.showLinearBreak, d.showLinearBreak),
        showRingBases: bool(r.showRingBases, d.showRingBases),
        linearZoom: clamp(r.linearZoom, L.linearZoom.min, L.linearZoom.max, d.linearZoom),
        remember: bool(r.remember, d.remember),
    };
}

function readStored(): MapSettings {
    try {
        const text = window.localStorage.getItem(MAP_SETTINGS_STORAGE_KEY);
        return text ? normalizeMapSettings(JSON.parse(text)) : DEFAULT_MAP_SETTINGS;
    } catch {
        return DEFAULT_MAP_SETTINGS;
    }
}

export function useMapSettings() {
    const [settings, setSettings] = useState<MapSettings>(readStored);

    useEffect(() => {
        try {
            if (settings.remember) window.localStorage.setItem(MAP_SETTINGS_STORAGE_KEY, JSON.stringify(settings));
            else window.localStorage.removeItem(MAP_SETTINGS_STORAGE_KEY);
        } catch {
            // Storage can be unavailable; settings then last for this session only.
        }
    }, [settings]);

    const update = useCallback((patch: Partial<MapSettings>) => {
        setSettings(prev => normalizeMapSettings({ ...prev, ...patch }));
    }, []);
    const reset = useCallback(() => setSettings(prev => ({ ...DEFAULT_MAP_SETTINGS, remember: prev.remember })), []);
    return { settings, update, reset };
}
