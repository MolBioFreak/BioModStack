import React, { act, useState } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { AnalyticsDashboard } from '../../src/components/AnalyticsDashboard';
import { GpuPowerControls, GpuSchedulerControls, SystemResources } from '../../src/components/dashboard/SystemResources';
import { JobSubmission } from '../../src/components/JobSubmission';
import {
    PPIFlowSettingsFields,
    QualitySettingsPanel,
    type QualitySettings,
} from '../../src/components/QualitySettingsPanel';
import { api, type Design, type SystemStatus } from '../../src/lib/api';

vi.mock('react-plotly.js', () => ({
    default: (props: { data?: unknown[]; layout?: { title?: { text?: string } | string } }) => {
        const title = typeof props.layout?.title === 'string'
            ? props.layout.title
            : props.layout?.title?.text ?? '';
        return <div data-testid="mock-plotly" data-traces={props.data?.length ?? 0}>{title}</div>;
    },
}));
vi.mock('../../src/components/MolstarViewer', () => ({ default: () => null }));
vi.mock('../../src/components/dashboard/IndependentProvisionPanel', () => ({ WorkflowProvisionPanel: () => null }));
vi.mock('../../src/components/ModelIntegrationControl', () => ({
    ModelIntegrationControl: () => null,
    useModelIntegrationConfig: () => ({
        data: { workflows: new Proxy({}, { get: () => ({ default_enabled: false }) }) },
        isFetching: false,
        isError: false,
    }),
}));

const defaultApiAdapter = api.defaults.adapter;
let root: Root | undefined;
let host: HTMLDivElement | undefined;
let queryClient: QueryClient | undefined;

const flush = async (ms = 10) => {
    await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, ms));
    });
};

const setInputValue = async (input: HTMLInputElement | HTMLTextAreaElement, value: string) => {
    const proto = input instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
    const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set;
    await act(async () => {
        setter?.call(input, value);
        input.dispatchEvent(new Event('input', { bubbles: true }));
        input.dispatchEvent(new Event('change', { bubbles: true }));
    });
};

const clickButtonByText = async (container: HTMLElement, label: string) => {
    const button = Array.from(container.querySelectorAll('button')).find((el) =>
        el.textContent?.trim().includes(label),
    );
    expect(button, `Expected button containing "${label}"`).toBeTruthy();
    await act(async () => {
        button!.click();
    });
};

const mountWithProviders = async (
    node: React.ReactElement,
    initialRoute = '/submit',
    seedClient?: (client: QueryClient) => void,
) => {
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    seedClient?.(queryClient);
    await act(async () => {
        root!.render(
            <QueryClientProvider client={queryClient!}>
                <MemoryRouter initialEntries={[initialRoute]}>{node}</MemoryRouter>
            </QueryClientProvider>,
        );
    });
    await flush();
    return host;
};

afterEach(async () => {
    await act(async () => { root?.unmount(); });
    queryClient?.clear();
    host?.remove();
    root = undefined;
    host = undefined;
    queryClient = undefined;
    api.defaults.adapter = defaultApiAdapter;
    localStorage.clear();
    sessionStorage.clear();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
});

