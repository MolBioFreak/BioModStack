import { createContext, useCallback, useContext, useState } from 'react';

export type BioXpUiLayout = 'classic' | 'beta';

export const BIOXP_UI_LAYOUT_KEY = 'bioxp.uiLayout';

const isBioXpUiLayout = (value: string | null): value is BioXpUiLayout =>
    value === 'classic' || value === 'beta';

/**
 * Resolves the initial BioXP UI layout.
 * Precedence: URL query (?ui=beta | ?ui=classic) -> localStorage['bioxp.uiLayout'] -> 'classic'.
 */
export function readBioXpUiLayout(): BioXpUiLayout {
    if (typeof window !== 'undefined') {
        try {
            const param = new URLSearchParams(window.location.search).get('ui');
            if (isBioXpUiLayout(param)) {
                writeBioXpUiLayout(param);
                return param;
            }
        } catch {
            /* ignore malformed location */
        }
    }
    try {
        const stored = typeof localStorage !== 'undefined' ? localStorage.getItem(BIOXP_UI_LAYOUT_KEY) : null;
        if (isBioXpUiLayout(stored)) return stored;
    } catch {
        /* ignore unavailable storage */
    }
    return 'classic';
}

export function writeBioXpUiLayout(layout: BioXpUiLayout): void {
    try {
        if (typeof localStorage !== 'undefined') localStorage.setItem(BIOXP_UI_LAYOUT_KEY, layout);
    } catch {
        /* ignore unavailable storage */
    }
}

export const BioXpUiLayoutContext = createContext<BioXpUiLayout>('classic');

export const useBioXpUiLayout = (): BioXpUiLayout => useContext(BioXpUiLayoutContext);

export function useBioXpUiLayoutState(): readonly [BioXpUiLayout, (next: BioXpUiLayout) => void] {
    const [layout, setLayoutState] = useState<BioXpUiLayout>(readBioXpUiLayout);
    const setLayout = useCallback((next: BioXpUiLayout) => {
        writeBioXpUiLayout(next);
        setLayoutState(next);
    }, []);
    return [layout, setLayout] as const;
}
