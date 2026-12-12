import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import type { BmsFeatureState } from '../../runtime/installFeatures';
import { useMobileShellHostControls } from '../../runtime/mobileShellHost';
import { MsaHub } from '../MsaHub';
import { ThemeSelector } from '../ThemeSelector';
import { Button } from '../ui';
import { DiagnosticsMenu } from './DiagnosticsMenu';
import { PowerControlMenu } from './PowerControlMenu';
import { PrimaryNav } from './PrimaryNav';
import { SystemMenu } from './SystemMenu';

interface TopbarUtilityControlsProps {
    showSystemMenus: boolean;
    showDevFeatures: boolean;
    onSetShowDevFeatures: (enabled: boolean) => void;
    hasHostPreflightSettings: boolean;
    onOpenHostPreflightSettings: () => void;
}

function TopbarUtilityControls({
    showSystemMenus,
    showDevFeatures,
    onSetShowDevFeatures,
    hasHostPreflightSettings,
    onOpenHostPreflightSettings,
}: TopbarUtilityControlsProps) {
    return (
        <>
            <ThemeSelector />
            {showSystemMenus && <PowerControlMenu />}
            {showSystemMenus && <MsaHub />}
            <SystemMenu
                showDevFeatures={showDevFeatures}
                onSetShowDevFeatures={onSetShowDevFeatures}
            />
            {hasHostPreflightSettings && (
                <button
                    type="button"
                    onClick={onOpenHostPreflightSettings}
                    aria-label="Open BioModStack APK settings"
                    data-bms-mobile-shell-settings-button="true"
                    className="flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-semibold tracking-wide transition-colors"
                    style={{
                        backgroundColor: 'var(--bg-tertiary)',
                        borderColor: 'var(--border-primary)',
                        color: 'var(--text-secondary)',
                    }}
                >
                    <span aria-hidden="true">⚙</span>
                    <span>App Settings</span>
                </button>
            )}
        </>
    );
}

function MobileTopbarTools({
    showSystemMenus,
    showDevFeatures,
    onSetShowDevFeatures,
    hasHostPreflightSettings,
    onOpenHostPreflightSettings,
}: TopbarUtilityControlsProps) {
    const [isOpen, setIsOpen] = useState(false);
    const containerRef = useRef<HTMLDivElement | null>(null);

    useEffect(() => {
        if (!isOpen) {
            return;
        }

        const handlePointerDown = (event: PointerEvent) => {
            if (containerRef.current?.contains(event.target as Node)) {
                return;
            }
            setIsOpen(false);
        };
        const handleKeyDown = (event: KeyboardEvent) => {
            if (event.key === 'Escape') {
                setIsOpen(false);
            }
        };

        document.addEventListener('pointerdown', handlePointerDown);
        document.addEventListener('keydown', handleKeyDown);
        return () => {
            document.removeEventListener('pointerdown', handlePointerDown);
            document.removeEventListener('keydown', handleKeyDown);
        };
    }, [isOpen]);

    return (
        <div ref={containerRef} className="relative" data-bms-mobile-topbar-tools="true">
            <button
                type="button"
                aria-label="Open top-bar controls"
                aria-expanded={isOpen}
                onClick={() => setIsOpen((value) => !value)}
                className="flex min-h-9 items-center gap-1.5 rounded-lg border px-3 py-2 text-xs font-semibold tracking-wide transition-colors"
                style={{
                    backgroundColor: isOpen ? 'color-mix(in srgb, var(--accent-primary) 18%, transparent)' : 'var(--bg-tertiary)',
                    borderColor: isOpen ? 'var(--accent-primary)' : 'var(--border-primary)',
                    color: isOpen ? 'var(--accent-primary)' : 'var(--text-secondary)',
                }}
            >
                Controls
                <span aria-hidden="true" className="text-[10px] leading-none">{isOpen ? '▲' : '▼'}</span>
            </button>

            {isOpen && (
                <div
                    className="fixed right-2 top-14 z-[80] max-h-[calc(100vh-4rem)] w-[min(94vw,22rem)] overflow-y-auto rounded-xl border p-2 shadow-2xl backdrop-blur-md"
                    style={{
                        backgroundColor: 'color-mix(in srgb, var(--bg-secondary) 95%, transparent)',
                        borderColor: 'var(--border-primary)',
                    }}
                    data-bms-mobile-topbar-tools-panel="true"
                >
                    <div className="mb-2 flex items-center justify-between gap-2 px-1">
                        <span className="text-[11px] font-semibold uppercase tracking-[0.2em]" style={{ color: 'var(--text-muted)' }}>
                            Controls
                        </span>
                        <Button
                            variant="ghost"
                            size="xs"
                            onClick={() => setIsOpen(false)}
                            className="h-auto rounded-md px-2 py-1 text-[11px] font-medium hover:bg-white/10"
                            style={{ color: 'var(--text-secondary)' }}
                        >
                            Close
                        </Button>
                    </div>
                    <div className="grid grid-cols-1 gap-2 overflow-visible [&>div]:w-full [&>div>button]:w-full [&>div>button]:justify-center [&>button]:w-full [&>button]:justify-center">
                        <TopbarUtilityControls
                            showSystemMenus={showSystemMenus}
                            showDevFeatures={showDevFeatures}
                            onSetShowDevFeatures={onSetShowDevFeatures}
                            hasHostPreflightSettings={hasHostPreflightSettings}
                            onOpenHostPreflightSettings={() => {
                                setIsOpen(false);
                                onOpenHostPreflightSettings();
                            }}
                        />
                    </div>
                </div>
            )}
        </div>
    );
}

