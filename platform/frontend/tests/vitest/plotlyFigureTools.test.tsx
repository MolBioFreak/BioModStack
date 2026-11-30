// @vitest-environment jsdom
import { readdirSync, readFileSync } from 'node:fs';
import { relative, resolve, sep } from 'node:path';
import React, { act, Suspense } from 'react';
import { createRoot } from 'react-dom/client';
import type { Data, Layout } from 'plotly.js';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
    applyFigureInspectorToPlot,
    createDefaultFigureInspectorState,
    FIGURE_PALETTE_IDS,
    FIGURE_PALETTES,
    getFigurePaletteColorscale,
    sanitizeFigureFilename,
} from '../../src/lib/plotlyFigureTools';
import { CohortPlot } from '../../src/components/CohortAnalytics';
import { ConfidenceProfile } from '../../src/components/ConfidenceProfile';
import { EmbeddedNativePae } from '../../src/components/EmbeddedNativePae';
import { InspectablePlot } from '../../src/components/InspectablePlot';
import { InspectablePlotlyFrame } from '../../src/components/PlotlyFigureTools';
import { PlotlyLab } from '../../src/components/PlotlyLab';
import Plot from 'react-plotly.js';

const { renderedPlots, downloadImageMock } = vi.hoisted(() => ({
    renderedPlots: [] as Array<{ data: Data[]; layout: Partial<Layout>; config: any; onClick?: any; onSelected?: any }>,
    downloadImageMock: vi.fn(async () => 'data:image/svg+xml;base64,'),
}));

vi.mock('react-plotly.js', () => ({
    default: (props: any) => {
        renderedPlots.push(props);
        return <div className='js-plotly-plot' data-testid='mock-plotly' />;
    },
}));

vi.mock('plotly.js-dist-min', () => ({
    default: { downloadImage: downloadImageMock },
    downloadImage: downloadImageMock,
}));

Object.defineProperty(globalThis, 'IS_REACT_ACT_ENVIRONMENT', { configurable: true, value: true });
Object.assign(globalThis, {
    React,
    ResizeObserver: class {
        observe() {}
        unobserve() {}
        disconnect() {}
    },
});

function deepFreeze<T>(value: T): T {
    if (value && typeof value === 'object') {
        Object.freeze(value);
        for (const prop of Object.values(value as Record<string, unknown>)) {
            deepFreeze(prop);
        }
    }
    return value;
}

function setInputValue(el: HTMLInputElement, value: string): void {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    setter?.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
}

function setSelectValue(el: HTMLSelectElement, value: string): void {
    el.value = value;
    el.dispatchEvent(new Event('change', { bubbles: true }));
}

function findByAriaLabel<T extends HTMLElement>(container: HTMLElement, label: string, tag?: string): T | null {
    const selector = tag ? `${tag}[aria-label]` : '[aria-label]';
    const match = Array.from(container.querySelectorAll<T>(selector)).find(
        (el) => el.getAttribute('aria-label') === label,
    );
    return match ?? null;
}

function findAllByAriaLabel<T extends HTMLElement>(container: HTMLElement, label: string, tag?: string): T[] {
    const selector = tag ? `${tag}[aria-label]` : '[aria-label]';
    return Array.from(container.querySelectorAll<T>(selector)).filter(
        (el) => el.getAttribute('aria-label') === label,
    );
}

function findButton(container: HTMLElement, text: string): HTMLButtonElement {
    const match = Array.from(container.querySelectorAll('button')).find(
        (btn) => btn.textContent?.trim() === text,
    );
    expect(match, `expected button '${text}'`).toBeTruthy();
    return match as HTMLButtonElement;
}

async function readBlobText(blob: Blob): Promise<string> {
    if (typeof blob.text === 'function') {
        return blob.text();
    }
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result));
        reader.onerror = () => reject(reader.error);
        reader.readAsText(blob);
    });
}

