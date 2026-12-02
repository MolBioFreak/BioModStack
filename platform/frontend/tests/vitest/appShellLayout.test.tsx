import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import DefaultLayout, { Layout } from '../../src/components/Layout';
import { Layout as DirectLayout, PRIMARY_NAV_ITEMS } from '../../src/components/layout';
import { ThemeProvider } from '../../src/components/ThemeProvider';
import * as apiBarrel from '../../src/lib/api';
import * as apiIndex from '../../src/lib/api/index';
import { api, buildFileDownloadUrl, EXECUTION_TARGET_STORAGE_KEY, VisibleApiError } from '../../src/lib/api/http';
import { fetchJobs, submitJob } from '../../src/lib/api/jobs';
import { fetchMDSummary, parseMDAnalysisReportSet } from '../../src/lib/api/md';
import { fetchNucleotideSequences } from '../../src/lib/api/molbio';
import { fetchSequenceQcManifest } from '../../src/lib/api/ngs';
import { fetchOntDeviceStatus } from '../../src/lib/api/ont';
import { fetchProjectHub } from '../../src/lib/api/projects';
import { fetchDesigns } from '../../src/lib/api/proteins';
import { fetchExecutionTargets, formatProviderLabel } from '../../src/lib/api/remoteTargets';
import { fetchSystemStatus } from '../../src/lib/api/system';

let host: HTMLDivElement | null = null;
let root: Root | null = null;
let queryClient: QueryClient | null = null;

function makeJsonResponse(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
    });
}

function installShellFetchMock() {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
        const url = typeof input === 'string'
            ? input
            : input instanceof URL
                ? input.toString()
                : input.url;
        if (url.includes('/api/system/features')) {
            return makeJsonResponse({
                features: { bioxp: false, ngs_ont: true, stats: true, protein_compute: true },
                configured_features: { bioxp: false, ngs_ont: true, stats: true, protein_compute: true },
                dev_features: { bioxp: true, ngs_ont: false, stats: false, protein_compute: false },
            });
        }
        if (url.includes('/api/health')) {
            return makeJsonResponse({ status: 'healthy', build: { revision: 'test-rev-123' } });
        }
        if (url.includes('/api/system/tailnet-environment')) {
            return makeJsonResponse({ selected_environment: 'development' });
        }
        return makeJsonResponse({});
    });
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
}

async function mountShell(initialEntry = '/') {
    queryClient = new QueryClient({
        defaultOptions: {
            queries: { retry: false },
        },
    });
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);

    await act(async () => {
        root?.render(
            <QueryClientProvider client={queryClient!}>
                <ThemeProvider>
                    <MemoryRouter initialEntries={[initialEntry]}>
                        <Layout>
                            <Routes>
                                <Route path="/" element={<div>Dashboard View</div>} />
                                <Route path="/projects" element={<div>Projects View</div>} />
                                <Route path="/ngs" element={<div>NGS View</div>} />
                                <Route path="/tools" element={<div>Tools View</div>} />
                            </Routes>
                        </Layout>
                    </MemoryRouter>
                </ThemeProvider>
            </QueryClientProvider>,
        );
    });
}

async function flushMicrotasks() {
    await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
    });
}

beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute('data-theme');
    document.documentElement.classList.remove('bms-cordova-compact');
    installShellFetchMock();
});