const baseQualitySettings: QualitySettings = {
    msa_preset: 'balanced', rfantibody_diffusion_steps: 50, rfantibody_noise_scale_ca: 1.0, rfantibody_noise_scale_frame: 1.0,
    rfantibody_guide_scale: 1.0, rfantibody_ckpt_override: '', rfantibody_debug_repo_overlay: false,
    boltz_sampling_steps: 200, boltz_recycling_steps: 3, boltz_num_samples: 1, boltz_use_potentials: false,
    boltz_use_msa: true, boltz_step_scale: null, boltz_predict_affinity: false, boltz_diffusion_samples_affinity: 5,
    boltz_anchor_target: false, boltz_anchor_strict: false, protenix_model_weights: 'protenix-v2', protenix_seeds: '42',
    protenix_n_sample: 2, protenix_n_step: 200, protenix_n_cycle: 10, protenix_use_msa: true, protenix_msa_backend: 'local',
    protenix_use_template: false, protenix_anchor_target: false, protenix_anchor_strict: false, protenix_enable_cache: true,
    protenix_enable_fusion: true, protenix_auto_oom_retry: true, protenix_oom_retry_attempts: 2, colabfold_api_host: '',
    msa_use_gpu: true, msa_local_db: '', msa_cache_dir: '', msa_threads: null, msa_gpu_mode: 'auto', msa_gpu_threshold: 0.7,
    msa_preferred_gpus: '', msa_excluded_gpus: '', msa_gpu_server_mode: 'auto', msa_gpu_server_wait_timeout: 30,
    msa_gpu_server_db_load_mode: 2, msa_gpu_server_startup_wait: 15, fampnn_checkpoint: 'fampnn_0_3.pt',
    fampnn_checkpoint_path: '', fampnn_temperature: 0.1, fampnn_num_steps: 10, fampnn_psce_threshold: 1.5,
    lock_target_chains: true, lock_antibody_framework: true, caliby_model_name: 'caliby', caliby_temperature: 0.1,
    caliby_batch_size: 8, caliby_num_workers: 2, caliby_clean_num_workers: 2, caliby_omit_aas: 'C',
    caliby_run_self_consistency_eval: false, caliby_self_consistency_num_models: 1, caliby_self_consistency_num_recycles: 3,
    caliby_self_consistency_use_multimer: false, enable_caliby_filter: false, caliby_max_potts_energy: null,
    caliby_min_sc_plddt: null, caliby_max_sc_rmsd: null, caliby_fixed_pos_override_seq: '', caliby_pos_restrict_aatype: '',
    caliby_symmetry_pos: '', caliby_sampling_overrides_json: '', run_maturation: false, ppiflow_stage_mode: 'off',
    ppiflow_tuning_profile: 'stage_optimized', ppiflow_start_t: 0.8, ppiflow_samples_per_target: 3, ppiflow_retry_limit: 5,
    ppiflow_config: '', ppiflow_weights_dir: '', ppiflow_checkpoint_path: '', ppiflow_rotamer_enrichment_enabled: false,
    ppiflow_require_anchors: true, ppiflow_rotamer_shell_cutoff: 8.0, ppiflow_objective_mode: 'selected_interface',
    ppiflow_objective_threshold: 0.5, maturation_anchor_threshold: 1.5, maturation_anchor_distance_cutoff: 8.0,
    maturation_min_improvement: 0.05, maturation_redesign_temp: 0.1, maturation_redesign_steps: 10,
    maturation_design_mode: 'cdrs_only', maturation_designs_per_job: 4, maturation_filter_percentile: 25,
    maturation_redesign_enabled: true, maturation_redesign_top_n: 5, ppiflow_checkpoint: 'ppiflow_v1',
    ppiflow_antigen_chain: '', ppiflow_heavy_chain: '', ppiflow_light_chain: '', ppiflow_backbone_region_mode: 'selected_cdrs',
    ppiflow_maturation_region_mode: 'selected_cdrs', ppiflow_backbone_loop_scope: '', ppiflow_maturation_loop_scope: '',
    fampnn_max_psce: null, fampnn_max_residue_psce: null, boltz_max_binder_rmsd: null, boltz_min_ptm_interface: null,
};

describe('QualitySettingsPanel behavioral flows', () => {
    it('expands, updates MSA preset, and enables PPIFlow post-FA-MPNN maturation', async () => {
        const updates: QualitySettings[] = [];
        function Harness() {
            const [settings, setSettings] = useState<QualitySettings>(baseQualitySettings);
            return (
                <QualitySettingsPanel
                    settings={settings}
                    onSettingsChange={(next) => { updates.push(next); setSettings(next); }}
                />
            );
        }
        const container = await mountWithProviders(<Harness />);
        expect(container.textContent).toContain('Quality Settings');
        expect(container.textContent).not.toContain('PPIFlow Stage Control');

        await clickButtonByText(container, 'Quality Settings');
        expect(container.textContent).toContain('PPIFlow Stage Control');

        await clickButtonByText(container, 'Fast');
        expect(updates.at(-1)?.msa_preset).toBe('fast');

        await clickButtonByText(container, 'Post FA-MPNN');
        expect(updates.at(-1)?.ppiflow_stage_mode).toBe('post_fampnn');
        expect(updates.at(-1)?.run_maturation).toBe(true);
        expect(container.textContent).toContain('Stage setup strategy');
    });

    it('renders Protenix validator controls and direct PPIFlowSettingsFields barrel export', async () => {
        const updates: QualitySettings[] = [];
        function ProtenixHarness() {
            const [settings, setSettings] = useState<QualitySettings>(baseQualitySettings);
            const handleChange = (next: QualitySettings) => { updates.push(next); setSettings(next); };
            return (
                <>
                    <QualitySettingsPanel settings={settings} structureValidator="protenix" onSettingsChange={handleChange} />
                    <PPIFlowSettingsFields settings={settings} allowPostPpiFlowRetry={true} onSettingsChange={handleChange} />
                </>
            );
        }
        const container = await mountWithProviders(<ProtenixHarness />);
        await clickButtonByText(container, 'Quality Settings');
        expect(container.textContent).toContain('Structure Validation (Protenix)');
        expect(container.textContent).toContain('Post PPIFlow');

        const seedsInput = container.querySelector('input[placeholder="42"]') as HTMLInputElement;
        expect(seedsInput).toBeTruthy();
        await setInputValue(seedsInput, '42,abc99');
        expect(updates.at(-1)?.protenix_seeds).toBe('42,99');
    });
});

