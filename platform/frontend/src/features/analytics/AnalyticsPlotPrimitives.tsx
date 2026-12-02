import type React from 'react';
import { useCallback, useEffect, useRef, useState } from 'react';
import { BMS_FULLSCREEN_FLUSH, BMS_PANEL_SURFACE } from '../../components/ui/bmsStyle';

export function PlotCard({
    title,
    description,
    hasData,
    children,
    emptyMessage = 'No metric data available for this chart.',
}: {
    title: string;
    description?: string;
    hasData: boolean;
    children: React.ReactNode;
    emptyMessage?: string;
}) {
    const cardRef = useRef<HTMLDivElement | null>(null);
    const [isFullscreen, setIsFullscreen] = useState(false);
    const fullscreenPlotClass = 'h-[calc(100vh-156px)] min-h-[520px] flex flex-1 flex-col [&>[data-inspectable-plotly-frame=true]]:flex [&>[data-inspectable-plotly-frame=true]]:min-h-0 [&>[data-inspectable-plotly-frame=true]]:flex-1 [&>[data-inspectable-plotly-frame=true]]:flex-col [&_.js-plotly-plot]:!min-h-0 [&_.js-plotly-plot]:!flex-1 [&_.js-plotly-plot]:!h-full [&_.js-plotly-plot]:!w-full [&_.plotly]:!h-full [&_.plotly]:!w-full [&_.plot-container]:!h-full [&_.plot-container]:!w-full [&_.svg-container]:!h-full [&_.svg-container]:!w-full [&_.main-svg]:!h-full [&_.gl-container]:!h-full';

    const toggleFullscreen = useCallback(() => {
        if (!cardRef.current) return;
        if (document.fullscreenElement === cardRef.current) {
            void document.exitFullscreen();
            return;
        }
        if (document.fullscreenElement) {
            void document.exitFullscreen().finally(() => {
                cardRef.current?.requestFullscreen().catch(() => {});
            });
            return;
        }
        cardRef.current.requestFullscreen().catch(() => {});
    }, []);

    useEffect(() => {
        const handleFullscreenChange = () => {
            const active = document.fullscreenElement === cardRef.current;
            setIsFullscreen(active);
            setTimeout(() => window.dispatchEvent(new Event('resize')), 40);
        };
        document.addEventListener('fullscreenchange', handleFullscreenChange);
        return () => document.removeEventListener('fullscreenchange', handleFullscreenChange);
    }, []);

    return (
        <div
            ref={cardRef}
            className={`${isFullscreen ? `flex h-full w-full flex-col overflow-auto ${BMS_FULLSCREEN_FLUSH} bg-surface p-6` : `${BMS_PANEL_SURFACE} p-4`}`}
        >
            <div className="mb-3 flex items-start justify-between gap-4">
                <div>
                    <h3 className="text-sm font-semibold text-slate-100">{title}</h3>
                    {description && <p className="mt-1 text-xs leading-5 text-slate-400">{description}</p>}
                </div>
                <div className="flex items-center gap-2">
                    {!hasData && (
                        <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-0.5 text-[11px] text-amber-200">
                            No data
                        </span>
                    )}
                    {hasData && (
                        <button
                            type="button"
                            onClick={toggleFullscreen}
                            className="rounded-full border border-slate-700 bg-slate-900/80 px-2.5 py-1 text-[11px] font-medium text-slate-300 transition-colors hover:border-slate-600 hover:text-slate-100"
                            title={isFullscreen ? 'Exit fullscreen' : 'Open fullscreen'}
                        >
                            {isFullscreen ? 'Exit Fullscreen' : 'Fullscreen'}
                        </button>
                    )}
                </div>
            </div>
            {hasData ? (
                <div className={isFullscreen ? fullscreenPlotClass : ''}>
                    {children}
                </div>
            ) : (
                <div className="flex h-[300px] items-center justify-center rounded-xl border border-dashed border-slate-700 bg-slate-950/40 px-6 text-center text-sm text-slate-500">
                    {emptyMessage}
                </div>
            )}
        </div>
    );
}

export function SectionHeader({
    title,
    description,
    count,
    accentClass,
}: {
    title: string;
    description: string;
    count: number;
    accentClass: string;
}) {
    return (
        <div className="flex flex-wrap items-start justify-between gap-3">
            <div>
                <h2 className="text-base font-semibold text-slate-100">{title}</h2>
                <p className="mt-1 max-w-3xl text-sm text-slate-400">{description}</p>
            </div>
            <span className={`rounded-full border px-3 py-1 text-xs font-medium ${accentClass}`}>
                {count} designs
            </span>
        </div>
    );
}
