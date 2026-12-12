import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { resolveTelemetryPlotDomain } from '../../src/components/infraTelemetryHistory';
import { TimeSeriesPlot } from '../../src/components/telemetryMetricPlot';

describe('resolveTelemetryPlotDomain', () => {
    it('trims up to 2 buckets of ceil/floor right-edge padding on fresh streams', () => {
        const nominal: [number, number] = [42_000, 102_000];
        // 2s poll, ceil end = 102_000, floor latest completed bucket = 98_000 (4s gap = 2 * B)
        expect(resolveTelemetryPlotDomain(nominal, 98_000, true, 42_000, 2_000)).toEqual([42_000, 98_000]);
        // Outage gap > 2 * B must NOT be trimmed
        expect(resolveTelemetryPlotDomain(nominal, 96_000, true, 42_000, 2_000)).toEqual([42_000, 102_000]);
        // Stale stream must NOT be trimmed
        expect(resolveTelemetryPlotDomain(nominal, 98_000, false, 42_000, 2_000)).toEqual([42_000, 102_000]);
    });
});

describe('TimeSeriesPlot inspector formatting', () => {
    let container: HTMLDivElement;
    let root: Root;

    beforeEach(() => {
        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
    });

    afterEach(async () => {
        await act(async () => root.unmount());
        document.body.replaceChildren();
    });

    it('formats inspected floating-point values using axis decimals', async () => {
        const t0 = 1_700_000_000_000;
        const t1 = t0 + 2_000;
        await act(async () => {
            root.render(
                <TimeSeriesPlot
                    ariaLabel="CPU frequency"
                    height={80}
                    xDomain={[t0, t1]}
                    yAxis={{ min: 0, max: 6, decimals: 2, suffix: ' GHz', title: 'Freq' }}
                    series={[{
                        name: 'Freq',
                        x: [new Date(t0).toISOString(), new Date(t1).toISOString()],
                        y: [3.562849123456789, 4.123456789],
                        line: { color: '#38bdf8' },
                    }]}
                />,
            );
        });
        const plot = container.querySelector('[tabindex="0"]') as HTMLElement;
        await act(async () => {
            plot.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowLeft', bubbles: true }));
        });
        const status = container.querySelector('[role="status"]');
        expect(status?.textContent).toContain('3.56 GHz');
        expect(status?.textContent).not.toContain('3.562849');
    });
});
