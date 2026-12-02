import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Job, JobLogs, OntSignalWorkbenchCapabilities } from '../../src/lib/api';
import type { AlignmentRead, AlignmentSession } from '../../src/lib/ngsAlignmentSession';

const mockState = vi.hoisted(() => ({
    fetchJobs: vi.fn(),
    fetchFullJob: vi.fn(),
    fetchJobStages: vi.fn(),
    fetchJobLogs: vi.fn(),
    fetchOntBasecallDevices: vi.fn(),
    fetchNucleotideSequences: vi.fn(),
    fetchMolBioNgsSummaries: vi.fn(),
    submitOntNgsJob: vi.fn(),
    fetchOntSignalWorkbenchCapabilities: vi.fn(),
    fetchOntMoveSources: vi.fn(),
    fetchOntSignalMappingProfiles: vi.fn(),
    fetchOntExternalMoveBamCandidates: vi.fn(),
    createOntSignalViewerSession: vi.fn(),
    updateOntSignalViewerSession: vi.fn(),
    fetchAlignmentSessions: vi.fn(),
    fetchAlignmentReads: vi.fn(),
    disposeAlignmentAccess: vi.fn(),
    updateQueryParams: vi.fn(),
}));

vi.mock('../../src/lib/api', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../src/lib/api')>();
    return {
        ...actual,
        fetchJobs: (...args: unknown[]) => mockState.fetchJobs(...args),
        fetchFullJob: (...args: unknown[]) => mockState.fetchFullJob(...args),
        fetchJobStages: (...args: unknown[]) => mockState.fetchJobStages(...args),
        fetchJobLogs: (...args: unknown[]) => mockState.fetchJobLogs(...args),
        fetchOntBasecallDevices: (...args: unknown[]) => mockState.fetchOntBasecallDevices(...args),
        fetchNucleotideSequences: (...args: unknown[]) => mockState.fetchNucleotideSequences(...args),
        fetchMolBioNgsSummaries: (...args: unknown[]) => mockState.fetchMolBioNgsSummaries(...args),
        submitOntNgsJob: (...args: unknown[]) => mockState.submitOntNgsJob(...args),
        fetchOntSignalWorkbenchCapabilities: (...args: unknown[]) => mockState.fetchOntSignalWorkbenchCapabilities(...args),
        fetchOntMoveSources: (...args: unknown[]) => mockState.fetchOntMoveSources(...args),
        fetchOntSignalMappingProfiles: (...args: unknown[]) => mockState.fetchOntSignalMappingProfiles(...args),
        fetchOntExternalMoveBamCandidates: (...args: unknown[]) => mockState.fetchOntExternalMoveBamCandidates(...args),
        createOntSignalViewerSession: (...args: unknown[]) => mockState.createOntSignalViewerSession(...args),
        updateOntSignalViewerSession: (...args: unknown[]) => mockState.updateOntSignalViewerSession(...args),
    };
});

vi.mock('../../src/lib/ngsAlignmentSession', async (importOriginal) => {
    const actual = await importOriginal<typeof import('../../src/lib/ngsAlignmentSession')>();
    return {
        ...actual,
        fetchAlignmentSessions: (...args: unknown[]) => mockState.fetchAlignmentSessions(...args),
        fetchAlignmentReads: (...args: unknown[]) => mockState.fetchAlignmentReads(...args),
        disposeAlignmentAccess: (...args: unknown[]) => mockState.disposeAlignmentAccess(...args),
    };
});

vi.mock('../../src/lib/ngsArtifacts', () => ({
    useNgsArtifacts: () => ({ data: { artifacts: [], igv: [] }, isError: false }),
    hasPublishedReadsBam: () => false,
    ngsArtifactUrl: (path: string) => `/api/artifacts/${encodeURIComponent(path)}`,
}));

vi.mock('../../src/components/experiments/GlobalExperimentContext', () => ({
    useGlobalExperimentContext: () => ({
        workspaceId: null,
        globalExperimentId: null,
        domainExperimentId: null,
        stateRevisionId: null,
        selectedDomainExperiment: null,
        availability: { status: 'unavailable', reason: '' },
        updateQueryParams: mockState.updateQueryParams,
        contextHref: (path: string, extra?: Record<string, string | null | undefined>) => {
            const params = new URLSearchParams();
            for (const [k, v] of Object.entries(extra || {})) {
                if (v) params.set(k, v);
            }
            const q = params.toString();
            return q ? `${path}?${q}` : path;
        },
    }),
}));

