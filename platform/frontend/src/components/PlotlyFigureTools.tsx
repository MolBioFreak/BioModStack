import { createContext, useContext, useEffect, useId, useMemo, useRef, useState, type CSSProperties, type ReactNode, type RefObject } from 'react';
import type { Data, Layout } from 'plotly.js';
import {
    applyFigureInspectorToPlot,
    createDefaultFigureInspectorState,
    DEFAULT_FIGURE_INSPECTOR_STATE,
    exportDpiToNumber,
    FIGURE_EXPORT_DPI_OPTIONS,
    FIGURE_PALETTE_OPTIONS,
    FIGURE_PALETTES,
    isFigureInspectorModified,
    sanitizeFigureFilename,
    type FigureExportDpi,
    type FigureInspectorState,
    type FigurePaletteId,
    type FigureScaleMode,
} from '../lib/plotlyFigureTools';

export interface ExportFigurePayload {
    data: Data[];
    layout: Partial<Layout>;
}

export interface PlotlyLabFigureContextValue {
    state: FigureInspectorState;
    registerExportFigure: (payload: ExportFigurePayload | null) => void;
    reportWarnings: (warnings: readonly string[]) => void;
}

// eslint-disable-next-line react-refresh/only-export-components
export const PlotlyLabFigureContext = createContext<PlotlyLabFigureContextValue | null>(null);

// eslint-disable-next-line react-refresh/only-export-components
export function usePlotlyLabFigureContext(): PlotlyLabFigureContextValue | null {
    return useContext(PlotlyLabFigureContext);
}

export interface PlotlyFigureToolsProps {
    figureLabel: string;
    state: FigureInspectorState;
    baseline?: FigureInspectorState;
    onChange: (next: FigureInspectorState) => void;
    onReset: () => void;
    plotContainerRef: RefObject<HTMLElement | null>;
    exportData?: Data[];
    exportLayout?: Partial<Layout>;
    getExportFigure?: () => ExportFigurePayload | null;
    warnings?: readonly string[];
    hidePalette?: boolean;
    hideScales?: boolean;
    className?: string;
}

interface PlotlyDownloadModule {
    downloadImage: (
        root: HTMLElement,
        opts: {
            format: 'svg' | 'png';
            filename: string;
            width: number;
            height: number;
            scale: number;
        },
    ) => Promise<string>;
}

interface PlotlyGraphElement extends HTMLElement {
    data?: Data[];
    layout?: Partial<Layout>;
}

const toolbarBtn =
    'rounded border border-[var(--border-color)] bg-[var(--bg-primary)] px-2 py-0.5 text-[11px] font-medium text-[var(--text-primary)] transition-colors hover:bg-[var(--bg-secondary)] disabled:opacity-50';
const fieldInput =
    'min-w-0 w-full rounded border border-[var(--border-color)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]';

function findPlotlyGraphDiv(container: HTMLElement | null): PlotlyGraphElement | null {
    if (!container) return null;
    if (container.classList.contains('js-plotly-plot')) {
        return container as PlotlyGraphElement;
    }
    return container.querySelector<PlotlyGraphElement>('.js-plotly-plot');
}

async function loadPlotlyForExport(): Promise<PlotlyDownloadModule> {
    const mod = await import('plotly.js-dist-min');
    const candidate =
        (mod as unknown as { default?: Partial<PlotlyDownloadModule> }).default ??
        (mod as unknown as Partial<PlotlyDownloadModule>);
    if (typeof candidate?.downloadImage !== 'function') {
        throw new Error('Plotly downloadImage is unavailable');
    }
    return candidate as PlotlyDownloadModule;
}

function downloadJsonBlob(filenameStem: string, payload: ExportFigurePayload): void {
    if (typeof document === 'undefined' || typeof URL === 'undefined' || typeof Blob === 'undefined') {
        return;
    }
    const serialized = JSON.stringify({ data: payload.data, layout: payload.layout }, null, 2);
    const blob = new Blob([serialized], { type: 'application/json;charset=utf-8' });
    const href = URL.createObjectURL(blob);
    const anchor = document.createElement('a');
    anchor.href = href;
    anchor.download = `${filenameStem}.plotly.json`;
    anchor.style.display = 'none';
    document.body.appendChild(anchor);
    anchor.click();
    anchor.remove();
    if (typeof URL.revokeObjectURL === 'function') {
        URL.revokeObjectURL(href);
    }
}

