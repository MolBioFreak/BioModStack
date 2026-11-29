import React, { act, useState } from 'react';
import { readFileSync } from 'node:fs';
import { createRoot } from 'react-dom/client';
import { afterEach, describe, expect, it } from 'vitest';

import { FrustratometerSettingsPanel } from '../../src/components/frustratometer/FrustratometerSettingsPanel';
import { buildAntibodyContinuationParamOverrides } from '../../src/components/antibodyContinuationParams';
import {
    DEFAULT_FRUSTRATOMETER_SETTINGS,
    hydrateFrustratometerSettings,
    type FrustratometerSettings,
} from '../../src/lib/frustratometerApi';

const source = () => readFileSync('src/components/ResultsViewer.tsx', 'utf8');

const mount = async (node: React.ReactNode) => {
    const container = document.createElement('div');
    document.body.appendChild(container);
    const root = createRoot(container);
    await act(async () => root.render(node));
    return { container, root };
};

function ContinuationHarness({
    persisted,
    onSubmit,
}: {
    persisted: unknown;
    onSubmit: (payload: Record<string, unknown>) => void;
}) {
    const [enabled, setEnabled] = useState(true);
    const [settings, setSettings] = useState<FrustratometerSettings>(() => hydrateFrustratometerSettings(persisted));
    return <div>
        <label>
            <input
                data-continuation-frustratometer-enabled
                type="checkbox"
                checked={enabled}
                onChange={(event) => setEnabled(event.currentTarget.checked)}
            />
            PyTorch Frustratometer
        </label>
        {enabled ? <FrustratometerSettingsPanel value={settings} onChange={setSettings} /> : null}
        <button
            type="button"
            onClick={() => onSubmit(buildAntibodyContinuationParamOverrides({}, enabled, settings))}
        >
            Continue
        </button>
    </div>;
}

afterEach(() => {
    document.body.replaceChildren();
});

describe('ResultsViewer antibody continuation PyTorch Frustratometer contract', () => {
    it('composes the authoritative settings panel and canonical launch serialization', () => {
        const resultsViewer = source();
        expect(resultsViewer).toContain("import('./frustratometer/FrustratometerSettingsPanel')");
        expect(resultsViewer).toContain('hydrateFrustratometerSettings');
        expect(resultsViewer).toContain('buildAntibodyContinuationParamOverrides');
        expect(resultsViewer).toContain('settingsControl={frustratometerSettingsControl}');
        expect(resultsViewer).toMatch(/frustratometerSettings[ ]*:/);
    });

    it('round-trips Frustratometer controls into the complete continuation payload', async () => {
        const submissions: Record<string, unknown>[] = [];
        const persisted = {
            ...DEFAULT_FRUSTRATOMETER_SETTINGS,
            modes: ['singleresidue', 'mutational'],
            min_seq_sep: 4,
        };
        const { container, root } = await mount(<ContinuationHarness persisted={persisted} onSubmit={(payload) => submissions.push(payload)} />);

        const enabled = container.querySelector<HTMLInputElement>('[data-continuation-frustratometer-enabled]');
        const srScan = container.querySelector<HTMLInputElement>('input[aria-label="Single-residue 20-AA mutation scan"]');
        const minSep = container.querySelector<HTMLInputElement>('input[aria-label="Minimum sequence separation"]');
        expect(enabled?.checked).toBe(true);
        expect(srScan?.checked).toBe(true);
        expect(minSep?.value).toBe('4');

        await act(async () => {
            Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set?.call(minSep, '6');
            minSep!.dispatchEvent(new Event('input', { bubbles: true }));
        });
        await act(async () => Array.from(container.querySelectorAll('button')).find((button) => button.textContent === 'Continue')!.click());

        expect(submissions).toHaveLength(1);
        expect(submissions[0]).toMatchObject({
            run_frustratometer: true,
            frustratometer_settings: {
                modes: ['singleresidue', 'mutational'],
                min_seq_sep: 6,
                singleresidue_scan: true,
            },
        });
        await act(async () => root.unmount());
    });

    it('hydrates partial settings to canonical defaults and preserves disabled submission behavior', async () => {
        const submissions: Record<string, unknown>[] = [];
        const { container, root } = await mount(<ContinuationHarness persisted={{ modes: ['singleresidue'] }} onSubmit={(payload) => submissions.push(payload)} />);

        expect(container.querySelector<HTMLInputElement>('input[aria-label="Minimum sequence separation"]')?.value).toBe('3');
        await act(async () => container.querySelector<HTMLInputElement>('[data-continuation-frustratometer-enabled]')!.click());
        expect(container.querySelector('[data-frustratometer-settings-panel]')).toBeNull();
        await act(async () => Array.from(container.querySelectorAll('button')).find((button) => button.textContent === 'Continue')!.click());
        expect(submissions).toEqual([{ run_frustratometer: false }]);
        await act(async () => root.unmount());
    });
});