vi.mock('../../src/components/useLiveGpuCatalog', () => ({
    useLiveGpuCatalog: () => ({ gpuOptions: [{ index: 0, label: 'GPU 0 · RTX 4090' }] }),
}));
vi.mock('../../src/components/ExecutionTargetPicker', () => ({ ExecutionTargetPicker: () => <div data-testid="execution-target-picker" /> }));
vi.mock('../../src/components/molbio-ngs/NgsMolBioProjectHub', () => ({ default: () => <div data-testid="molbio-project-hub" /> }));
vi.mock('../../src/components/molbio-ngs/ExperimentReferenceLinks', () => ({ default: () => <div data-testid="experiment-ref-links" /> }));
vi.mock('../../src/components/ngs/OntInstrumentPanel', () => ({ OntInstrumentPanel: () => <div data-testid="ont-instrument-panel" /> }));
vi.mock('../../src/components/ngs/OntRawSignalPanel', () => ({ OntRawSignalPanel: () => <div data-testid="ont-raw-signal-panel" /> }));
vi.mock('../../src/components/ngs/PlasmidSummaryPanel', () => ({ PlasmidSummaryPanel: () => null }));
vi.mock('../../src/components/ngs/BarcodeUnitsPanel', () => ({ BarcodeUnitsPanel: () => null }));
vi.mock('../../src/components/ngs/PooledAssignmentReviewPanel', () => ({ PooledAssignmentReviewPanel: () => null }));
vi.mock('../../src/components/ngs/NgsArtifactDownloads', () => ({ NgsArtifactDownloads: () => null }));
vi.mock('../../src/components/ngs/NativeResultProjectAttach', () => ({ NativeResultProjectAttach: () => null }));
vi.mock('../../src/components/ngs/OntReadReportPanel', () => ({ OntReadReportPanel: () => null }));
vi.mock('../../src/components/ngs/OntReadSquigglePanel', () => ({ OntReadSquigglePanel: () => null }));
vi.mock('../../src/components/ngs/useSequenceQcManifest', () => ({
    useSequenceQcManifest: () => ({ status: 'missing', manifest: null, message: null }),
}));
vi.mock('../../src/components/ngs/useOntFastqQcResult', () => ({
    useOntFastqQcResult: () => ({ result: null, loading: false, error: null, accessDenied: false }),
}));

import { AlignmentAccessPageLifetime, NGSToolkit } from '../../src/components/NGSToolkit';
import { NanoporeTemplate } from '../../src/components/NanoporeTemplate';
import { ReadAndSignalWorkbench } from '../../src/components/ngs/ReadAndSignalWorkbench';

const SAMPLE_JOB: Job = {
    id: 'job-ont-1',
    name: 'pUC19 Nanopore Run',
    model_id: 'nanopore',
    mode: 'basecall_dna',
    status: 'completed',
    created_at: '2026-12-01T12:00:00Z',
    params: { pod5_dir: '/data/run1/pod5', dorado_model: 'sup', run_modkit: false, run_fastq_qc: false },
    stage_outputs: { align: ['/data/run1/aligned.bam'] },
} as unknown as Job;

const SAMPLE_SESSION: AlignmentSession = {
    session_id: 'sess-1',
    mode: 'primary',
    ready: true,
    unavailable_reason: null,
    reference: { contig: 'pUC19', length_bp: 2686 },
    artifacts: {
        alignment: { url: '/api/a.bam', sha256: 'aa', size_bytes: 1024, source_manifest_sha256: 'mm' },
        alignment_index: { url: '/api/a.bam.bai', sha256: 'bb', size_bytes: 256, source_manifest_sha256: 'mm' },
        reference: { url: '/api/ref.fa', sha256: 'cc', size_bytes: 2700, source_manifest_sha256: 'mm' },
        reference_index: { url: '/api/ref.fa.fai', sha256: 'dd', size_bytes: 64, source_manifest_sha256: 'mm' },
    },
} as unknown as AlignmentSession;