export function PlotlyFigureTools({
    figureLabel,
    state,
    baseline = DEFAULT_FIGURE_INSPECTOR_STATE,
    onChange,
    onReset,
    plotContainerRef,
    exportData,
    exportLayout,
    getExportFigure,
    warnings = [],
    hidePalette = false,
    hideScales = false,
    className = '',
}: PlotlyFigureToolsProps) {
    const [open, setOpen] = useState(false);
    const [exporting, setExporting] = useState<'svg' | 'png' | 'json' | null>(null);
    const [exportStatus, setExportStatus] = useState<string | null>(null);
    const drawerId = useId();

    const modified = isFigureInspectorModified(state, baseline);
    const dpiNumber = exportDpiToNumber(state.exportDpi);
    const activePalette = state.palette !== 'default' ? FIGURE_PALETTES[state.palette] : null;
    const filenameStem = sanitizeFigureFilename(state.title.trim() || figureLabel);

    const update = (patch: Partial<FigureInspectorState>) => {
        onChange({ ...state, ...patch });
    };

    const handleExportImage = async (format: 'svg' | 'png') => {
        const graphDiv = findPlotlyGraphDiv(plotContainerRef.current);
        if (!graphDiv) {
            setExportStatus('Chart is not ready for export');
            return;
        }
        setExporting(format);
        setExportStatus(null);
        try {
            const Plotly = await loadPlotlyForExport();
            const scale = format === 'png' ? state.exportDpi : 1;
            const filename = format === 'png' ? `${filenameStem}-${dpiNumber}dpi` : filenameStem;
            await Plotly.downloadImage(graphDiv, {
                format,
                filename,
                width: 1200,
                height: 760,
                scale,
            });
            setExportStatus(format === 'png' ? `PNG (${dpiNumber} DPI) exported` : 'SVG exported');
        } catch (err: unknown) {
            setExportStatus(err instanceof Error ? err.message : `${format.toUpperCase()} export failed`);
        } finally {
            setExporting(null);
        }
    };

    const handleExportJson = () => {
        setExporting('json');
        setExportStatus(null);
        try {
            const fromGetter = getExportFigure?.();
            let payload: ExportFigurePayload | null = fromGetter ?? null;
            if (!payload && exportData !== undefined) {
                payload = { data: exportData, layout: exportLayout ?? {} };
            }
            if (!payload) {
                const graphDiv = findPlotlyGraphDiv(plotContainerRef.current);
                if (graphDiv && Array.isArray(graphDiv.data)) {
                    payload = { data: graphDiv.data, layout: graphDiv.layout ?? {} };
                }
            }
            if (!payload) {
                setExportStatus('Chart data unavailable for JSON export');
                return;
            }
            downloadJsonBlob(filenameStem, payload);
            setExportStatus('Plotly JSON exported');
        } catch (err: unknown) {
            setExportStatus(err instanceof Error ? err.message : 'JSON export failed');
        } finally {
            setExporting(null);
        }
    };

    return (
        <div
            className={`min-w-0 ${className}`.trim()}
            data-plotly-figure-tools='true'
        >
            <div className='mb-1.5 flex flex-wrap items-center justify-between gap-1.5'>
                <div className='flex flex-wrap items-center gap-1.5'>
                    <button
                        type='button'
                        aria-expanded={open}
                        aria-controls={drawerId}
                        onClick={() => setOpen((prev) => !prev)}
                        className={`${toolbarBtn} ${open ? 'bg-[var(--bg-secondary)] ring-1 ring-[var(--border-color)]' : ''}`.trim()}
                    >
                        Customize
                    </button>
                    {modified && (
                        <span
                            data-figure-modified='true'
                            className='rounded border border-[var(--border-color)] bg-[var(--bg-primary)] px-1.5 py-0.5 text-[10px] text-[var(--text-secondary)]'
                        >
                            Customized
                        </span>
                    )}
                    {exportStatus && (
                        <span role='status' className='text-[11px] text-[var(--text-secondary)]'>
                            {exportStatus}
                        </span>
                    )}
                </div>
                <div
                    className='flex flex-wrap items-center gap-1'
                    role='group'
                    aria-label={`Export ${figureLabel}`}
                >
                    <button
                        type='button'
                        className={toolbarBtn}
                        disabled={exporting !== null}
                        onClick={() => void handleExportImage('svg')}
                    >
                        SVG
                    </button>
                    <button
                        type='button'
                        className={toolbarBtn}
                        disabled={exporting !== null}
                        onClick={() => void handleExportImage('png')}
                    >
                        {`PNG (${dpiNumber} DPI)`}
                    </button>
                    <button
                        type='button'
                        className={toolbarBtn}
                        disabled={exporting !== null}
                        onClick={handleExportJson}
                    >
                        JSON
                    </button>
                </div>
            </div>

            {warnings.length > 0 && (
                <div
                    role='note'
                    data-figure-warning='true'
                    className='mb-1.5 flex flex-wrap items-center gap-1.5 rounded border border-[var(--border-color)] bg-[var(--bg-primary)] px-2 py-1 text-[11px] text-[var(--text-primary)]'
                >
                    <span className='rounded border border-[var(--border-color)] bg-[var(--bg-secondary)] px-1.5 py-0.5 font-semibold text-amber-500'>
                        Scale warning
                    </span>
                    <span className='text-[var(--text-secondary)]'>{warnings.join(' ')}</span>
                </div>
            )}

            {open && (
                <div
                    id={drawerId}
                    role='region'
                    aria-label={`Figure customization: ${figureLabel}`}
                    data-figure-inspector-drawer='true'
                    className='mb-2 rounded-md border border-[var(--border-color)] bg-[var(--bg-primary)] p-2.5 text-xs text-[var(--text-primary)]'
                >
                    <div className='grid min-w-0 grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4'>
                        <label className='flex min-w-0 flex-col gap-1'>
                            <span className='text-[11px] text-[var(--text-secondary)]'>Title</span>
                            <input
                                type='text'
                                aria-label='Figure title'
                                placeholder={figureLabel}
                                value={state.title}
                                onChange={(event) => update({ title: event.target.value })}
                                className={fieldInput}
                            />
                        </label>
                        <label className='flex min-w-0 flex-col gap-1'>
                            <span className='text-[11px] text-[var(--text-secondary)]'>Subtitle</span>
                            <input
                                type='text'
                                aria-label='Figure subtitle'
                                placeholder='Optional subtitle'
                                value={state.subtitle}
                                onChange={(event) => update({ subtitle: event.target.value })}
                                className={fieldInput}
                            />
                        </label>
                        <label className='flex min-w-0 flex-col gap-1'>
                            <span className='text-[11px] text-[var(--text-secondary)]'>X label</span>
                            <input
                                type='text'
                                aria-label='X-axis label'
                                placeholder='Default X label'
                                value={state.xLabel}
                                onChange={(event) => update({ xLabel: event.target.value })}
                                className={fieldInput}
                            />
                        </label>
                        <label className='flex min-w-0 flex-col gap-1'>
                            <span className='text-[11px] text-[var(--text-secondary)]'>Y label</span>
                            <input
                                type='text'
                                aria-label='Y-axis label'
                                placeholder='Default Y label'
                                value={state.yLabel}
                                onChange={(event) => update({ yLabel: event.target.value })}
                                className={fieldInput}
                            />
                        </label>
                        {!hideScales && (
                            <label className='flex min-w-0 flex-col gap-1'>
                                <span className='text-[11px] text-[var(--text-secondary)]'>X scale</span>
                                <select
                                    aria-label='X-axis scale'
                                    value={state.xScale}
                                    onChange={(event) => update({ xScale: event.target.value as FigureScaleMode })}
                                    className={fieldInput}
                                >
                                    <option value='linear'>Linear</option>
                                    <option value='log'>Log10</option>
                                </select>
                            </label>
                        )}
                        {!hideScales && (
                            <label className='flex min-w-0 flex-col gap-1'>
                                <span className='text-[11px] text-[var(--text-secondary)]'>Y scale</span>
                                <select
                                    aria-label='Y-axis scale'
                                    value={state.yScale}
                                    onChange={(event) => update({ yScale: event.target.value as FigureScaleMode })}
                                    className={fieldInput}
                                >
                                    <option value='linear'>Linear</option>
                                    <option value='log'>Log10</option>
                                </select>
                            </label>
                        )}
                        {!hidePalette && (
                            <label className='flex min-w-0 flex-col gap-1'>
                                <span className='text-[11px] text-[var(--text-secondary)]'>Palette</span>
                                <select
                                    aria-label='Figure palette'
                                    value={state.palette}
                                    onChange={(event) => update({ palette: event.target.value as FigurePaletteId })}
                                    className={fieldInput}
                                >
                                    {FIGURE_PALETTE_OPTIONS.map((opt) => (
                                        <option key={opt.value} value={opt.value}>
                                            {opt.label}
                                        </option>
                                    ))}
                                </select>
                                {activePalette && (
                                    <span className='mt-0.5 flex gap-1' aria-hidden='true'>
                                        {activePalette.colors.slice(0, 6).map((hex, idx) => (
                                            <span
                                                key={`${activePalette.id}-${idx}`}
                                                className='h-1.5 flex-1 rounded-sm'
                                                style={{ backgroundColor: hex }}
                                            />
                                        ))}
                                    </span>
                                )}
                            </label>
                        )}
                        <label className='flex min-w-0 flex-col gap-1'>
                            <span className='text-[11px] text-[var(--text-secondary)]'>
                                Font size ({state.fontSize}px)
                            </span>
                            <input
                                type='range'
                                aria-label='Font size'
                                min={10}
                                max={18}
                                step={1}
                                value={state.fontSize}
                                onChange={(event) => update({ fontSize: Number(event.target.value) })}
                                className='w-full accent-[var(--text-primary)]'
                            />
                        </label>
                        <label className='flex min-w-0 flex-col gap-1'>
                            <span className='text-[11px] text-[var(--text-secondary)]'>Export DPI</span>
                            <select
                                aria-label='Export DPI'
                                value={state.exportDpi}
                                onChange={(event) => update({ exportDpi: Number(event.target.value) as FigureExportDpi })}
                                className={fieldInput}
                            >
                                {FIGURE_EXPORT_DPI_OPTIONS.map((opt) => (
                                    <option key={opt.value} value={opt.value}>
                                        {opt.label}
                                    </option>
                                ))}
                            </select>
                        </label>
                    </div>
                    <div className='mt-2 flex items-center justify-end gap-2 border-t border-[var(--border-color)] pt-2'>
                        <button
                            type='button'
                            onClick={onReset}
                            disabled={!modified}
                            className={toolbarBtn}
                        >
                            Reset
                        </button>
                    </div>
                </div>
            )}
        </div>
    );
}