describe('plotlyFigureTools library', () => {
    it('sanitizes filenames into safe lowercase stems', () => {
        expect(sanitizeFigureFilename('Candidate scatter: Length (aa) vs dSASA!')).toBe(
            'candidate-scatter-length-aa-vs-dsasa',
        );
        expect(sanitizeFigureFilename('   ---   ')).toBe('bms-figure');
        expect(sanitizeFigureFilename('')).toBe('bms-figure');
        expect(sanitizeFigureFilename('A'.repeat(120)).length).toBeLessThanOrEqual(64);
    });

    it('applies title, subtitle, axis labels, and font size safely with HTML escaping', () => {
        const data: Data[] = [{ type: 'scatter', mode: 'markers', x: [1, 2], y: [3, 4] }];
        const layout: Partial<Layout> = {
            xaxis: { title: { text: 'Original X', font: { size: 11 } } },
            yaxis: { title: { text: 'Original Y', font: { size: 11 } } },
            margin: { l: 50, r: 20, t: 20, b: 50 },
        };
        const state = createDefaultFigureInspectorState({
            title: 'Binder <Score> & Yield',
            subtitle: 'Round 2 Cohort',
            xLabel: 'Interface pAE (A)',
            yLabel: 'iPTM > 0.8',
            fontSize: 16,
        });

        const result = applyFigureInspectorToPlot(data, layout, state);
        expect(result.warnings).toEqual([]);
        expect((result.layout.title as any).text).toBe(
            'Binder &lt;Score&gt; &amp; Yield<br><sup>Round 2 Cohort</sup>',
        );
        expect((result.layout.title as any).font.size).toBe(18);
        expect((result.layout.xaxis as any).title.text).toBe('Interface pAE (A)');
        expect((result.layout.xaxis as any).title.font.size).toBe(16);
        expect((result.layout.yaxis as any).title.text).toBe('iPTM &gt; 0.8');
        expect((result.layout.font as any).size).toBe(16);
        expect((result.layout.margin as any).t).toBeGreaterThanOrEqual(64);
    });

    it('applies all 6 colorblind-safe palettes to discrete, bar, pie, continuous marker, and heatmap traces', () => {
        for (const paletteId of FIGURE_PALETTE_IDS) {
            const spec = FIGURE_PALETTES[paletteId];
            const discreteData: Data[] = [
                { type: 'scatter', mode: 'markers', x: [1, 2], y: [3, 4], marker: { color: '#3b82f6' } },
                { type: 'scatter', mode: 'lines+markers', x: [1, 2], y: [5, 6] },
                { type: 'scatter', mode: 'markers', name: 'Color unavailable', x: [3], y: [7], marker: { color: '#94a3b8' } },
            ];
            const discreteRes = applyFigureInspectorToPlot(
                discreteData,
                {},
                createDefaultFigureInspectorState({ palette: paletteId }),
            );
            expect((discreteRes.data[0] as any).marker.color).toBe(spec.colors[0]);
            expect((discreteRes.data[1] as any).marker.color).toBe(spec.colors[1]);
            expect((discreteRes.data[1] as any).line.color).toBe(spec.colors[1]);
            expect((discreteRes.data[2] as any).marker.color).toBe('#94a3b8');
            expect(discreteRes.layout.colorway).toEqual([...spec.colors]);

            const barAndPieData: Data[] = [
                {
                    type: 'bar',
                    x: ['A', 'B', 'C'],
                    y: [1, 2, 3],
                    marker: { color: ['#3b82f6', '#14b8a6', '#3b82f6'] },
                },
                {
                    type: 'pie',
                    labels: ['Coil', 'Helix', 'Strand'],
                    values: [0.3, 0.5, 0.2],
                },
            ];
            const barPieRes = applyFigureInspectorToPlot(
                barAndPieData,
                {},
                createDefaultFigureInspectorState({ palette: paletteId }),
            );
            expect((barPieRes.data[0] as any).marker.color).toEqual([
                spec.colors[0],
                spec.colors[1],
                spec.colors[0],
            ]);
            expect((barPieRes.data[1] as any).marker.colors.slice(0, 3)).toEqual(spec.colors.slice(0, 3));

            const continuousData: Data[] = [
                {
                    type: 'heatmap',
                    x: ['M1', 'M2'],
                    y: ['M1', 'M2'],
                    z: [[1, -0.5], [-0.5, 1]],
                    zmin: -1,
                    zmax: 1,
                    zmid: 0,
                    colorscale: 'RdBu',
                },
                {
                    type: 'scatter',
                    mode: 'markers',
                    x: [1, 2],
                    y: [2, 3],
                    marker: { color: [0.2, 0.9], colorscale: 'Viridis', showscale: true },
                },
            ];
            const continuousRes = applyFigureInspectorToPlot(
                continuousData,
                {},
                createDefaultFigureInspectorState({ palette: paletteId }),
            );
            expect((continuousRes.data[0] as any).colorscale).toEqual(
                getFigurePaletteColorscale(paletteId, true),
            );
            expect((continuousRes.data[1] as any).marker.color).toEqual([0.2, 0.9]);
            expect((continuousRes.data[1] as any).marker.colorscale).toEqual(
                getFigurePaletteColorscale(paletteId, false),
            );
        }
    });

    it('guards log scale for positive, mixed non-positive, all non-positive, and categorical axes without NaN', () => {
        const positive = applyFigureInspectorToPlot(
            [{ type: 'scatter', x: [1, 10, 100], y: [0.1, 1, 10] }],
            { yaxis: { rangemode: 'tozero', range: [0, 10] } },
            createDefaultFigureInspectorState({ xScale: 'log', yScale: 'log' }),
        );
        expect(positive.warnings).toEqual([]);
        expect((positive.layout.xaxis as any).type).toBe('log');
        expect((positive.layout.yaxis as any).type).toBe('log');
        expect((positive.layout.yaxis as any).rangemode).toBeUndefined();
        expect((positive.layout.yaxis as any).range).toBeUndefined();

        const mixed = applyFigureInspectorToPlot(
            [{ type: 'scatter', x: [-2, 0, 5, 20], y: [1, 2, 3, 4], customdata: ['a', 'b', 'c', 'd'] }],
            {},
            createDefaultFigureInspectorState({ xScale: 'log' }),
        );
        expect(mixed.warnings.length).toBe(1);
        expect(mixed.warnings[0]).toContain('omitted 2 non-positive values');
        expect((mixed.layout.xaxis as any).type).toBe('log');
        expect((mixed.data[0] as any).x).toEqual([null, null, 5, 20]);
        expect((mixed.data[0] as any).customdata).toEqual(['a', 'b', 'c', 'd']);
        expect((mixed.data[0] as any).x.some((v: unknown) => Number.isNaN(v))).toBe(false);

        const allNonPositive = applyFigureInspectorToPlot(
            [{ type: 'scatter', x: [1, 2, 3], y: [-5, 0, -1] }],
            {},
            createDefaultFigureInspectorState({ yScale: 'log' }),
        );
        expect(allNonPositive.warnings.length).toBe(1);
        expect(allNonPositive.warnings[0]).toContain('no positive values');
        expect((allNonPositive.layout.yaxis as any).type).toBe('linear');
        expect((allNonPositive.data[0] as any).y).toEqual([-5, 0, -1]);

        const categorical = applyFigureInspectorToPlot(
            [{ type: 'bar', x: ['Design A', 'Design B'], y: [10, 20] }],
            { xaxis: { type: 'category' } },
            createDefaultFigureInspectorState({ xScale: 'log', yScale: 'log' }),
        );
        expect(categorical.warnings).toHaveLength(1);
        expect(categorical.warnings[0]).toContain('categorical');
        expect((categorical.layout.xaxis as any).type).toBe('category');
        expect((categorical.layout.yaxis as any).type).toBe('log');
    });

    it('does not mutate deeply frozen input data or layout', () => {
        const frozenData = deepFreeze<Data[]>([
            {
                type: 'scatter',
                mode: 'lines+markers',
                x: [0, 2, 4],
                y: [1, 10, 100],
                marker: { color: '#3b82f6', size: 8 },
                line: { color: '#3b82f6', width: 2 },
            },
        ]);
        const frozenLayout = deepFreeze<Partial<Layout>>({
            title: { text: 'Initial' },
            font: { color: '#ffffff', size: 11 },
            margin: { l: 40, r: 20, t: 20, b: 40 },
            xaxis: { title: { text: 'Raw X', font: { size: 11 } } },
            yaxis: { title: { text: 'Raw Y', font: { size: 11 } } },
        });

        const res = applyFigureInspectorToPlot(
            frozenData,
            frozenLayout,
            createDefaultFigureInspectorState({
                title: 'Updated',
                subtitle: 'Sub',
                xLabel: 'New X',
                yLabel: 'New Y',
                xScale: 'log',
                yScale: 'log',
                palette: 'okabe-ito',
                fontSize: 15,
            }),
        );

        expect(res.data).not.toBe(frozenData);
        expect(res.layout).not.toBe(frozenLayout);
        expect((frozenData[0] as any).x).toEqual([0, 2, 4]);
        expect((frozenData[0] as any).marker.color).toBe('#3b82f6');
        expect((frozenLayout.xaxis as any).title.text).toBe('Raw X');
        expect((res.data[0] as any).x).toEqual([null, 2, 4]);
        expect((res.data[0] as any).marker.color).toBe('#0072B2');
    });

    it('applies labels and scales onto 3D scene axes without adding 2D axes', () => {
        const res = applyFigureInspectorToPlot(
            [{ type: 'scatter3d', x: [1, 10], y: [2, 20], z: [3, 30] }],
            { scene: { xaxis: { title: { text: 'X' } }, yaxis: { title: { text: 'Y' } }, zaxis: { title: { text: 'Z' } } } },
            createDefaultFigureInspectorState({ xLabel: 'Log X', yScale: 'log' }),
        );
        expect(res.layout.xaxis).toBeUndefined();
        expect(res.layout.yaxis).toBeUndefined();
        expect((res.layout.scene as any).xaxis.title.text).toBe('Log X');
        expect((res.layout.scene as any).yaxis.type).toBe('log');
    });
});

