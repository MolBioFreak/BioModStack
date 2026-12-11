/**
 * Layout - Persistent navigation wrapper for all pages
 */

import { useEffect, useState } from 'react';
import type React from 'react';
import { useLocation } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import {
    isBmsFeatureVisible,
    resolveShowDevFeaturesDefault,
    useBmsFeatureState,
} from '../../runtime/installFeatures';
import {
    readTailnetEnvironmentStatus,
    resolveConfiguredTailnetOrigin,
} from '../../runtime/tailnetEnvironment';
import { MobilePreflightSettings } from '../MobilePreflightSettings';
import { ProjectReturnBanner } from '../project-manager/ProjectReturnBanner';
import {
    persistShowDevFeaturesPreference,
    readShowDevFeaturesPreference,
    useIsMobileTopbar,
} from './navConfig';
import { TopHeader } from './TopHeader';

export interface LayoutProps {
    children: React.ReactNode;
}

export function Layout({ children }: LayoutProps) {
    const location = useLocation();
    const queryClient = useQueryClient();
    const isMobileTopbar = useIsMobileTopbar();
    const bmsFeatureState = useBmsFeatureState();
    const configuredOrigin = resolveConfiguredTailnetOrigin(window.__BMS_API_BASE_URL__);
    const selectedEnvironment = useQuery({
        queryKey: ['packaged-tailnet-environment', configuredOrigin],
        queryFn: () => readTailnetEnvironmentStatus(),
        enabled: configuredOrigin !== null,
        staleTime: Infinity,
        retry: false,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
    });
    const [showDevFeaturesPreference, setShowDevFeaturesPreference] = useState<string | null>(readShowDevFeaturesPreference);
    // A production-built phone bundle can be viewing Development. Only the
    // default follows that selected runtime; explicit operator choices win.
    const developmentDefault = selectedEnvironment.data
        ? selectedEnvironment.data.selected_environment === 'development'
        : import.meta.env.MODE === 'development';
    const showDevFeatures = resolveShowDevFeaturesDefault(developmentDefault, showDevFeaturesPreference);
    const showBioXpDevFeature = isBmsFeatureVisible(bmsFeatureState, 'bioxp', showDevFeatures, bmsFeatureState.known);
    const showSystemMenus = !(location.pathname === '/ngs' && bmsFeatureState.features.ngs_ont);

    useEffect(() => {
        const activeTab = document.querySelector<HTMLElement>('[data-bms-primary-nav-active="true"]');
        activeTab?.scrollIntoView?.({ block: 'nearest', inline: 'nearest' });
    }, [location.pathname, showDevFeatures]);

    const handleSetShowDevFeatures = (enabled: boolean) => {
        setShowDevFeaturesPreference(String(enabled));
        if (enabled) void queryClient.invalidateQueries({ queryKey: ['bms-install-features'] });
        persistShowDevFeaturesPreference(enabled);
    };

    return (
        <div
            className="h-screen flex flex-col transition-colors duration-300 overflow-x-hidden"
            data-bms-mobile-dock-flow={location.pathname === '/' ? 'true' : undefined}
            style={{
                background: 'linear-gradient(to bottom right, var(--bg-gradient-from), var(--bg-gradient-via), var(--bg-gradient-to))',
            }}
        >
            <TopHeader
                pathname={location.pathname}
                search={location.search}
                isMobileTopbar={isMobileTopbar}
                featureState={bmsFeatureState}
                showBioXpDevFeature={showBioXpDevFeature}
                showSystemMenus={showSystemMenus}
                showDevFeatures={showDevFeatures}
                onSetShowDevFeatures={handleSetShowDevFeatures}
            />

            <main className="bms-layout-main flex-1 overflow-auto">
                <ProjectReturnBanner />
                {children}
            </main>
            <MobilePreflightSettings />
        </div>
    );
}

export default Layout;
