import { Link } from 'react-router-dom';
import type { BmsFeatureState } from '../../runtime/installFeatures';
import { DragScrollRail } from './DragScrollRail';
import {
    isPrimaryNavItemActive,
    isPrimaryNavItemVisible,
    PRIMARY_NAV_ITEMS,
    TOPBAR_NAV_ITEM_CLASSNAME,
} from './navConfig';

export interface PrimaryNavProps {
    pathname: string;
    search: string;
    isMobileTopbar: boolean;
    featureState: BmsFeatureState;
    showBioXpDevFeature: boolean;
}

export function PrimaryNav({
    pathname,
    search,
    isMobileTopbar,
    featureState,
    showBioXpDevFeature,
}: PrimaryNavProps) {
    const visibleItems = PRIMARY_NAV_ITEMS.filter((item) =>
        isPrimaryNavItemVisible(item, featureState, showBioXpDevFeature),
    );

    return (
        <DragScrollRail
            className={isMobileTopbar
                ? 'order-2 min-w-0 w-full'
                : 'order-2 min-w-0 w-full overflow-x-auto overscroll-x-contain cursor-grab active:cursor-grabbing select-none [scrollbar-width:none] [&::-webkit-scrollbar]:hidden md:order-3 2xl:order-2 2xl:w-auto 2xl:flex-1 2xl:max-w-full'}
            contentClassName={isMobileTopbar ? 'flex w-full flex-wrap items-center gap-1.5' : 'flex w-max items-center gap-1.5 pr-1'}
            data-bms-primary-nav-rail="true"
        >
            <>
                {visibleItems.map((item) => {
                    const active = isPrimaryNavItemActive(item, pathname);
                    const to = item.preserveSearch ? { pathname: item.path, search } : item.path;

                    return (
                        <Link
                            key={item.id}
                            to={to}
                            data-bms-primary-nav-active={active ? 'true' : undefined}
                            className={TOPBAR_NAV_ITEM_CLASSNAME}
                            style={{
                                backgroundColor: active
                                    ? `color-mix(in srgb, ${item.accentVar} 20%, transparent)`
                                    : 'transparent',
                                color: active ? item.accentVar : 'var(--text-secondary)',
                            }}
                            title={item.title}
                        >
                            {item.label}
                        </Link>
                    );
                })}
            </>
        </DragScrollRail>
    );
}