export interface TopHeaderProps {
    pathname: string;
    search: string;
    isMobileTopbar: boolean;
    featureState: BmsFeatureState;
    showBioXpDevFeature: boolean;
    showSystemMenus: boolean;
    showDevFeatures: boolean;
    onSetShowDevFeatures: (enabled: boolean) => void;
}

export function TopHeader({
    pathname,
    search,
    isMobileTopbar,
    featureState,
    showBioXpDevFeature,
    showSystemMenus,
    showDevFeatures,
    onSetShowDevFeatures,
}: TopHeaderProps) {
    const { hasHostPreflightSettings, openHostPreflightSettings } = useMobileShellHostControls();
    return (
        <nav
            className="backdrop-blur-sm border-b flex-shrink-0 z-50 transition-colors duration-300"
            style={{
                backgroundColor: 'var(--nav-bg)',
                borderColor: 'var(--border-primary)',
            }}
        >
            <div className="w-full px-2 sm:px-3 lg:px-4">
                <div className="flex min-w-0 flex-wrap items-center gap-2 py-2 sm:gap-3 2xl:flex-nowrap">
                    <div
                        className={isMobileTopbar
                            ? 'order-1 flex w-full items-center justify-between gap-2'
                            : 'order-1 flex w-full items-center justify-between gap-2 md:w-auto md:shrink-0 md:justify-start'}
                        data-bms-topbar-left="true"
                    >
                        <div className="flex min-w-0 items-center gap-2">
                            <DiagnosticsMenu />
                            <Link to="/" className="flex items-center shrink-0">
                                <span
                                    className="font-bold whitespace-nowrap text-[clamp(1rem,0.92rem+0.35vw,1.2rem)]"
                                    style={{ color: 'var(--accent-primary)' }}
                                >
                                    <span className="inline md:hidden">BMS</span>
                                    <span className="hidden md:inline">BioModStack</span>
                                </span>
                            </Link>
                        </div>
                        {isMobileTopbar && (
                            <MobileTopbarTools
                                showSystemMenus={showSystemMenus}
                                showDevFeatures={showDevFeatures}
                                onSetShowDevFeatures={onSetShowDevFeatures}
                                hasHostPreflightSettings={hasHostPreflightSettings}
                                onOpenHostPreflightSettings={openHostPreflightSettings}
                            />
                        )}
                    </div>

                    <PrimaryNav
                        pathname={pathname}
                        search={search}
                        isMobileTopbar={isMobileTopbar}
                        featureState={featureState}
                        showBioXpDevFeature={showBioXpDevFeature}
                    />

                    {!isMobileTopbar && (
                        <div
                            className="order-2 ml-auto flex max-w-[calc(100vw-1rem)] shrink-0 flex-wrap items-center justify-end gap-1.5 overflow-visible md:flex 2xl:order-3 2xl:max-w-full"
                            data-bms-topbar-utilities="true"
                        >
                            <TopbarUtilityControls
                                showSystemMenus={showSystemMenus}
                                showDevFeatures={showDevFeatures}
                                onSetShowDevFeatures={onSetShowDevFeatures}
                                hasHostPreflightSettings={hasHostPreflightSettings}
                                onOpenHostPreflightSettings={openHostPreflightSettings}
                            />
                        </div>
                    )}
                </div>
            </div>
        </nav>
    );
}