describe('SystemResources and GPU telemetry controls', () => {
    const sampleSystemStatus = {
        gpus: [{
            index: 0, name: 'NVIDIA RTX 4090', utilization: 34, memory_used_mb: 6144, memory_total_mb: 24576,
            temperature: 54, power_draw_w: 180, power_limit_w: 300, min_power_watts: 150, max_power_watts: 450,
            default_power_watts: 450, fan_speed: 45, processes: [{ pid: 101, name: 'python3', memory_mb: 4096 }],
        }],
        gpu_error: null,
        cpu: {
            name: 'AMD Threadripper 7970X', cores_physical: 32, cores_logical: 64, utilization: 22,
            per_core_utilization: [20, 24], frequency_current_mhz: 4200, frequency_max_mhz: 5300, temperature: 48, power_watts: 110,
        },
        ram: { total_gb: 256, used_gb: 64, available_gb: 192, utilization: 25, swap_total_gb: 0, swap_used_gb: 0, swap_percent: 0 },
        timestamp: '2026-12-02T00:00:00Z',
        cpu_history: [20, 22],
        ram_history: [24, 25],
    } as unknown as SystemStatus;

    const schedulerConfigPayload = {
        global: {
            target_vram_fill: 0.75, nanopore_vram_fraction: 0.75, vram_safety_margin_mb: 1024, busy_threshold: 0.5,
            cooldown_ms: 10000, cpu_threads_per_job: 24, auto_cpu_threads: true, auto_cpu_thread_job_threshold: 2,
            capacity_weight: 3.0, emptiness_weight: 5.0, max_launches_per_cycle: 3,
        },
        overrides: {},
    };

    it('renders SystemResources telemetry and saves GPU scheduler presets', async () => {
        const fetchCalls: Array<{ url: string; method: string }> = [];
        vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
            const url = String(input);
            fetchCalls.push({ url, method: init?.method ?? 'GET' });
            const body = url.includes('workflow-gpu-pinning')
                ? { pinning: {}, workflows: [] }
                : url.includes('concurrency-limits')
                    ? { limits: {} }
                    : schedulerConfigPayload;
            return { ok: true, status: 200, json: async () => body } as Response;
        }));

        const container = await mountWithProviders(<SystemResources />, '/', (client) => {
            client.setQueryData(['system'], { data: sampleSystemStatus });
            client.setQueryData(['powerControl'], { data: { limits: { 0: 300 }, eco_mode: false, power_percentage: 100 } });
            client.setQueryData(['schedulerConfig'], { data: schedulerConfigPayload });
        });
        await flush(25);

        expect(container.textContent).toContain('System Overview');
        expect(container.textContent).toContain('AMD Threadripper 7970X');
        expect(container.textContent).toContain('NVIDIA RTX 4090');
        expect(container.textContent).toContain('1 GPUs');

        const schedulerHeader = Array.from(container.querySelectorAll('div')).find((el) =>
            el.className.includes('cursor-pointer') && el.textContent?.includes('GPU Scheduler'),
        );
        expect(schedulerHeader).toBeTruthy();
        await act(async () => { schedulerHeader!.click(); });
        await flush(20);
        expect(container.textContent).toContain('Global Packing Controls');

        await clickButtonByText(container, '95%');
        await flush(20);
        expect(fetchCalls.some((call) => call.url.includes('/api/gpu/scheduler-config') && call.method !== 'GET')).toBe(true);
    });

    it('dispatches GPU power limit and disable mutations from GpuPowerControls and mounts GpuSchedulerControls', async () => {
        const apiMutations: Array<{ url?: string; method?: string; data?: unknown }> = [];
        api.defaults.adapter = async (config) => {
            apiMutations.push({ url: config.url, method: config.method, data: config.data ? JSON.parse(String(config.data)) : undefined });
            return { data: { ok: true }, status: 200, statusText: 'OK', headers: {}, config };
        };
        vi.stubGlobal('fetch', vi.fn(async () => ({ ok: true, status: 200, json: async () => schedulerConfigPayload }) as Response));

        const container = await mountWithProviders(
            <>
                <GpuPowerControls />
                <GpuSchedulerControls />
            </>,
            '/',
            (client) => {
                client.setQueryData(['system'], { data: sampleSystemStatus });
                client.setQueryData(['powerControl'], { data: { limits: { 0: 300 }, eco_mode: false, power_percentage: 100 } });
                client.setQueryData(['schedulerConfig'], { data: schedulerConfigPayload });
            },
        );
        await flush(20);

        expect(container.textContent).toContain('GPU Power Controls');
        expect(container.textContent).toContain('GPU Scheduler');
        await clickButtonByText(container, 'Disable');
        await clickButtonByText(container, '−');
        await clickButtonByText(container, 'Apply');
        await flush(20);

        expect(apiMutations.some((req) => req.url?.includes('disable'))).toBe(true);
        expect(apiMutations.some((req) => req.url?.includes('power'))).toBe(true);
    });
});