describe('CohortPlot and PlotlyLab figure tools UI', () => {
    let host: HTMLDivElement;
    let root: ReturnType<typeof createRoot> | null = null;
    let createdBlobs: Map<string, Blob>;
    let clickedDownloads: Array<{ href: string; download: string }>;

    beforeEach(() => {
        renderedPlots.length = 0;
        downloadImageMock.mockClear();
        createdBlobs = new Map();
        clickedDownloads = [];
        host = document.createElement('div');
        document.body.appendChild(host);
        root = createRoot(host);

        vi.spyOn(URL, 'createObjectURL').mockImplementation((obj: Blob | MediaSource) => {
            const url = `blob:figure-test-${createdBlobs.size}`;
            createdBlobs.set(url, obj as Blob);
            return url;
        });
        vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
            clickedDownloads.push({ href: this.href, download: this.download });
        });
    });

    afterEach(async () => {
        if (root) {
            await act(async () => root!.unmount());
            root = null;
        }
        host.remove();
        vi.restoreAllMocks();
    });

    async function mount(node: React.ReactNode) {
        await act(async () => {
            root!.render(node);
        });
    }

    it('renders CohortPlot collapsed by default, updates live layout/data, shows log warning, and resets cleanly', async () => {
        const onClick = vi.fn();
        const onSelected = vi.fn();
        const data: Data[] = [
            { type: 'scatter', mode: 'markers', x: [0, 5, 25], y: [2, 8, 32], marker: { color: '#3b82f6' } },
        ];
        const layout: Partial<Layout> = {
            xaxis: { title: { text: 'Original X' } },
            yaxis: { title: { text: 'Original Y' } },
        };

        await mount(
            <CohortPlot
                label='Candidate scatter: Length vs Score'
                data={data}
                layout={layout}
                onClick={onClick}
                onSelected={onSelected}
            />,
        );

        const customizeBtn = findButton(host, 'Customize');
        expect(customizeBtn.getAttribute('aria-expanded')).toBe('false');
        expect(host.querySelector('[data-figure-inspector-drawer]')).toBeNull();
        expect(findButton(host, 'SVG')).toBeTruthy();
        expect(findButton(host, 'PNG (300 DPI)')).toBeTruthy();
        expect(findButton(host, 'JSON')).toBeTruthy();

        const initialPlot = renderedPlots.at(-1)!;
        expect((initialPlot.layout.xaxis as any).title.text).toBe('Original X');
        expect(initialPlot.onClick).toBe(onClick);
        expect(initialPlot.onSelected).toBe(onSelected);

        await act(async () => customizeBtn.click());
        expect(customizeBtn.getAttribute('aria-expanded')).toBe('true');
        expect(host.querySelector('[data-figure-inspector-drawer]')).not.toBeNull();

        await act(async () => {
            setInputValue(findByAriaLabel<HTMLInputElement>(host, 'Figure title', 'input')!, 'Publication Scatter');
            setInputValue(findByAriaLabel<HTMLInputElement>(host, 'Figure subtitle', 'input')!, 'n = 3 candidates');
            setInputValue(findByAriaLabel<HTMLInputElement>(host, 'X-axis label', 'input')!, 'Length (aa)');
            setInputValue(findByAriaLabel<HTMLInputElement>(host, 'Y-axis label', 'input')!, 'Binding Score');
            setSelectValue(findByAriaLabel<HTMLSelectElement>(host, 'X-axis scale', 'select')!, 'log');
            setSelectValue(findByAriaLabel<HTMLSelectElement>(host, 'Figure palette', 'select')!, 'okabe-ito');
            setInputValue(findByAriaLabel<HTMLInputElement>(host, 'Font size', 'input')!, '15');
            setSelectValue(findByAriaLabel<HTMLSelectElement>(host, 'Export DPI', 'select')!, '2');
        });

        const updatedPlot = renderedPlots.at(-1)!;
        expect((updatedPlot.layout.title as any).text).toBe('Publication Scatter<br><sup>n = 3 candidates</sup>');
        expect((updatedPlot.layout.xaxis as any).title.text).toBe('Length (aa)');
        expect((updatedPlot.layout.yaxis as any).title.text).toBe('Binding Score');
        expect((updatedPlot.layout.xaxis as any).type).toBe('log');
        expect((updatedPlot.data[0] as any).x).toEqual([null, 5, 25]);
        expect((updatedPlot.data[0] as any).marker.color).toBe('#0072B2');
        expect((updatedPlot.layout.font as any).size).toBe(15);
        expect(findButton(host, 'PNG (200 DPI)')).toBeTruthy();
        expect(host.querySelector('[data-figure-warning]')?.textContent).toContain('omitted 1 non-positive value');

        await act(async () => findButton(host, 'Reset').click());
        const resetPlot = renderedPlots.at(-1)!;
        expect((resetPlot.layout.xaxis as any).title.text).toBe('Original X');
        expect((resetPlot.data[0] as any).x).toEqual([0, 5, 25]);
        expect((resetPlot.data[0] as any).marker.color).toBe('#3b82f6');
        expect(host.querySelector('[data-figure-warning]')).toBeNull();
        expect(findButton(host, 'PNG (300 DPI)')).toBeTruthy();
    });

    it('exports SVG, 300-DPI PNG, and Plotly JSON from CohortPlot', async () => {
        const data: Data[] = [{ type: 'scatter', x: [1, 2], y: [3, 4] }];
        const layout: Partial<Layout> = { xaxis: { title: { text: 'Metric X' } } };

        await mount(<CohortPlot label='Export Demo Plot' data={data} layout={layout} />);

        const graphDiv = host.querySelector('.js-plotly-plot');
        expect(graphDiv).not.toBeNull();

        await act(async () => {
            findButton(host, 'SVG').click();
            await Promise.resolve();
        });
        expect(downloadImageMock).toHaveBeenCalledWith(graphDiv, {
            format: 'svg',
            filename: 'export-demo-plot',
            width: 1200,
            height: 760,
            scale: 1,
        });

        await act(async () => {
            findButton(host, 'PNG (300 DPI)').click();
            await Promise.resolve();
        });
        expect(downloadImageMock).toHaveBeenCalledWith(graphDiv, {
            format: 'png',
            filename: 'export-demo-plot-300dpi',
            width: 1200,
            height: 760,
            scale: 3,
        });

        await act(async () => {
            findButton(host, 'JSON').click();
        });
        expect(clickedDownloads).toHaveLength(1);
        expect(clickedDownloads[0].download).toBe('export-demo-plot.plotly.json');
        const blob = createdBlobs.get(clickedDownloads[0].href);
        expect(blob).toBeDefined();
        const parsed = JSON.parse(await readBlobText(blob!));
        expect(parsed.data).toHaveLength(1);
        expect(parsed.data[0].x).toEqual([1, 2]);
        expect(parsed.layout.xaxis.title.text).toBe('Metric X');
    });

    it('respects disableFigureTools on CohortPlot', async () => {
        await mount(
            <CohortPlot
                label='Plain Plot'
                data={[{ type: 'scatter', x: [1], y: [2] }]}
                layout={{}}
                disableFigureTools
            />,
        );
        expect(host.querySelector('[data-plotly-figure-tools]')).toBeNull();
        expect(renderedPlots).toHaveLength(1);
    });

    it('integrates into PlotlyLab without duplicating 2D/3D or palette controls for both CohortPlot and direct Plot children', async () => {
        const axes = {
            x: 'len',
            y: 'score',
            z: 'rog',
            color: '',
            onX: vi.fn(),
            onY: vi.fn(),
            onZ: vi.fn(),
            onColor: vi.fn(),
        };
        const getLabel = (k: string) => ({ len: 'Length', score: 'Score', rog: 'RoG' }[k] ?? k);

        await mount(
            <PlotlyLab
                keys={['len', 'score', 'rog']}
                getMetricLabel={getLabel}
                palette='Viridis'
                onPalette={vi.fn()}
                reverse={false}
                onReverse={vi.fn()}
                axes2d={axes}
                axes3d={axes}
                plot2d={
                    <article>
                        <CohortPlot
                            label='Lab 2D'
                            data={[{ type: 'scatter', x: [1, 10], y: [2, 20] }]}
                            layout={{ xaxis: { title: { text: 'Length' } }, yaxis: { title: { text: 'Score' } } }}
                        />
                    </article>
                }
                plot3d={
                    <article>
                        <CohortPlot
                            label='Lab 3D'
                            data={[{ type: 'scatter3d', x: [1, 10], y: [2, 20], z: [3, 30] }]}
                            layout={{ scene: { xaxis: { title: { text: 'Length' } } } }}
                        />
                    </article>
                }
            />,
        );

        expect(host.querySelectorAll('[data-plotly-figure-tools]')).toHaveLength(1);
        await act(async () => findButton(host, 'Customize').click());
        expect(findByAriaLabel(host, 'Figure palette', 'select')).toBeNull();
        expect(findAllByAriaLabel(host, 'Custom chart palette', 'select')).toHaveLength(1);
        expect(findAllByAriaLabel(host, 'Custom chart view', 'select')).toHaveLength(1);

        await act(async () => {
            setInputValue(findByAriaLabel<HTMLInputElement>(host, 'Figure title', 'input')!, 'Custom Lab Figure');
            setSelectValue(findByAriaLabel<HTMLSelectElement>(host, 'Y-axis scale', 'select')!, 'log');
        });
        const labCohortPlot = renderedPlots.at(-1)!;
        expect((labCohortPlot.layout.title as any).text).toBe('Custom Lab Figure');
        expect((labCohortPlot.layout.yaxis as any).type).toBe('log');

        await act(async () => findButton(host, 'JSON').click());
        expect(clickedDownloads).toHaveLength(1);
        const labJson = JSON.parse(await readBlobText(createdBlobs.get(clickedDownloads[0].href)!));
        expect(labJson.layout.title.text).toBe('Custom Lab Figure');
        expect(labJson.layout.yaxis.type).toBe('log');

        renderedPlots.length = 0;
        await mount(
            <PlotlyLab
                keys={['len', 'score', 'rog']}
                getMetricLabel={getLabel}
                palette='Viridis'
                onPalette={vi.fn()}
                reverse={false}
                onReverse={vi.fn()}
                axes2d={axes}
                axes3d={axes}
                plot2d={<Plot data={[{ type: 'scatter', x: [1, 5], y: [2, 10] }]} layout={{ xaxis: { title: { text: 'Length' } } }} />}
                plot3d={<Plot data={[{ type: 'scatter3d', x: [1, 5], y: [2, 10], z: [3, 15] }]} layout={{ scene: {} }} />}
            />,
        );
        const directPlot = renderedPlots.at(-1)!;
        expect((directPlot.layout.title as any).text).toBe('Custom Lab Figure');
        expect((directPlot.layout.yaxis as any).type).toBe('log');
    });

    it('never reads or writes localStorage or sessionStorage and keeps customization ephemeral per instance', async () => {
        const getItemSpy = vi.spyOn(Storage.prototype, 'getItem');
        const setItemSpy = vi.spyOn(Storage.prototype, 'setItem');
        const removeItemSpy = vi.spyOn(Storage.prototype, 'removeItem');

        await mount(
            <div>
                <CohortPlot label='Chart A' data={[{ type: 'scatter', x: [1, 2], y: [3, 4] }]} layout={{}} />
                <CohortPlot label='Chart B' data={[{ type: 'scatter', x: [5, 6], y: [7, 8] }]} layout={{}} />
            </div>,
        );

        const chartA = findByAriaLabel<HTMLElement>(host, 'Chart A')!;
        const chartB = findByAriaLabel<HTMLElement>(host, 'Chart B')!;
        await act(async () => findButton(chartA, 'Customize').click());
        await act(async () => {
            setInputValue(findByAriaLabel<HTMLInputElement>(chartA, 'Figure title', 'input')!, 'Only Chart A');
            setSelectValue(findByAriaLabel<HTMLSelectElement>(chartA, 'Figure palette', 'select')!, 'viridis');
        });
        await act(async () => findButton(chartA, 'JSON').click());
        await act(async () => findButton(chartA, 'Reset').click());

        expect(chartB.querySelector('[data-figure-inspector-drawer]')).toBeNull();
        expect(getItemSpy).not.toHaveBeenCalled();
        expect(setItemSpy).not.toHaveBeenCalled();
        expect(removeItemSpy).not.toHaveBeenCalled();
    });
});