afterEach(async () => {
    if (root) {
        await act(async () => {
            root?.unmount();
        });
        root = null;
    }
    queryClient?.clear();
    queryClient = null;
    host?.remove();
    host = null;
    localStorage.clear();
    document.documentElement.removeAttribute('data-theme');
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe('App Shell Layout', () => {
    it('preserves named and default Layout exports from the barrel', () => {
        expect(Layout).toBe(DirectLayout);
        expect(DefaultLayout).toBe(Layout);
        expect(PRIMARY_NAV_ITEMS.length).toBeGreaterThanOrEqual(8);
    });

    it('renders shell navigation, highlights the active tab, and navigates across routes', async () => {
        await mountShell('/');
        await flushMicrotasks();

        expect(host?.textContent).toContain('BioModStack');
        expect(host?.textContent).toContain('Dashboard View');

        const navRail = host?.querySelector('[data-bms-primary-nav-rail="true"]');
        expect(navRail).toBeTruthy();

        const links = () => Array.from(navRail?.querySelectorAll('a') ?? []);
        const dashboardLink = links().find((a) => a.textContent?.trim() === 'Dashboard');
        const projectsLink = links().find((a) => a.textContent?.trim() === 'Project Manager');
        const ngsLink = links().find((a) => a.textContent?.trim() === 'NGS Toolkit');

        expect(dashboardLink?.getAttribute('data-bms-primary-nav-active')).toBe('true');
        expect(projectsLink?.getAttribute('data-bms-primary-nav-active')).toBeNull();
        expect(ngsLink).toBeTruthy();
        expect(host?.textContent).toContain('POWER LIMITS');

        await act(async () => {
            projectsLink?.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true }));
        });
        await flushMicrotasks();

        expect(host?.textContent).toContain('Projects View');
        expect(links().find((a) => a.textContent?.trim() === 'Project Manager')?.getAttribute('data-bms-primary-nav-active')).toBe('true');
        expect(links().find((a) => a.textContent?.trim() === 'Dashboard')?.getAttribute('data-bms-primary-nav-active')).toBeNull();

        await act(async () => {
            links().find((a) => a.textContent?.trim() === 'NGS Toolkit')?.dispatchEvent(
                new MouseEvent('click', { bubbles: true, cancelable: true }),
            );
        });
        await flushMicrotasks();

        expect(host?.textContent).toContain('NGS View');
        expect(host?.textContent).not.toContain('POWER LIMITS');
    });

    it('toggles color themes via ThemeSelector and persists selection', async () => {
        await mountShell('/');
        await flushMicrotasks();

        expect(document.documentElement.getAttribute('data-theme')).toBe('midnight');

        const themeButton = host?.querySelector<HTMLButtonElement>('button[aria-label="Color scheme"]');
        expect(themeButton).toBeTruthy();
        expect(themeButton?.getAttribute('aria-expanded')).toBe('false');

        await act(async () => {
            themeButton?.click();
        });
        expect(themeButton?.getAttribute('aria-expanded')).toBe('true');

        const lightQuickButton = Array.from(host?.querySelectorAll('#color-scheme-options button') ?? [])
            .find((b) => b.textContent?.trim() === 'Light');
        expect(lightQuickButton).toBeTruthy();

        await act(async () => {
            lightQuickButton?.click();
        });
        expect(document.documentElement.getAttribute('data-theme')).toBe('clean_light');
        expect(localStorage.getItem('biomodstack-theme')).toBe('clean_light');
        expect(themeButton?.getAttribute('aria-expanded')).toBe('false');

        await act(async () => {
            themeButton?.click();
        });
        const nordButton = host?.querySelector<HTMLButtonElement>('button[aria-label="Nord color scheme"]');
        expect(nordButton).toBeTruthy();

        await act(async () => {
            nordButton?.click();
        });
        expect(document.documentElement.getAttribute('data-theme')).toBe('nord');
        expect(localStorage.getItem('biomodstack-theme')).toBe('nord');
    });

    it('opens System and Diagnostics menus and persists BioXP link preference', async () => {
        await mountShell('/');
        await flushMicrotasks();

        const systemButton = Array.from(host?.querySelectorAll('button') ?? [])
            .find((b) => b.textContent?.trim() === 'System');
        expect(systemButton).toBeTruthy();

        await act(async () => {
            systemButton?.click();
        });
        expect(host?.textContent).toContain('Installed tools');
        expect(host?.textContent).toContain('Show BioXP Handler link');

        const checkbox = host?.querySelector<HTMLInputElement>('input[type="checkbox"]');
        expect(checkbox).toBeTruthy();
        const initialChecked = Boolean(checkbox?.checked);
        await act(async () => {
            checkbox?.click();
        });
        expect(localStorage.getItem('show_dev_features')).toBe(String(!initialChecked));

        const diagnosticsButton = host?.querySelector<HTMLButtonElement>('button[title="Diagnostics"]');
        expect(diagnosticsButton).toBeTruthy();
        await act(async () => {
            diagnosticsButton?.click();
        });
        await flushMicrotasks();
        expect(host?.textContent).toContain('Surface + API');
        expect(host?.textContent).toContain('healthy');
    });
});

describe('src/lib/api domain barrel exports', () => {
    it('re-exports domain modules consistently through src/lib/api and src/lib/api/index', () => {
        expect(apiBarrel.api).toBe(api);
        expect(apiBarrel.VisibleApiError).toBe(VisibleApiError);
        expect(apiBarrel.EXECUTION_TARGET_STORAGE_KEY).toBe(EXECUTION_TARGET_STORAGE_KEY);
        expect(apiBarrel.submitJob).toBe(submitJob);
        expect(apiBarrel.fetchJobs).toBe(fetchJobs);
        expect(apiBarrel.fetchMDSummary).toBe(fetchMDSummary);
        expect(apiBarrel.parseMDAnalysisReportSet).toBe(parseMDAnalysisReportSet);
        expect(apiBarrel.fetchNucleotideSequences).toBe(fetchNucleotideSequences);
        expect(apiBarrel.fetchSequenceQcManifest).toBe(fetchSequenceQcManifest);
        expect(apiBarrel.fetchOntDeviceStatus).toBe(fetchOntDeviceStatus);
        expect(apiBarrel.fetchProjectHub).toBe(fetchProjectHub);
        expect(apiBarrel.fetchDesigns).toBe(fetchDesigns);
        expect(apiBarrel.fetchExecutionTargets).toBe(fetchExecutionTargets);
        expect(apiBarrel.fetchSystemStatus).toBe(fetchSystemStatus);

        expect(Object.keys(apiBarrel).sort()).toEqual(Object.keys(apiIndex).sort());
    });

    it('preserves pure API helper behavior across split domain modules', () => {
        expect(formatProviderLabel('vast')).toBe('Vast');
        expect(formatProviderLabel('colab')).toBe('Colab');
        expect(buildFileDownloadUrl('runs/job 1/model.pdb')).toBe('/api/files/download/runs%2Fjob%201%2Fmodel.pdb');
        expect(new VisibleApiError('failed', 503).status).toBe(503);
        expect(() => parseMDAnalysisReportSet(null)).toThrow();
    });
});