const SAMPLE_READS: AlignmentRead[] = [
    {
        read_id: 'read-alpha',
        contig: 'pUC19',
        start_1based: 25,
        end_1based: 224,
        length: 200,
        strand: '+',
        mapq: 60,
        cigar: '200M',
        mismatches: 0,
        insertions: 0,
        deletions: 0,
        soft_clips: 0,
    } as unknown as AlignmentRead,
    {
        read_id: 'read-beta',
        contig: 'pUC19',
        start_1based: 100,
        end_1based: 349,
        length: 250,
        strand: '-',
        mapq: 55,
        cigar: '250M',
        mismatches: 2,
        insertions: 0,
        deletions: 0,
        soft_clips: 0,
    } as unknown as AlignmentRead,
];

let host: HTMLDivElement | null = null;
let root: Root | null = null;
let queryClient: QueryClient;

async function flush(turns = 4) {
    for (let i = 0; i < turns; i += 1) {
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 0));
        });
    }
}

function setInputValue(input: HTMLInputElement, value: string) {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')?.set;
    setter?.call(input, value);
    input.dispatchEvent(new Event('input', { bubbles: true }));
    input.dispatchEvent(new Event('change', { bubbles: true }));
}

async function mount(node: React.ReactElement, initialEntry = '/ngs?view=runs&job_id=job-ont-1') {
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);
    await act(async () => {
        root?.render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter initialEntries={[initialEntry]}>{node}</MemoryRouter>
            </QueryClientProvider>,
        );
    });
    await flush();
}

beforeEach(() => {
    vi.clearAllMocks();
    Element.prototype.scrollIntoView = vi.fn();
    queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
    mockState.fetchJobs.mockResolvedValue({ data: { jobs: [SAMPLE_JOB], total: 1 } });
    mockState.fetchFullJob.mockResolvedValue(SAMPLE_JOB);
    mockState.fetchJobStages.mockResolvedValue({ data: { job_id: SAMPLE_JOB.id, stage_outputs: SAMPLE_JOB.stage_outputs } });
    mockState.fetchJobLogs.mockResolvedValue({
        data: {
            job_name: SAMPLE_JOB.name,
            exit_code: 0,
            parsed_error: 'No errors detected',
            command_log: 'dorado basecaller sup pod5/',
            command_err: 'stderr diagnostic line',
            nextflow_log: 'nextflow complete',
        } as JobLogs,
    });
    mockState.fetchAlignmentSessions.mockResolvedValue([SAMPLE_SESSION]);
    mockState.fetchOntBasecallDevices.mockResolvedValue({ data: { devices: ['cuda:0', 'cpu'], default_device: 'cuda:0' } });
    mockState.fetchNucleotideSequences.mockResolvedValue({ data: [] });
    mockState.fetchMolBioNgsSummaries.mockResolvedValue({ data: { items: [], next_cursor: null } });
    mockState.submitOntNgsJob.mockResolvedValue({ data: { id: 'job-submitted-42' } });
    mockState.createOntSignalViewerSession.mockResolvedValue({
        viewer_session_id: 'vs-1',
        dataset_id: 'ds-1',
        run_id: 'run-1',
        observed_generation: 1,
        alignment_job_id: 'job-ont-1',
        alignment_session_id: 'sess-1',
        reference_revision_id: 'ref-rev-1',
        raw_representation_id: 'raw-rep-1',
        move_source_id: null,
        mapping_profile_id: null,
        contig: 'pUC19',
        locus_start: 1,
        locus_end: 500,
        selected_read_id: null,
        igv_state: {
            alignment_display_mode: 'EXPANDED',
            alignment_color_by: 'strand',
            alignment_group_by: 'none',
            reads_track_loaded: true,
        },
        signal_state: {
            mode: 'read',
            render_params: {
                downsample_method: 'lttb',
                max_points: 2000,
                normalize: 'raw',
                start_sample: 0,
                end_sample: null,
            },
            view_job_id: null,
            read_mapping_job_id: null,
            reference_mapping_job_id: null,
        },
    });
    mockState.updateOntSignalViewerSession.mockResolvedValue({});
    mockState.fetchOntSignalWorkbenchCapabilities.mockResolvedValue({
        ready: true,
        resolved: {
            raw_representation_id: 'raw-rep-1',
            move_source_id: null,
            mapping_profile_id: null,
            signal_to_read_mapping_job_id: null,
            signal_to_reference_mapping_job_id: null,
            calibration_job_id: null,
        },
        modes: {
            raw_waveform: { state: 'ready', reason: null },
            signal_to_read: { state: 'ready', reason: null },
            signal_to_reference: { state: 'unavailable', reason: 'Mapping required' },
            signal_pileup: { state: 'unavailable', reason: 'Mapping required' },
        },
    } as unknown as OntSignalWorkbenchCapabilities);
    mockState.fetchOntMoveSources.mockResolvedValue({ items: [] });
    mockState.fetchOntSignalMappingProfiles.mockResolvedValue({ items: [] });
    mockState.fetchOntExternalMoveBamCandidates.mockResolvedValue({ items: [] });
    mockState.fetchAlignmentReads.mockResolvedValue({ reads: SAMPLE_READS });
});