describe('AnalyticsDashboard behavioral flows', () => {
    const sampleDesigns: Design[] = [
        {
            id: 'design-1', job_id: 'job-1', design_index: 0, name: 'binder_01', sequence: 'MKTIIALSYIFCLVFADYKDDDDA',
            analysis_contract_id: 'structure_prediction_v1', viewer_capabilities: { complex_interface_metrics: true },
            plddt_overall: 88.4, pae_overall: 4.1, conf_score: 0.86, iptm: 0.79, ptm: 0.84, binder_rmsd: 1.1,
            extra_metrics: { plddt_overall: 88.4, pae_overall: 4.1, conf_score: 0.86, iptm: 0.79, ptm: 0.84, binder_rmsd: 1.1 },
        } as unknown as Design,
        {
            id: 'design-2', job_id: 'job-1', design_index: 1, name: 'binder_02', sequence: 'MKTIIALSYIFCLVFADYKDDDDG',
            analysis_contract_id: 'structure_prediction_v1', viewer_capabilities: { complex_interface_metrics: true },
            plddt_overall: 82.1, pae_overall: 5.4, conf_score: 0.78, iptm: 0.72, ptm: 0.77, binder_rmsd: 1.7,
            extra_metrics: { plddt_overall: 82.1, pae_overall: 5.4, conf_score: 0.78, iptm: 0.72, ptm: 0.77, binder_rmsd: 1.7 },
        } as unknown as Design,
    ];

    it('renders empty state when no designs are provided', async () => {
        const container = await mountWithProviders(<AnalyticsDashboard designs={[]} />);
        expect(container.textContent).toContain('No designs available for analysis.');
    });

    it('renders legacy dashboard plots and toggles advanced and custom PlotlyLab charts', async () => {
        const container = await mountWithProviders(<AnalyticsDashboard designs={sampleDesigns} jobName="Binder Run" />);
        expect(container.textContent).toContain('Analytics Dashboard');
        expect(container.textContent).toContain('Binder Run');
        expect(container.querySelectorAll('[data-testid="mock-plotly"]').length).toBeGreaterThan(0);

        await clickButtonByText(container, 'Show Advanced Charts');
        expect(container.textContent).toContain('Hide Advanced Charts');

        await clickButtonByText(container, 'Open custom charts');
        expect(container.textContent).toContain('Close custom charts');
    });
});

