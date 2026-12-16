import { useEffect, useState } from 'react';
import type { BmsFeatureState } from '../../runtime/installFeatures';

export const TOPBAR_NAV_ITEM_CLASSNAME =
    'shrink-0 whitespace-nowrap rounded-lg px-[clamp(0.65rem,0.45rem+0.5vw,0.9rem)] py-2 text-[clamp(0.68rem,0.58rem+0.24vw,0.8125rem)] font-medium transition-all';

export const TOPBAR_MOBILE_QUERY = '(max-width: 767px)';
export const SHOW_DEV_FEATURES_KEY = 'show_dev_features';

export interface PrimaryNavItem {
    id: string;
    label: string;
    path: string;
    accentVar: string;
    matchPrefix?: boolean;
    preserveSearch?: boolean;
    title?: string;
    featureGate?: 'ngs_ont' | 'stats' | 'bioxp';
    /** Kept routable but out of the top bar. */
    hidden?: boolean;
}

/** Proteins (Subject Library): hidden from navigation pending a keep/remove decision; /subjects still works. */
export const SUBJECT_LIBRARY_HIDDEN = true;

export const PRIMARY_NAV_ITEMS: readonly PrimaryNavItem[] = [
    { id: 'dashboard', label: 'Dashboard', path: '/', accentVar: 'var(--accent-primary)' },
    { id: 'subjects', label: 'Proteins', path: '/subjects', accentVar: 'var(--accent-primary)', matchPrefix: true, hidden: SUBJECT_LIBRARY_HIDDEN },
    { id: 'projects', label: 'Project Manager', path: '/projects', accentVar: 'var(--accent-primary)', matchPrefix: true },
    { id: 'submit', label: 'Job Launcher', path: '/submit', accentVar: 'var(--accent-primary)' },
    { id: 'designs', label: 'Data Viewer', path: '/designs', accentVar: 'var(--accent-primary)' },
    { id: 'alignments', label: 'Alignments', path: '/alignments', accentVar: 'var(--accent-primary)', matchPrefix: true },
    {
        id: 'designer',
        label: 'Mol Bio Toolkit',
        path: '/designer',
        accentVar: 'var(--success)',
        preserveSearch: true,
        title: 'Molecular Biology Toolkit',
    },
    {
        id: 'ngs',
        label: 'NGS Toolkit',
        path: '/ngs',
        accentVar: 'var(--accent-secondary)',
        title: 'NGS Toolkit',
        featureGate: 'ngs_ont',
    },
    {
        id: 'stats',
        label: 'Stats Toolkit',
        path: '/stats',
        accentVar: 'var(--accent-primary)',
        title: 'BioModStack Stats Toolkit',
        featureGate: 'stats',
    },
    {
        id: 'bioxp',
        label: 'BioXP Handler',
        path: '/bioxp',
        accentVar: 'var(--warning)',
        matchPrefix: true,
        title: 'BioXP Handler Controls',
        featureGate: 'bioxp',
    },
];

export function isPrimaryNavItemActive(item: PrimaryNavItem, pathname: string): boolean {
    if (pathname === item.path) {
        return true;
    }
    return Boolean(item.matchPrefix && pathname.startsWith(`${item.path}/`));
}

export function isPrimaryNavItemVisible(
    item: PrimaryNavItem,
    featureState: BmsFeatureState,
    showBioXpDevFeature: boolean,
): boolean {
    if (item.hidden) {
        return false;
    }
    if (!item.featureGate) {
        return true;
    }
    if (item.featureGate === 'bioxp') {
        return showBioXpDevFeature;
    }
    return featureState.features[item.featureGate];
}

export function readShowDevFeaturesPreference(): string | null {
    try {
        return localStorage.getItem(SHOW_DEV_FEATURES_KEY);
    } catch {
        return null;
    }
}

export function persistShowDevFeaturesPreference(enabled: boolean): void {
    try {
        localStorage.setItem(SHOW_DEV_FEATURES_KEY, String(enabled));
    } catch {
        // Ignore localStorage failures and keep UI responsive.
    }
}

export function readIsCompactCordovaShell(): boolean {
    if (typeof document === 'undefined') {
        return false;
    }
    return document.documentElement.classList.contains('bms-cordova-compact');
}

export function readIsMobileTopbar(): boolean {
    if (readIsCompactCordovaShell()) {
        return true;
    }
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') {
        return false;
    }
    return window.matchMedia(TOPBAR_MOBILE_QUERY).matches;
}

export function useIsMobileTopbar(): boolean {
    const [isMobileTopbar, setIsMobileTopbar] = useState(() => readIsMobileTopbar());

    useEffect(() => {
        if (typeof window === 'undefined') {
            return;
        }

        const updateMobileTopbar = () => setIsMobileTopbar(readIsMobileTopbar());
        const mediaQuery = typeof window.matchMedia === 'function'
            ? window.matchMedia(TOPBAR_MOBILE_QUERY)
            : null;
        const classObserver = typeof MutationObserver === 'function'
            ? new MutationObserver(updateMobileTopbar)
            : null;

        updateMobileTopbar();
        classObserver?.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });

        if (mediaQuery && typeof mediaQuery.addEventListener === 'function') {
            mediaQuery.addEventListener('change', updateMobileTopbar);
            return () => {
                mediaQuery.removeEventListener('change', updateMobileTopbar);
                classObserver?.disconnect();
            };
        }

        mediaQuery?.addListener(updateMobileTopbar);
        return () => {
            mediaQuery?.removeListener(updateMobileTopbar);
            classObserver?.disconnect();
        };
    }, []);

    return isMobileTopbar;
}