describe('InspectablePlot and InspectablePlotlyFrame wrappers', () => {
    let host: HTMLDivElement;
    let root: ReturnType<typeof createRoot>;
    let createdBlobs: Map<string, Blob>;
    let clickedDownloads: Array<{ href: string; download: string }>;
    let origCreateObjectURL: typeof URL.createObjectURL | undefined;
    let origRevokeObjectURL: typeof URL.revokeObjectURL | undefined;
    let clickSpy: ReturnType<typeof vi.spyOn>;

    beforeEach(() => {
        renderedPlots.length = 0;
        downloadImageMock.mockClear();
        createdBlobs = new Map();
        clickedDownloads = [];
        origCreateObjectURL = URL.createObjectURL;
        origRevokeObjectURL = URL.revokeObjectURL;
        let blobSeq = 0;
        URL.createObjectURL = vi.fn((blob: Blob | MediaSource) => {
            const url = `blob:bms-wrap-test-${++blobSeq}`;
            if (blob instanceof Blob) createdBlobs.set(url, blob);
            return url;
        });
        URL.revokeObjectURL = vi.fn();
        clickSpy = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (this: HTMLAnchorElement) {
            clickedDownloads.push({ href: this.href, download: this.download });
        });
        host = document.createElement("div");
        document.body.appendChild(host);
        root = createRoot(host);
    });

    afterEach(async () => {
        await act(async () => root.unmount());
        host.remove();
        clickSpy.mockRestore();
        if (origCreateObjectURL) URL.createObjectURL = origCreateObjectURL;
        if (origRevokeObjectURL) URL.revokeObjectURL = origRevokeObjectURL;
        vi.restoreAllMocks();
    });

    async function mount(node: React.ReactElement) {
        await act(async () => root.render(node));
    }

    it("wraps standalone plots with customize, SVG/PNG/JSON export, custom font preservation, log baseline, and event forwarding", async () => {
        const onClick = vi.fn();
        await mount(
            <InspectablePlot
                figureLabel="Read-length distribution"
                plotWrapperClassName="custom-plot-shell"
                data={[{ type: "bar", x: [10, 100, 1000], y: [2, 20, 200], marker: { color: "#55a7ff" } }]}
                layout={{ font: { color: "#b8c4d8", size: 11 }, xaxis: { type: "log", title: { text: "Length" } }, yaxis: { title: { text: "Reads" } } }}
                onClick={onClick}
            />,
        );

        expect(host.querySelector('[data-plotly-figure-tools="true"]')).toBeTruthy();
        expect(host.querySelector(".custom-plot-shell")).toBeTruthy();
        expect(host.querySelector('[data-figure-modified="true"]')).toBeNull();
        expect((renderedPlots.at(-1)!.layout.font as any).size).toBe(11);
        expect(renderedPlots.at(-1)!.onClick).toBe(onClick);

        await act(async () => findButton(host, "Customize").click());
        await act(async () => {
            setInputValue(findByAriaLabel<HTMLInputElement>(host, "Figure title", "input")!, "ONT Read Lengths");
            setInputValue(findByAriaLabel<HTMLInputElement>(host, "Font size", "input")!, "16");
            setSelectValue(findByAriaLabel<HTMLSelectElement>(host, "Figure palette", "select")!, "okabe-ito");
            setSelectValue(findByAriaLabel<HTMLSelectElement>(host, "Y-axis scale", "select")!, "log");
        });

        expect(host.querySelector('[data-figure-modified="true"]')).toBeTruthy();
        const edited = renderedPlots.at(-1)!;
        expect((edited.layout.title as any).text).toBe("ONT Read Lengths");
        expect((edited.layout.font as any).size).toBe(16);
        expect((edited.layout.yaxis as any).type).toBe("log");
        expect((edited.data[0] as any).marker.color).toBe(FIGURE_PALETTES["okabe-ito"].colors[0]);

        await act(async () => findButton(host, "SVG").click());
        expect(downloadImageMock).toHaveBeenCalledWith(expect.any(HTMLElement), expect.objectContaining({ format: "svg", filename: "ont-read-lengths" }));

        await act(async () => findButton(host, "JSON").click());
        expect(clickedDownloads).toHaveLength(1);
        const exported = JSON.parse(await readBlobText(createdBlobs.get(clickedDownloads[0].href)!));
        expect(exported.layout.title.text).toBe("ONT Read Lengths");
        expect(exported.layout.yaxis.type).toBe("log");

        await act(async () => findButton(host, "Reset").click());
        expect(host.querySelector('[data-figure-modified="true"]')).toBeNull();
        expect((renderedPlots.at(-1)!.layout.font as any).size).toBe(11);
        expect((renderedPlots.at(-1)!.layout.xaxis as any).type).toBe("log");
        expect((renderedPlots.at(-1)!.layout.yaxis as any).type).toBeUndefined();
    });

    it("delegates to PlotlyLab without rendering a duplicate toolbar", async () => {
        const axes = { x: "len", y: "score", z: "rog", color: "", onX: vi.fn(), onY: vi.fn(), onZ: vi.fn(), onColor: vi.fn() };
        await mount(
            <PlotlyLab
                keys={["len", "score", "rog"]}
                getMetricLabel={(k) => k}
                palette="Viridis"
                onPalette={vi.fn()}
                reverse={false}
                onReverse={vi.fn()}
                axes2d={axes}
                axes3d={axes}
                plot2d={<InspectablePlot figureLabel="Inner 2D" data={[{ type: "scatter", x: [1, 2], y: [3, 4] }]} layout={{}} />}
                plot3d={<InspectablePlot figureLabel="Inner 3D" data={[{ type: "scatter3d", x: [1, 2], y: [3, 4], z: [5, 6] }]} layout={{ scene: {} }} />}
            />,
        );

        expect(host.querySelectorAll('[data-plotly-figure-tools="true"]')).toHaveLength(1);
        await act(async () => findButton(host, "Customize").click());
        await act(async () => {
            setInputValue(findByAriaLabel<HTMLInputElement>(host, "Figure title", "input")!, "Shared Lab Title");
        });
        expect((renderedPlots.at(-1)!.layout.title as any).text).toBe("Shared Lab Title");
        await act(async () => findButton(host, "JSON").click());
        expect(clickedDownloads).toHaveLength(1);
        const exported = JSON.parse(await readBlobText(createdBlobs.get(clickedDownloads[0].href)!));
        expect(exported.layout.title.text).toBe("Shared Lab Title");
    });

    it("hides scale selectors for pie charts and works with lazy Suspense children in InspectablePlotlyFrame", async () => {
        await mount(
            <InspectablePlotlyFrame
                figureLabel="Secondary structure"
                data={[{ type: "pie", labels: ["Helix", "Sheet"], values: [60, 40] }]}
                layout={{}}
            >
                {(applied) => (
                    <Suspense fallback={<p>Loading</p>}>
                        <Plot data={applied.data} layout={applied.layout} />
                    </Suspense>
                )}
            </InspectablePlotlyFrame>,
        );
        await act(async () => findButton(host, "Customize").click());
        expect(findByAriaLabel<HTMLSelectElement>(host, "X-axis scale", "select")).toBeNull();
        expect(findByAriaLabel<HTMLSelectElement>(host, "Y-axis scale", "select")).toBeNull();
        await act(async () => {
            setSelectValue(findByAriaLabel<HTMLSelectElement>(host, "Figure palette", "select")!, "viridis");
        });
        expect((renderedPlots.at(-1)!.data[0] as any).marker.colors.slice(0, 2)).toEqual(
            FIGURE_PALETTES["viridis"].colors.slice(0, 2),
        );
    });

    it("mounts Figure Inspector on real wrapped ConfidenceProfile and EmbeddedNativePae components", async () => {
        await mount(
            <ConfidenceProfile
                chainMetrics={{
                    A: { chain_id: "A", residue_numbers: [1, 2, 3], plddt: [85, 92, 78], mean_plddt: 85 } as any,
                }}
            />,
        );
        expect(host.querySelector('[data-plotly-figure-tools="true"]')).toBeTruthy();
        await act(async () => findButton(host, "Customize").click());
        await act(async () => {
            setInputValue(findByAriaLabel<HTMLInputElement>(host, "Figure title", "input")!, "Confidence Fig 1");
        });
        expect((renderedPlots.at(-1)!.layout.title as any).text).toBe("Confidence Fig 1");

        renderedPlots.length = 0;
        await mount(
            <EmbeddedNativePae
                pae={{
                    status: "ok",
                    axisKind: "model_token",
                    document: { candidateId: "cand-1" } as any,
                    rowTokens: [{ index: 0 }, { index: 1 }] as any,
                    columnTokens: [{ index: 0 }, { index: 1 }] as any,
                    matrix: [[0.5, 4.2], [4.2, 0.8]],
                } as any}
            />,
        );
        await act(async () => {});
        expect(host.querySelector('[data-plotly-figure-tools="true"]')).toBeTruthy();
        expect((renderedPlots.at(-1)!.layout.font as any).size).toBe(11);
        await act(async () => findButton(host, "Customize").click());
        expect(findByAriaLabel<HTMLSelectElement>(host, "X-axis scale", "select")).toBeNull();
        await act(async () => {
            setSelectValue(findByAriaLabel<HTMLSelectElement>(host, "Figure palette", "select")!, "cividis");
        });
        expect((renderedPlots.at(-1)!.data[0] as any).colorscale).toEqual(
            getFigurePaletteColorscale("cividis", false),
        );
    });

    it("leaves no unwrapped raw <Plot> components in src/components outside approved Figure Inspector owners", () => {
        const componentsDir = resolve(process.cwd(), "src/components");
        const approvedRawPlotFiles = new Set([
            "InspectablePlot.tsx",
            "CohortAnalytics.tsx",
            "DesignComparePane.tsx",
            "EmbeddedNativePae.tsx",
            "AnalyticsDashboard.tsx",
        ]);
        const walk = (dir: string): string[] =>
            readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
                const full = resolve(dir, entry.name);
                return entry.isDirectory() ? walk(full) : /\.tsx?$/.test(entry.name) ? [full] : [];
            });
        const violations: string[] = [];
        for (const file of walk(componentsDir)) {
            const rel = relative(componentsDir, file).split(sep).join('/');
            const lines = readFileSync(file, 'utf8').split('\n');
            lines.forEach((line, idx) => {
                if (!/<Plot(?:\s|$)/.test(line)) return;
                if (!approvedRawPlotFiles.has(rel)) {
                    violations.push(`${rel}:${idx + 1}`);
                    return;
                }
                if (rel === "AnalyticsDashboard.tsx" && !/plot(?:2d|3d)=\{<Plot\s/.test(line)) {
                    violations.push(`${rel}:${idx + 1}`);
                }
            });
        }
        expect(violations).toEqual([]);
    });
});