describe('JobSubmission behavioral flows', () => {
    it('lists workflow cards, opens a generic API template, and submits a job payload', async () => {
        const postedJobs: Array<Record<string, unknown>> = [];
        const customTemplate = {
            id: 'custom_screening', name: 'Custom Screening', description: 'Screen candidate sequences.',
            experimental: false, icon: 'flask', stages: [{ tool: 'Boltz-2' }],
            preset_params: { template_model_id: 'boltz2', template_mode_id: 'predict' },
            user_params: [{ name: 'sequence', label: 'Target Sequence', type: 'string', required: true, ui_group: 'Inputs' }],
        };
        api.defaults.adapter = async (config) => {
            if (config.method === 'post' && config.url === '/api/jobs') {
                postedJobs.push(JSON.parse(String(config.data)));
                return { data: { id: 'job-new-1' }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/templates') return { data: [customTemplate], status: 200, statusText: 'OK', headers: {}, config };
            if (config.url === '/api/templates/custom_screening') return { data: customTemplate, status: 200, statusText: 'OK', headers: {}, config };
            if (config.url === '/api/models' || config.url === '/api/execution-targets' || config.url?.startsWith('/api/user-templates') || config.url?.startsWith('/api/jobs')) {
                return { data: [], status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
        };

        const container = await mountWithProviders(<JobSubmission />, '/submit');
        await flush(25);
        expect(container.textContent).toContain('New Experiment');
        expect(container.textContent).toContain('Custom Screening');

        await clickButtonByText(container, 'Experimental');
        expect(container.textContent).toContain('Choose active alpha:');
        await clickButtonByText(container, 'Workflows');

        const customCard = Array.from(container.querySelectorAll('h3')).find((el) => el.textContent?.includes('Custom Screening'))?.closest('div.group');
        expect(customCard).toBeTruthy();
        await act(async () => { (customCard as HTMLElement).click(); });
        await flush(25);

        expect(container.querySelector('[data-bms-template-config-shell="true"]')).toBeTruthy();
        const seqInput = container.querySelector('input[type="text"], textarea') as HTMLInputElement | HTMLTextAreaElement;
        expect(seqInput).toBeTruthy();
        await setInputValue(seqInput, 'MKTIIALSYIFCLVFADYKDDDDA');

        await clickButtonByText(container, 'Launch Experiment');
        await flush(25);
        expect(postedJobs).toHaveLength(1);
        expect(postedJobs[0]).toMatchObject({
            model_id: 'boltz2',
            mode: 'predict',
            params: { sequence: 'MKTIIALSYIFCLVFADYKDDDDA' },
        });
    });

    it('hydrates a manual model route and submits configured parameters', async () => {
        const postedJobs: Array<Record<string, unknown>> = [];
        const mpnnModel = {
            id: 'proteinmpnn', name: 'ProteinMPNN', category: 'sequence_design',
            modes: [{ id: 'design', name: 'Design', description: 'Inverse folding', params: ['temperature'] }],
            params: [{ name: 'temperature', label: 'Sampling Temp', type: 'string', default: '0.1', ui_group: 'Inputs' }],
        };
        api.defaults.adapter = async (config) => {
            if (config.method === 'post' && config.url === '/api/jobs') {
                postedJobs.push(JSON.parse(String(config.data)));
                return { data: { id: 'job-mpnn-1' }, status: 200, statusText: 'OK', headers: {}, config };
            }
            if (config.url === '/api/models') return { data: [mpnnModel], status: 200, statusText: 'OK', headers: {}, config };
            if (config.url === '/api/models/proteinmpnn') return { data: mpnnModel, status: 200, statusText: 'OK', headers: {}, config };
            if (config.url === '/api/templates' || config.url === '/api/execution-targets') {
                return { data: [], status: 200, statusText: 'OK', headers: {}, config };
            }
            return { data: {}, status: 200, statusText: 'OK', headers: {}, config };
        };

        const container = await mountWithProviders(<JobSubmission />, '/submit?model=proteinmpnn&mode=design');
        await flush(25);

        const nameInput = container.querySelector('input[aria-label="Sequence job name"]') as HTMLInputElement;
        expect(nameInput).toBeTruthy();
        await setInputValue(nameInput, 'mpnn-smoke-run');
        await clickButtonByText(container, 'Launch Experiment');
        await flush(25);

        expect(postedJobs).toHaveLength(1);
        expect(postedJobs[0]).toMatchObject({
            name: 'mpnn-smoke-run',
            model_id: 'proteinmpnn',
            mode: 'design',
            params: { temperature: '0.1' },
        });
    });
});