export interface InspectablePlotlyFrameProps {
    figureLabel: string;
    data: Data[];
    layout?: Partial<Layout>;
    disableFigureTools?: boolean;
    hidePalette?: boolean;
    hideScales?: boolean;
    className?: string;
    style?: CSSProperties;
    role?: string;
    ariaLabel?: string;
    children: (applied: {
        data: Data[];
        layout: Partial<Layout>;
        warnings: string[];
    }) => ReactNode;
}

const EMPTY_LAYOUT: Partial<Layout> = {};

/** Wraps any Plotly renderer (eager or lazy) with ephemeral Figure Inspector controls and SVG/PNG/JSON export. */
export function InspectablePlotlyFrame({
    figureLabel,
    data,
    layout,
    disableFigureTools = false,
    hidePalette = false,
    hideScales,
    className = "",
    style,
    role,
    ariaLabel,
    children,
}: InspectablePlotlyFrameProps) {
    const host = useRef<HTMLDivElement>(null);
    const labContext = usePlotlyLabFigureContext();
    const baseLayout = layout ?? EMPTY_LAYOUT;
    const baselineState = useMemo<FigureInspectorState>(
        () =>
            createDefaultFigureInspectorState({
                xScale: baseLayout.xaxis?.type === "log" ? "log" : "linear",
                yScale: baseLayout.yaxis?.type === "log" ? "log" : "linear",
            }),
        [baseLayout.xaxis?.type, baseLayout.yaxis?.type],
    );
    const [localFigureState, setLocalFigureState] = useState<FigureInspectorState>(() => baselineState);
    const isManagedByLab = Boolean(labContext) && !disableFigureTools;
    const activeFigureState = isManagedByLab && labContext ? labContext.state : localFigureState;
    const applied = useMemo(
        () =>
            disableFigureTools
                ? { data, layout: baseLayout, warnings: [] as string[] }
                : applyFigureInspectorToPlot(data, baseLayout, activeFigureState),
        [disableFigureTools, data, baseLayout, activeFigureState],
    );
    const effectiveHideScales = useMemo(
        () => hideScales ?? (data.length > 0 && data.every((trace) => trace.type === "pie")),
        [hideScales, data],
    );

    useEffect(() => {
        if (!isManagedByLab || !labContext) return;
        labContext.registerExportFigure({ data: applied.data, layout: applied.layout });
        labContext.reportWarnings(applied.warnings);
        return () => {
            labContext.registerExportFigure(null);
            labContext.reportWarnings([]);
        };
    }, [isManagedByLab, labContext, applied.data, applied.layout, applied.warnings]);

    return (
        <div
            ref={host}
            role={role}
            aria-label={ariaLabel}
            data-inspectable-plotly-frame="true"
            className={`min-w-0 ${className}`.trim()}
            style={style}
        >
            {!disableFigureTools && !isManagedByLab && (
                <PlotlyFigureTools
                    figureLabel={figureLabel}
                    state={localFigureState}
                    baseline={baselineState}
                    onChange={setLocalFigureState}
                    onReset={() => setLocalFigureState(baselineState)}
                    plotContainerRef={host}
                    exportData={applied.data}
                    exportLayout={applied.layout}
                    warnings={applied.warnings}
                    hidePalette={hidePalette}
                    hideScales={effectiveHideScales}
                />
            )}
            {children(applied)}
        </div>
    );
}
