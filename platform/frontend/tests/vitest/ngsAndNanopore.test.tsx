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

    it('retires unmount capability revocation on AlignmentAccessPageLifetime (Decision D2) and supports multi-contig IGV ranges', async () => {
        const { IGV_LOCUS_TRACK_ID, IGV_LOCUS_TRACK_NAME, parseLocalIgvRange } = await import('../../src/lib/ngsAlignmentViewer');
        const ref = { current: 0 };
        await mount(<AlignmentAccessPageLifetime jobId="job-ont-1" queryClient={queryClient} recoveryGenerationRef={ref} />);
        await act(async () => {
            root?.unmount();
            root = null;
        });
        expect(mockState.disposeAlignmentAccess).not.toHaveBeenCalled();
        expect(IGV_LOCUS_TRACK_ID).toBe('ngs-alignment-locus-slice');
        expect(IGV_LOCUS_TRACK_NAME).toBe('Locus reads');
        expect(parseLocalIgvRange('contig2:10-200', 'contig1', 500, [
            { contig: 'contig1', length_bp: 500 },
            { contig: 'contig2', length_bp: 300 },
        ])).toBe('contig2:10-200');
        expect(parseLocalIgvRange('contig2:10-400', 'contig1', 500, [
            { contig: 'contig1', length_bp: 500 },
            { contig: 'contig2', length_bp: 300 },
        ])).toBeNull();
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

    it('validates Slice 2 fixes: Contract A additive parsing, circular strand-aware motifs, all Dorado mod codes, sub_monomer band, sparse pileup lookup, and deep-link routing', async () => {
        const { parseOntFastqQcResult } = await import('../../src/lib/ontFastqQcResult');
        const { buildDamDcmCalls } = await import('../../src/features/ngs/toolkit/methylationParser');
        const { parseBedTopLoci } = await import('../../src/features/ngs/toolkit/reportParsers');
        const { classifyReadLengthFallback } = await import('../../src/features/ngs/toolkit/useMultimerAnalysis');
        const { findNearestPileupRowIndex } = await import('../../src/components/ngs/PileupChromatogram');
        const { ngsToolkitViewFromSearch } = await import('../../src/lib/ngsResultRouting');

        // W4-B5 + Contract A: additive methylation_summary and multimer_summary pass without closed-key failure
        const parsed = parseOntFastqQcResult({
            schema: 'bms.ngs.fastq-qc-result.v1',
            job: { id: 'job-c-a', name: 'A', status: 'completed', queue_status: 'completed', workflow_id: 'ont_fastq_qc', input_mode: 'fastq', created_at: null, started_at: null, completed_at: null, error_message: null },
            authority: { sequence_qc_manifest_sha256: 'a'.repeat(64), construct_verification_manifest_sha256: 'b'.repeat(64), reference_sequence_sha256: 'c'.repeat(64), artifact_set_sha256: 'd'.repeat(64), declared_artifact_count: 1, present_artifact_count: 1, unavailable_artifact_count: 0, manifest_readiness: 'ready', alignment_readiness: 'ready' },
            artifacts: [],
            alignment_sessions: [],
            summary: {},
            alignment: {},
            read_length_histogram: { method: 'fixed_width_v1', source_row_count: 0, bin_width_bp: 100, bins: [] },
            coverage: { method: 'minmax_envelope_v1', source_row_count: 0, maximum_point_count: 2048, bucket_width_rows: 1, minimum_depth: 0, minimum_depth_position_1based: 1, depth_basis: 'samtools_depth_aa_default_filters_excludes_deletions_v1', depth_unit: 'base_covering_alignment_records', tie_breaking: 'minimum:earliest_position;maximum:earliest_position', endpoint_policy: 'natural_bucket_extrema_only', circular_policy: 'linearized_1based_reference_order_no_wrap', construction_attestation: { validator: 'bms.ngs.fastq-qc-result-construction-validator.v1', source_rows_sha256: 'e'.repeat(64), source_row_count: 0, projection_sha256: 'f'.repeat(64), validated_at: '2026-01-01T00:00:00Z' }, points: [] },
            verification: { verdict: 'PASS', reason_codes: [], summary: {}, checks: {}, variants: [], threshold_profile: {} },
            stages: [],
            execution_resources: { accelerator_applicability: 'not_applicable', reason: 'fastq', dorado_invoked: false, scheduler_gpu_assignment: null, configured_dorado_device_ignored: null, evidence_status: 'unavailable', receipt_schema: null, receipt_id: null, receipt_sha256: null, run_attempt_id: null, gpu_index: null, gpu_uuid: null, admitted_vram_bytes: null, execution_invocation_id: null, outcome: null, admitted_cpu_threads: null, observed_memory_peak_bytes: null, observed_pids_peak: null },
            methylation_summary: { source_mode: 'modkit_pileup', reference_topology: 'circular', codes: [{ code: '21839', label: '4mC', canonical_base: 'C', total_valid_cov: 40, modified_calls: 36, mean_percent_modified: 90, strands: { plus: 20, minus: 20 } }], motifs: [], positions: [] },
            multimer_summary: { source_mode: 'dimer_qc', reference_length_bp: 5000, bins: [{ start_bp: 0, end_bp: 1000, count: 12, category: 'sub_monomer' }], dimer_split_fraction: 0.15, total_reads: 12 },
        }, 'job-c-a');
        expect(parsed.methylation_summary?.codes[0].code).toBe('21839');
        expect(parsed.multimer_summary?.bins[0].category).toBe('sub_monomer');

        // W4-B1: parseBedTopLoci preserves all Dorado mod codes (h, 21839, 17802, 17596, 69426)
        const bedText = [
            'ref\t10\t11\th\t0\t+\t10\t11\t0\t30\t62.5',
            'ref\t20\t21\t21839\t0\t-\t20\t21\t0\t45\t88.0',
            'ref\t30\t31\t17802\t0\t+\t30\t31\t0\t25\t74.0',
        ].join('\n');
        const loci = parseBedTopLoci(bedText, 10);
        expect(loci.map((l) => l.code).sort()).toEqual(['17802', '21839', 'h']);

        // W4-B2: strand-aware lookup and circular origin-spanning GATC motif
        const fasta = '>circ\nTCAAAAAAAGA\n'; // length 11: indices 9..10 + 0..1 = GATC spanning origin (start=9, plus=11, minus=1)
        const records = [
            { chrom: 'circ', position: 11, code: 'a', strand: '+', percentModified: 95, coverage: 50, context: 'a' },
            { chrom: 'circ', position: 11, code: 'a', strand: '-', percentModified: 5, coverage: 50, context: 'a' },
            { chrom: 'circ', position: 1, code: 'a', strand: '-', percentModified: 92, coverage: 48, context: 'a' },
        ];
        const circularCalls = buildDamDcmCalls(records, fasta, 'circular');
        expect(circularCalls.damSites.length).toBe(2);
        const damPlus = circularCalls.damSites.find((s) => s.strand === '+');
        const damMinus = circularCalls.damSites.find((s) => s.strand === '-');
        expect(damPlus?.position).toBe(11);
        expect(damPlus?.percentModified).toBe(95); // NOT polluted by '-' strand at position 11
        expect(damMinus?.position).toBe(1);
        expect(damMinus?.percentModified).toBe(92);
        expect(buildDamDcmCalls(records, fasta, 'linear').damSites.length).toBe(0);

        // W4-B3: short fragments are sub_monomer, never monomer_band
        const cutoffs = { subMonomerCutoff: 3750, dimerCutoff: 7500, trimerCutoff: 12500, tetramerCutoff: 17500 };
        expect(classifyReadLengthFallback(250, cutoffs)).toBe('sub_monomer');
        expect(classifyReadLengthFallback(5000, cutoffs)).toBe('monomer_band');
        expect(classifyReadLengthFallback(10000, cutoffs)).toBe('dimer_band');
        expect(classifyReadLengthFallback(15000, cutoffs)).toBe('multimer_band');

        // W4-B4: sparse pileup coordinate lookup
        const sparseRows = [
            { position: 100, called: 'A', shares: { A: 1, C: 0, G: 0, T: 0 } },
            { position: 150, called: 'C', shares: { A: 0, C: 1, G: 0, T: 0 } },
            { position: 500, called: 'G', shares: { A: 0, C: 0, G: 1, T: 0 } },
        ];
        expect(findNearestPileupRowIndex(sparseRows, 150)).toBe(1);
        expect(findNearestPileupRowIndex(sparseRows, 480)).toBe(2);

        // W2b: deep-link routing
        expect(ngsToolkitViewFromSearch('?run_id=run-42')).toBe('instrument');
        expect(ngsToolkitViewFromSearch('?reference_set_id=rs-1&source_job_id=job-9')).toBe('runs');
    });

    it('saves PlasmidSummary consensus to MolBio and stages Alignments/MolBio handoffs', async () => {
        const { PlasmidSummaryPanel } = await vi.importActual<typeof import('../../src/components/ngs/PlasmidSummaryPanel')>('../../src/components/ngs/PlasmidSummaryPanel');
        const { api } = await import('../../src/lib/api');
        const { consumeAlignmentsFastaHandoff, consumeMolBioAlignmentHandoff } = await import('../../src/lib/ngsResultRouting');

        const getSpy = vi.spyOn(api, 'get').mockResolvedValue({
            data: {
                schema: 'bms.ngs.plasmid-summary-response.v1',
                job_id: 'job-plasmid-1',
                summary: {
                    schema: 'bms.ngs.plasmid-summary.v1',
                    sample: 'pUC19_clone1',
                    expected_sequence_provided: true,
                    coordinates: 'consensus',
                    topology: 'circular',
                    consensus: { name: 'pUC19_clone1', length_bp: 16, sequence: 'ATGCGTACGTAGCTAG', source: 'sample.final.fasta' },
                    reads: { total_reads: 500, total_bases: 8000, longest_read_bp: 16, source: 'read_lengths.tsv' },
                    alignment: { mapped_reads: 495, unmapped_reads: 5, source: 'stats.tsv' },
                    coverage: { positions: 16, positions_with_reads: 16, covered_fraction: 1, mean_depth: 500, minimum_depth: 450, maximum_depth: 550, source: 'per_base.tsv', points: [] },
                    read_length_histogram: { bin_width_bp: 100, source: 'read_lengths.tsv', bins: [] },
                    features: [{ name: 'AmpR', start: 2, end: 12, strand: 1 }],
                    features_source: 'sample.annotations.bed',
                },
                files: [],
                download_all: { url: '/api/jobs/job-plasmid-1/ngs-plasmid-summary/download-all', included: [], left_out: [] },
            },
        });
        const postSpy = vi.spyOn(api, 'post').mockResolvedValue({
            data: {
                schema: 'bms.molbio.ngs-consensus-save.v1',
                sequence_id: 'seq-saved-1',
                revision_id: 'rev-saved-1',
                name: 'pUC19_clone1',
                length: 16,
                is_circular: true,
                topology: 'circular',
                gc_content: 50,
                feature_count: 1,
                features_source: 'plannotate_gbk',
                consensus_source: 'assembly/wf_clone_out/sample.annotations.gbk',
                source_job_id: 'job-plasmid-1',
                project_id: 'proj-42',
                project_linked: true,
                project_link_mode: 'domain_state_member',
                designer_href: '/designer?molbio_sequence_id=seq-saved-1&molbio_revision_id=rev-saved-1&project_id=proj-42',
            },
        });

        try {
            await mount(<PlasmidSummaryPanel jobId="job-plasmid-1" projectId="proj-42" />);
            await vi.waitFor(() => {
                expect(host?.querySelector('[data-testid="plasmid-save-to-molbio"]')).not.toBeNull();
            });
            const saveBtn = host!.querySelector<HTMLButtonElement>('[data-testid="plasmid-save-to-molbio"]')!;
            await act(async () => { saveBtn.click(); });
            await vi.waitFor(() => {
                expect(host?.querySelector('[data-testid="plasmid-saved-molbio-banner"]')).not.toBeNull();
            });
            expect(postSpy).toHaveBeenCalledWith('/api/molbio/sequences/from-ngs-consensus', expect.objectContaining({
                job_id: 'job-plasmid-1',
                project_id: 'proj-42',
                include_plannotate_annotations: true,
            }));
            expect(host?.textContent).toContain('linked to project');

            const msaLink = host!.querySelector<HTMLAnchorElement>('[data-testid="plasmid-send-to-alignments"]')!;
            expect(msaLink.getAttribute('href')).toContain('/alignments?');
            expect(msaLink.getAttribute('href')).toContain('project_id=proj-42');
            msaLink.addEventListener('click', (e) => e.preventDefault());
            await act(async () => { msaLink.click(); });
            const stagedMsa = consumeAlignmentsFastaHandoff();
            expect(stagedMsa?.fasta).toContain('>pUC19_clone1');
            expect(stagedMsa?.fasta).toContain('ATGCGTACGTAGCTAG');
            expect(stagedMsa?.plasmidPreset).toBe(true);

            const compareLink = host!.querySelector<HTMLAnchorElement>('[data-testid="plasmid-compare-in-molbio"]')!;
            expect(compareLink.getAttribute('href')).toContain('/designer?panel=alignment');
            compareLink.addEventListener('click', (e) => e.preventDefault());
            await act(async () => { compareLink.click(); });
            const stagedMolBio = consumeMolBioAlignmentHandoff();
            expect(stagedMolBio?.queryName).toBe('pUC19_clone1');
            expect(stagedMolBio?.querySequence).toBe('ATGCGTACGTAGCTAG');
        } finally {
            getSpy.mockRestore();
            postSpy.mockRestore();
        }
    });

    it('renders ProjectHubPage Launch Sequencing link and detaches NGS jobs via /detach', async () => {
        const { ProjectHubPage } = await import('../../src/components/project-manager/ProjectHubPage');
        const { api } = await import('../../src/lib/api');
        const getSpy = vi.spyOn(api, 'get').mockImplementation(async (url) => {
            const u = String(url);
            if (u.includes('/api/projects/proj-hub-1/hub')) {
                return {
                    data: {
                        next_cursor: null,
                        capabilities: { has_in_silico: false, has_molbio: true, has_ngs_ont: true, has_stats: false },
                        project: {
                            id: 'proj-hub-1',
                            name: 'Sequencing Hub',
                            description: 'ONT verification',
                            lifecycle_state: 'active',
                            project_scope: 'global',
                            created_at: '2026-12-01T00:00:00Z',
                            updated_at: '2026-12-01T00:00:00Z',
                            experiments: [],
                            workflow_setups: [],
                            linked_local_projects: [],
                        },
                        counts: { in_silico: 0, molecular_sequences: 0, molecular_operations: 0, ngs_ont: 1, alignments: 0 },
                        sections: {
                            in_silico: [],
                            analytics_runs: [],
                            molecular_sequences: [],
                            molecular_operations: [],
                            ngs_ont_and_alignments: [
                                {
                                    id: 'job-ont-7',
                                    title: 'Clone QC #7',
                                    subtitle: 'clone validation',
                                    kind: 'ngs_job',
                                    badges: ['wf_clone_validation'],
                                    status: 'completed',
                                    experiment_id: null,
                                    updated_at: '2026-12-01T00:00:00Z',
                                    open_href: '/ngs?section=analyses&job_id=job-ont-7',
                                    detach: {
                                        method: 'detach_project_item',
                                        kind: 'ngs_job',
                                        target_id: 'job-ont-7',
                                        receipt_id: 'rcpt-7',
                                        domain_experiment_id: '',
                                        expected_state_revision_id: '',
                                        experiment_id: null,
                                    },
                                },
                            ],
                        },
                    },
                };
            }
            return { data: { items: [], next_cursor: null } };
        });
        const postSpy = vi.spyOn(api, 'post').mockResolvedValue({
            data: { schema: 'bms.project.detach-result.v1', detached: true, project_id: 'proj-hub-1', target_id: 'job-ont-7', kind: 'ngs_job', removed: { receipts: 1 } },
        });
        try {
            await mount(<ProjectHubPage projectId="proj-hub-1" />, '/projects/proj-hub-1');
            await vi.waitFor(() => {
                expect(host?.querySelector('[data-testid="project-hub-launch-ngs"]')).not.toBeNull();
            });
            const launchLink = host!.querySelector<HTMLAnchorElement>('[data-testid="project-hub-launch-ngs"]')!;
            expect(launchLink.getAttribute('href')).toBe('/ngs?project_id=proj-hub-1');
            // Expand NGS / ONT & alignments section and click Remove
            const sectionHeading = host!.querySelector<HTMLButtonElement>('#section-ngs-align-heading')!;
            await act(async () => { sectionHeading.click(); });
            const removeBtn = Array.from(host!.querySelectorAll('button')).find((b) => b.textContent === 'Remove');
            expect(removeBtn).toBeDefined();
            await act(async () => { removeBtn!.click(); });
            await vi.waitFor(() => {
                expect(postSpy).toHaveBeenCalledWith('/api/projects/proj-hub-1/detach', expect.objectContaining({
                    target_id: 'job-ont-7',
                    kind: 'ngs_job',
                    receipt_id: 'rcpt-7',
                }));
            });
        } finally {
            getSpy.mockRestore();
            postSpy.mockRestore();
        }
    });
});