afterEach(async () => {
    if (root) {
        await act(async () => {
            root?.unmount();
        });
        root = null;
    }
    host?.remove();
    host = null;
    queryClient.clear();
});

describe('NGS Toolkit, NanoporeTemplate, and ReadAndSignalWorkbench', () => {
    it('mounts NGSToolkit runs table, inspects selected job, opens logs modal, and switches to Data Analysis', async () => {
        await mount(<NGSToolkit />, '/ngs?view=runs&job_id=job-ont-1');

        expect(host?.textContent).toContain('NGS Toolkit');
        expect(host?.textContent).toContain('pUC19 Nanopore Run');
        expect(host?.textContent).toContain('1 matching jobs');
        const inspector = host?.querySelector('[data-testid="ngs-run-inspector"]');
        expect(inspector?.textContent).toContain('job-ont-1');
        expect(inspector?.textContent).toContain('aligned.bam');
        expect(inspector?.textContent).toContain('Aligned BAM');

        const logsBtn = Array.from(host?.querySelectorAll('button') ?? []).find((b) => b.textContent === 'Logs');
        expect(logsBtn).toBeTruthy();
        await act(async () => { logsBtn?.click(); });
        await flush();
        expect(mockState.fetchJobLogs).toHaveBeenCalledWith('job-ont-1');
        expect(host?.textContent).toContain('Nanopore Run Logs');
        expect(host?.textContent).toContain('No errors detected');

        const stderrTab = Array.from(host?.querySelectorAll('button') ?? []).find((b) => b.textContent === 'stderr');
        await act(async () => { stderrTab?.click(); });
        expect(host?.textContent).toContain('stderr diagnostic line');

        const closeLogsBtn = Array.from(host?.querySelectorAll('button') ?? []).find((b) => b.textContent === 'Close');
        await act(async () => { closeLogsBtn?.click(); });
        expect(host?.textContent).not.toContain('Nanopore Run Logs');

        const launchTab = Array.from(host?.querySelectorAll('button') ?? []).find((b) => b.textContent === 'Data Analysis');
        await act(async () => { launchTab?.click(); });
        await flush();
        expect(host?.querySelector('[data-testid="ngs-job-input-section"]')).toBeTruthy();
    });

    it('disposes alignment access on AlignmentAccessPageLifetime unmount', async () => {
        const ref = { current: 0 };
        await mount(<AlignmentAccessPageLifetime jobId="job-ont-1" queryClient={queryClient} recoveryGenerationRef={ref} />);
        expect(mockState.disposeAlignmentAccess).not.toHaveBeenCalled();

        await act(async () => {
            root?.unmount();
            root = null;
        });
        expect(mockState.disposeAlignmentAccess).toHaveBeenCalledWith('job-ont-1');
    });

    it('mounts NanoporeTemplate, updates job name, validates, and submits a local POD5 basecalling job', async () => {
        const onBack = vi.fn();
        await mount(
            <NanoporeTemplate
                onBack={onBack}
                initialValues={{
                    jobName: 'Initial Basecall',
                    inputSource: 'pod5',
                    pod5Dir: '/data/run1/pod5',
                    runModkit: false,
                    runFastqQc: false,
                }}
            />,
            '/ngs?view=launch',
        );

        const reviewBar = host?.querySelector('[data-testid="ngs-review-bar"]');
        expect(reviewBar?.textContent).toContain('Initial Basecall');
        expect(reviewBar?.textContent).toContain('INPUT READY');

        const nameInput = host?.querySelector('input[placeholder="my_nanopore_run"]') as HTMLInputElement | null;
        expect(nameInput).toBeTruthy();
        await act(async () => {
            if (nameInput) setInputValue(nameInput, 'Verified Basecall Run');
        });
        expect(reviewBar?.textContent).toContain('Verified Basecall Run');

        const submitBtn = Array.from(host?.querySelectorAll('button') ?? []).find((b) => b.textContent === 'Review and submit');
        expect(submitBtn).toBeTruthy();
        expect(submitBtn?.hasAttribute('disabled')).toBe(false);
        await act(async () => { submitBtn?.click(); });
        await flush();
        expect(mockState.submitOntNgsJob).toHaveBeenCalledTimes(1);
        expect(mockState.submitOntNgsJob).toHaveBeenCalledWith(
            expect.any(String),
            expect.objectContaining({
                name: 'Verified Basecall Run',
                params: expect.objectContaining({ pod5_dir: '/data/run1/pod5' }),
            }),
        );

        const backBtn = host?.querySelector('button[aria-label="Back to NGS runs"]') as HTMLButtonElement | null;
        await act(async () => { backBtn?.click(); });
        expect(onBack).toHaveBeenCalledTimes(1);
    });

    it('mounts ReadAndSignalWorkbench, loads and filters locus reads, and navigates IGV', async () => {
        const onNavigateIgv = vi.fn();
        const onViewerSessionChange = vi.fn();
        await mount(
            <ReadAndSignalWorkbench
                datasetId="ds-1"
                runId="run-1"
                observedGeneration={1}
                alignmentJobId="job-ont-1"
                alignmentSession={SAMPLE_SESSION}
                referenceRevisionId="ref-rev-1"
                currentLocus={{ contig: 'pUC19', start: 1, end: 500 }}
                viewerSession={null}
                igvState={{
                    alignment_display_mode: 'EXPANDED',
                    alignment_color_by: 'strand',
                    alignment_group_by: 'none',
                    reads_track_loaded: true,
                }}
                onViewerSessionChange={onViewerSessionChange}
                onNavigateIgv={onNavigateIgv}
            />,
        );

        expect(host?.textContent).toContain('Read and signal');
        const loadReadsBtn = Array.from(host?.querySelectorAll('button') ?? []).find((b) => b.textContent === 'Reads in locus');
        expect(loadReadsBtn).toBeTruthy();
        await act(async () => { loadReadsBtn?.click(); });
        await flush();
        expect(mockState.fetchAlignmentReads).toHaveBeenCalledWith('job-ont-1', 'sess-1', expect.objectContaining({ contig: 'pUC19', start: 1, end: 500 }));

        const optionsBefore = host?.querySelectorAll('[role="option"]') ?? [];
        expect(optionsBefore.length).toBe(2);

        const searchInput = host?.querySelector('input[aria-label="Search eligible reads"]') as HTMLInputElement | null;
        expect(searchInput).toBeTruthy();
        await act(async () => {
            if (searchInput) setInputValue(searchInput, 'read-beta');
        });
        const optionsAfter = host?.querySelectorAll('[role="option"]') ?? [];
        expect(optionsAfter.length).toBe(1);
        await act(async () => { (optionsAfter[0] as HTMLButtonElement).click(); });
        expect(host?.textContent).toContain('read-beta');

        const locateBtn = Array.from(host?.querySelectorAll('button') ?? []).find((b) => b.textContent === 'Locate read in IGV');
        await act(async () => { locateBtn?.click(); });
        expect(onNavigateIgv).toHaveBeenCalledWith('pUC19', 100, 349, expect.any(String));
    });
});
