import React, { act, type ReactElement } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
    api,
    fetchDesignNormalizedMetrics,
    fetchJobNormalizedMetrics,
    submitJob,
    submitPreparedJobAction,
    type Design,
    type ProjectJobCard,
} from '../../src/lib/api';
import {
    formatBmsBlobRefSummary,
    isBmsBlobRef,
    sanitizeDisplayValue,
    stripBlobRefsForResubmission,
    type BmsBlobRef,
} from '../../src/lib/blobRefs';
import { parseScientificNativeMetric } from '../../src/lib/scientificViewerIdentity';
import { parseScientificPoint } from '../../src/lib/scientificAnalytics';
import { formatMetric as formatCohortMetric, metricLabel } from '../../src/lib/cohortAnalytics';
import { describeCohortMetric } from '../../src/lib/cohortMetricPresentation';
import { evidenceText } from '../../src/lib/binderEvidence';
import { ChainDetailsPanel } from '../../src/components/ChainDetailsPanel';
import { ResidueLineChart } from '../../src/components/MetricCharts';
import { BindCraft2SettingsReadback } from '../../src/components/BindCraft2NativeResults';
import { reviewExecutionPlan, type ExecutionPlanPreview } from '../../src/components/ExecutionPlanApproval';
import { ProtenixChemistryControls } from '../../src/components/ProtenixChemistryControls';
import { ParamField } from '../../src/components/ModelParameterField';
import { inferDesignAnalysisLens, inferDesignOutputSource } from '../../src/components/designOutputSource';
import { buildStructureViewerSummaryCards } from '../../src/components/structureViewerSemantics';
import { scalarEvidence } from '../../src/components/predictionScalarEvidence';
import { toOpenDDESequenceEntries } from '../../src/features/opendde/chemistryModel/hydrationAndSerializers';
import { extractCardHydrationDraft } from '../../src/features/jobSubmission/useProjectJobCard';
import { applyClonedJobDataAction } from '../../src/features/jobSubmission/jobSubmissionRouting';
import { normalizeAllowedRelativePath } from '../../src/features/ngs/toolkit/artifactPaths';
import { getValidationSourceDisplayName, getMetricColor } from '../../src/features/results/metricHelpers';
import { buildSelectedDesignMetricCards } from '../../src/features/results/designMetricCardBuilders';
import { buildSelectedDesignStageSettingsRows } from '../../src/features/results/designDetailBuilders';
import { ASCENDING_DEFAULT_SORT_FIELDS, SERVER_SORT_FIELDS, SORT_OPTIONS } from '../../src/features/results/constants';
import { buildStructureScalarMetricLayers } from '../../src/features/structureViewer/metricLayers';
import { CORE_METRICS } from '../../src/features/analytics/analyticsTypes';
import { PROTEIN_STATS_METRICS, type ProteinStatsCapabilitiesResponse } from '../../src/features/analytics/proteinAdvancedStatsApi';
import { ProteinAdvancedStatsPanel } from '../../src/features/analytics/ProteinAdvancedStatsPanel';
import { useLegacyAnalyticsState } from '../../src/features/analytics/useLegacyAnalyticsState';

const mounted: Array<{ root: Root; host: HTMLDivElement }> = [];

function mount(element: ReactElement) {
    const host = document.createElement('div');
    document.body.appendChild(host);
    const root = createRoot(host);
    act(() => {
        root.render(element);
    });
    mounted.push({ root, host });
    return { host, root };
}

afterEach(() => {
    while (mounted.length) {
        const item = mounted.pop()!;
        act(() => {
            item.root.unmount();
        });
        item.host.remove();
    }
    vi.restoreAllMocks();
});

const SAMPLE_BLOB_REF: BmsBlobRef = {
    __bms_blob_ref__: true,
    sha256: 'a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef0123456789abcdef0',
    ext: '.json.gz',
    encoding: 'gzip',
    kind: 'json',
    size_bytes: 262144,
    compressed_bytes: 40960,
    rel_path: 'blobs/sha256/a1/b2/a1b2c3d4e5f60718293a4b5c6d7e8f90123456789abcdef0123456789abcdef0.json.gz',
};

const SAMPLE_MSA_BLOB_REF: BmsBlobRef = {
    __bms_blob_ref__: true,
    sha256: 'fedcba9876543210fedcba9876543210fedcba9876543210fedcba9876543210',
    ext: '.a3m.gz',
    encoding: 'gzip',
    kind: 'text',
    size_bytes: 1048576,
    rel_path: 'blobs/sha256/fe/dc/fedcba9876543210.a3m.gz',
};

function makeDesign(overrides: Partial<Design> = {}): Design {
    return {
        id: 'design-1',
        job_id: 'job-1',
        name: 'sample_0',
        pdb_path: 'bms_results/job-1/sample_0.cif',
        num_helices: null,
        num_strands: null,
        rog: null,
        rfd_rog: null,
        mpnn_score: null,
        fampnn_psce: null,
        plddt_overall: 88.5,
        plddt_binder: null,
        plddt_target: null,
        pae_overall: 4.2,
        pae_interaction: 5.1,
        ptm: 0.84,
        conf_score: 0.81,
        rmsd_overall: null,
        rmsd_binder: null,
        ligand_iptm: null,
        affinity_score: null,
        binder_probability: null,
        iptm: 0.78,
        protein_iptm: 0.79,
        complex_iplddt: 0.85,
        complex_ipde: 1.9,
        disorder: 0.02,
        num_recycles: 3,
        has_clash: false,
        chains_ptm: null,
        pair_chains_iptm: null,
        residue_plddt: null,
        confidence_metrics: null,
        ipsae: 0.76,
        backbone_id: null,
        epitope_contact_count: null,
        epitope_min_distance: null,
        is_favorite: false,
        notes: null,
        created_at: '2026-12-11T00:00:00Z',
        ...overrides,
    };
}

describe('Scope 1: lazy residue_plddt and ResidueLineChart empty/non-finite safety', () => {
    it('renders em-dashes instead of NaN/Infinity when residue pLDDT is empty', () => {
        const { host } = mount(
            <ResidueLineChart residueNumbers={[]} plddt={[]} designName="externalized_design" />,
        );
        expect(host.textContent).not.toContain('NaN');
        expect(host.textContent).not.toContain('Infinity');
        expect(host.textContent).toContain('—');
        expect(host.textContent).toContain('0');
    });

    it('filters non-finite values while computing summary stats', () => {
        const { host } = mount(
            <ResidueLineChart
                residueNumbers={[1, 2, 3]}
                plddt={[90, Number.NaN, 70]}
                designName="partial_design"
            />,
        );
        expect(host.textContent).not.toContain('NaN');
        expect(host.textContent).toContain('80.0');
        expect(host.textContent).toContain('70.0');
        expect(host.textContent).toContain('90.0');
    });
});

describe('Scope 2: nullable chains_ptm and pair_chains_iptm (Protenix ions/ligands)', () => {
    const docRef = {
        documentId: 'primary',
        candidateId: 'design-ion',
        contentSha256: '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef',
        sourceKind: 'mmcif' as const,
    };

    it('parseScientificNativeMetric accepts null ion/ligand pTM and pair iPTM while rejecting invalid values', () => {
        const payload = {
            schema_name: 'core_protein_viewer_metric',
            schema_version: 1,
            contract_revision: 1,
            design_id: 'design-ion',
            design_name: 'protenix_mg_gtp',
            metric: 'chain_metrics',
            status: 'ok',
            reason: null,
            document: docRef,
            artifact_sha256: docRef.contentSha256,
            producer_binding: { candidate_id: 'design-ion', document_id: 'primary' },
            axis: {
                candidate_id: 'design-ion',
                document_id: 'primary',
                source_sha256: docRef.contentSha256,
                residues: [
                    { index: 0, chain_id: 'A', residue_name: 'ALA', insertion_code: '', selected_model: 1, selected_altloc: '', auth_asym_id: 'A', auth_seq_id: 1, label_asym_id: 'A', label_seq_id: 1, source_entity_id: '1', entity_instance_id: 'A' },
                    { index: 1, chain_id: 'B', residue_name: 'MG', insertion_code: '', selected_model: 1, selected_altloc: '', auth_asym_id: 'B', auth_seq_id: 1, label_asym_id: 'B', label_seq_id: 1, source_entity_id: '2', entity_instance_id: 'B' },
                ],
            },
            native_positions: [0, 1],
            chain_index_map: [
                { native_asym_id: 0, source_chain_index: 0, output_asym_id: 0, chain_id: 'A', native_entity_id: 1, native_sym_id: 1 },
                { native_asym_id: 1, source_chain_index: 1, output_asym_id: 1, chain_id: 'B', native_entity_id: 2, native_sym_id: 1 },
            ],
            chains_ptm: { '0': 0.91, '1': null },
            pair_chains_iptm: {
                '0': { '0': 0.91, '1': null },
                '1': { '0': null, '1': null },
            },
            role_assignment: null,
            role_reason: 'missing_role_assignment',
        };

        const parsed = parseScientificNativeMetric(payload, docRef, 'chain_metrics', 'design-ion');
        expect(parsed.status).toBe('ok');
        if (parsed.status === 'ok') {
            expect(parsed.chains[0].ptm).toBe(0.91);
            expect(parsed.chains[1].ptm).toBeNull();
            expect(parsed.pairChainsIptm['0']['1']).toBeNull();
            expect(parsed.pairChainsIptm['1']['1']).toBeNull();
        }

        const invalid = { ...payload, chains_ptm: { '0': 1.5, '1': null } };
        expect(parseScientificNativeMetric(invalid, docRef, 'chain_metrics', 'design-ion').status).toBe('unavailable');
    });

    it('ChainDetailsPanel renders nullable legacy dict and array scores without coercing null to 0.00', () => {
        const design = makeDesign({
            id: 'design-ion-legacy',
            chains_ptm: { '0': 0.89, '1': null, '2': 0.72 },
            pair_chains_iptm: {
                '0': { '0': 0.89, '1': null, '2': 0.65 },
                '1': { '0': null, '1': null, '2': null },
                '2': { '0': 0.64, '1': null, '2': 0.72 },
            },
        });

        const { host } = mount(<ChainDetailsPanel design={design} />);
        expect(host.textContent).toContain('0.890');
        expect(host.textContent).toContain('0.720');
        expect(host.textContent).toContain('—');
        expect(host.textContent).not.toContain('0.000');
        expect(host.textContent).not.toContain('0.00');

        const rows = host.querySelectorAll('tbody tr');
        expect(rows.length).toBe(3);
        rows.forEach((tr) => {
            expect(tr.querySelectorAll('td').length).toBe(4); // row label + 3 columns
        });
    });

    it('ChainDetailsPanel native mode renders nullable ion/ligand entries cleanly without crashing', () => {
        const design = makeDesign({
            id: 'design-ion',
            scientific_structure_document: docRef,
        });
        const nativeMetric = {
            status: 'ok' as const,
            reason: null,
            metric: 'chain_metrics' as const,
            document: docRef,
            artifactSha256: docRef.contentSha256,
            residues: [],
            values: [],
            chains: [
                { providerIndex: '0', chainId: 'A', residues: [{ documentId: 'primary', authAsymId: 'A', authSeqId: 1 }], ptm: 0.88 },
                { providerIndex: '1', chainId: 'B', residues: [{ documentId: 'primary', authAsymId: 'B', authSeqId: 1 }], ptm: null },
            ],
            pairChainsIptm: {
                '0': { '0': 0.88, '1': null },
                '1': { '0': null, '1': null },
            },
        };
        const { host } = mount(<ChainDetailsPanel design={design} nativeMetric={nativeMetric} />);
        expect(host.textContent).toContain('Chain A · pTM 0.880');
        expect(host.textContent).toContain('Chain B · pTM —');
        expect(host.textContent).not.toContain('0.000');
    });
});

describe('Scope 3: relative filesystem path handling', () => {
    it('detects output source and analysis lens for BMS_DATA_DIR-relative and Windows-separator paths', () => {
        expect(inferDesignOutputSource({ name: 'sample_1', pdb_path: 'boltzgen/run_1/design_0.cif' })).toBe('boltzgen');
        expect(inferDesignOutputSource({ name: 'sample_2', pdb_path: 'confornets/sample_0.pdb' })).toBe('confornets');
        expect(inferDesignOutputSource({ name: 'sample_3', pdb_path: 'bms_results\\job_1\\final\\esmfold2\\m0.pdb' })).toBe('esmfold2');
        expect(inferDesignAnalysisLens({
            name: 'm1',
            pdb_path: 'bms_results/job_2/ppiflow/m1.mmcif',
            analysis_contract_id: 'ppiflow_v1',
        })).toBe('ppiflow');
        expect(inferDesignAnalysisLens({
            name: 'f1',
            pdb_path: 'bms_results\\job_3\\frustratometer\\f1.pdb',
            analysis_contract_id: 'frust_v1',
        })).toBe('pytorch_frustratometer');
    });

    it('normalizes ./-prefixed relative paths and extracts validation source stems cleanly', () => {
        expect(normalizeAllowedRelativePath('./bms_results/job_1/run/')).toBe('bms_results/job_1/run');
        expect(normalizeAllowedRelativePath('bms_results\\job_2\\run\\')).toBe('bms_results/job_2/run');
        expect(getValidationSourceDisplayName({
            name: 'val_0',
            source_pdb_path: 'bms_results\\job_1\\candidate_A.mmcif',
        })).toBe('candidate_A');
    });
});

describe('Scope 4: Tier-2 __bms_blob_ref__ sanitization across inspectors, forms, and clone flows', () => {
    it('detects, formats, sanitizes, and strips blob refs while migrating MSA refs to path keys', () => {
        expect(isBmsBlobRef(SAMPLE_BLOB_REF)).toBe(true);
        expect(isBmsBlobRef({ __bms_blob_ref__: true })).toBe(false);
        expect(formatBmsBlobRefSummary(SAMPLE_BLOB_REF)).toContain('Externalized json payload');
        expect(formatBmsBlobRefSummary(SAMPLE_BLOB_REF)).toContain('256.0 KB');
        expect(formatBmsBlobRefSummary(SAMPLE_BLOB_REF)).not.toContain('__bms_blob_ref__');

        const display = sanitizeDisplayValue({
            selection_manifest: SAMPLE_BLOB_REF,
            nested: [SAMPLE_MSA_BLOB_REF, 'keep'],
        }) as Record<string, unknown>;
        expect(JSON.stringify(display)).not.toContain('__bms_blob_ref__');
        expect(String(display.selection_manifest)).toContain('Externalized json payload');

        const stripped = stripBlobRefsForResubmission({
            execution_plan_approval: { digest: 'stale-digest' },
            roster: SAMPLE_BLOB_REF,
            _family_msa_requested: SAMPLE_MSA_BLOB_REF,
            components: [
                {
                    id: 'A',
                    type: 'protein',
                    sequence: 'ACDEFGHIK',
                    unpairedMsa: SAMPLE_MSA_BLOB_REF,
                },
            ],
            num_recycles: 3,
        }) as Record<string, unknown>;
        expect(stripped.execution_plan_approval).toBeUndefined();
        expect(stripped.roster).toBeUndefined();
        expect(stripped._family_msa_requested).toBeUndefined();
        expect(stripped.num_recycles).toBe(3);
        const comps = stripped.components as Array<Record<string, unknown>>;
        expect(comps[0].unpairedMsa).toBeUndefined();
        expect(comps[0].unpairedMsaPath).toBe(SAMPLE_MSA_BLOB_REF.rel_path);
    });

    it('prevents blob refs from leaking in BindCraft2SettingsReadback, cohortAnalytics, binderEvidence, and designDetailBuilders', () => {
        const { host } = mount(
            <BindCraft2SettingsReadback value={{ selection_manifest: SAMPLE_BLOB_REF, seeds: 4 }} />,
        );
        expect(host.textContent).toContain('Externalized json payload');
        expect(host.textContent).not.toContain('__bms_blob_ref__');
        expect(host.textContent).not.toContain('[object Object]');

        expect(formatCohortMetric(SAMPLE_BLOB_REF)).toContain('Externalized json payload');
        expect(formatCohortMetric(SAMPLE_BLOB_REF)).not.toContain('__bms_blob_ref__');
        expect(evidenceText(SAMPLE_BLOB_REF)).toContain('Externalized json payload');
        expect(evidenceText({ wrapped: SAMPLE_BLOB_REF })).not.toContain('__bms_blob_ref__');

        const stageRows = buildSelectedDesignStageSettingsRows(
            { caliby_sampling_overrides_json: SAMPLE_BLOB_REF },
            'caliby',
            null,
            '',
        );
        expect(stageRows[0][1]).toContain('Externalized json payload');
        expect(stageRows[0][1]).not.toContain('[object Object]');
    });

    it('renders safe externalized summary in ProtenixChemistryControls, ParamField, and OpenDDE serializer', () => {
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        const onChange = vi.fn();
        const { host } = mount(
            <QueryClientProvider client={qc}>
                <ProtenixChemistryControls
                    components={[{
                        id: 'A',
                        type: 'protein',
                        sequence: 'MKTAYIAK',
                        unpairedMsa: SAMPLE_MSA_BLOB_REF as unknown as string,
                    }]}
                    onComponentChange={onChange}
                    bonds={[]}
                    onBondsChange={vi.fn()}
                    constraint={undefined}
                    onConstraintChange={vi.fn()}
                />
            </QueryClientProvider>,
        );
        expect(host.textContent).toContain('Externalized text payload');
        expect(host.textContent).not.toContain('[object Object]');
        expect(host.textContent).not.toContain('__bms_blob_ref__');

        const updateParam = vi.fn();
        const { host: paramHost } = mount(
            <ParamField
                param={{ name: 'custom_blob', type: 'string', description: 'test' }}
                params={{ custom_blob: SAMPLE_BLOB_REF }}
                updateParam={updateParam}
            />,
        );
        expect(paramHost.textContent).toContain('Externalized json payload');
        expect(paramHost.textContent).not.toContain('[object Object]');

        const entries = toOpenDDESequenceEntries([{
            id: 'A',
            type: 'protein',
            sequence: 'MKTAYIAK',
            unpairedMsa: SAMPLE_MSA_BLOB_REF as unknown as string,
        }]);
        const chain = (entries[0] as { proteinChain: Record<string, unknown> }).proteinChain;
        expect(chain.unpairedMsa).toBeUndefined();
        expect(chain.unpairedMsaPath).toBe(SAMPLE_MSA_BLOB_REF.rel_path);
    });

    it('strips blob refs and stale execution_plan_approval during project card hydration and job cloning', () => {
        const card = {
            id: 'card-1',
            project_id: 'proj-1',
            name: 'Protenix Card',
            model_id: 'protenix',
            mode: 'predict',
            payload_kind: 'job_request',
            state: 'ready',
            native_route: '/submit?template=structure_prediction',
            execution_target_id: null,
            execution_policy: { remote_result_policy: 'manual' },
            editor_state: {
                execution_plan_approval: { approval_digest: 'old' },
                roster: SAMPLE_BLOB_REF,
                num_recycles: 4,
            },
            submission_payload: {
                model_id: 'protenix',
                mode: 'predict',
                params: {
                    _family_msa_requested: SAMPLE_MSA_BLOB_REF,
                    execution_plan_approval: { approval_digest: 'old2' },
                    seeds: 2,
                },
            },
        } as unknown as ProjectJobCard;

        const draft = extractCardHydrationDraft(card);
        expect(draft.roster).toBeUndefined();
        expect(draft._family_msa_requested).toBeUndefined();
        expect(draft.execution_plan_approval).toBeUndefined();
        expect(draft.num_recycles).toBe(4);

        const setClonedValues = vi.fn();
        applyClonedJobDataAction(
            {
                name: 'clone_1',
                model_id: 'protenix',
                mode: 'predict',
                execution_plan_approval: { approval_digest: 'stale' },
                params: {
                    sequence: 'ACDEF',
                    roster: SAMPLE_BLOB_REF,
                    execution_plan_approval: { approval_digest: 'stale-inner' },
                },
            },
            {
                setWizardMode: vi.fn(),
                setSelectedTemplateId: vi.fn(),
                setSelectedTemplateIdInternal: vi.fn(),
                pendingTemplateRoute: { current: null },
                setSelectedModelId: vi.fn(),
                setSelectedModeId: vi.fn(),
                setJobName: vi.fn(),
                setClonedValues,
                setParams: vi.fn(),
                setDedicatedTemplateVersion: vi.fn(),
                setInitialReturnPolicy: vi.fn(),
                navigateDeNovo: vi.fn(),
                binderNativeDrafts: { current: {} },
            },
        );
        const clonedArg = setClonedValues.mock.calls[0]?.[0] as Record<string, unknown>;
        expect(clonedArg.roster).toBeUndefined();
        expect(clonedArg.execution_plan_approval).toBeUndefined();
        expect(clonedArg.sequence).toBe('ACDEF');
    });
});

describe('Scope 5: opt-in execution_plan_approval flows', () => {
    it('local submitJob omits execution_plan_approval and does not invoke preview', async () => {
        const postSpy = vi.spyOn(api, 'post').mockResolvedValue({ data: { id: 'job-local-1' } } as never);
        await submitJob({
            name: 'local_predict',
            model_id: 'protenix',
            mode: 'predict',
            execution_target_id: null,
            params: { sequence: 'ACDEFGHIK' },
        });
        expect(postSpy).toHaveBeenCalledTimes(1);
        expect(postSpy.mock.calls[0][0]).toBe('/api/jobs');
        const body = postSpy.mock.calls[0][1] as Record<string, unknown>;
        expect(body.execution_plan_approval).toBeUndefined();
    });

    it('submitPreparedJobAction succeeds directly without approval when backend returns 200', async () => {
        const action = vi.fn().mockResolvedValue({ data: { id: 'job-direct-1' } });
        const result = await submitPreparedJobAction(action);
        expect(action).toHaveBeenCalledTimes(1);
        expect(action).toHaveBeenCalledWith();
        expect(result.data.id).toBe('job-direct-1');
    });

    it('reviewExecutionPlan sanitizes __bms_blob_ref__ entries and tolerates sparse optional fields', async () => {
        const preview = {
            schema: 'bms.job.execution-preview.v1',
            approval_digest: 'sha256:abc',
            admissible: true,
            request: { model_id: 'protenix', mode: 'predict', execution_target_id: null },
            plan: {
                requested_json: { roster: SAMPLE_BLOB_REF, num_recycles: 3 },
                effective_json: { roster: SAMPLE_BLOB_REF, num_recycles: 4 },
                source_identity: { revision: 'abc123', tree: 'clean' },
                metadata: {
                    static_components: [{ component_key: 'protenix' }],
                    dynamic_templates: [],
                    external_services: [],
                },
            },
            deferred_preparation: [],
            blockers: [],
        } as unknown as ExecutionPlanPreview;

        let decisionPromise!: Promise<boolean>;
        act(() => {
            decisionPromise = reviewExecutionPlan(preview);
        });
        const showAllBtn = Array.from(document.body.querySelectorAll('button')).find((b) => b.textContent?.includes('Show all settings'));
        expect(showAllBtn).toBeTruthy();
        act(() => {
            showAllBtn!.click();
        });
        expect(document.body.textContent).toContain('Externalized json payload');
        expect(document.body.textContent).not.toContain('__bms_blob_ref__');

        const approveBtn = Array.from(document.body.querySelectorAll('button')).find((b) => b.textContent?.includes('Approve and submit'));
        expect(approveBtn).toBeTruthy();
        act(() => {
            approveBtn!.click();
        });
        await expect(decisionPromise).resolves.toBe(true);
    });
});

describe('Scope 6: 7 universal metrics, 19-metric Stats Studio catalog, and /designs/{id}/metrics API', () => {
    const SEVEN_UNIVERSAL = [
        'ipsae_min',
        'pdockq',
        'pdockq2',
        'lis',
        'ranking_score',
        'buried_sasa',
        'interface_ddg',
    ] as const;

    it('registers all 19 metrics in PROTEIN_STATS_METRICS and renders all 19 in ProteinAdvancedStatsPanel', async () => {
        expect(PROTEIN_STATS_METRICS).toHaveLength(19);
        const values = new Set(PROTEIN_STATS_METRICS.map((m) => m.value));
        for (const key of SEVEN_UNIVERSAL) {
            expect(values.has(key)).toBe(true);
        }
        const ddgEntry = PROTEIN_STATS_METRICS.find((m) => m.value === 'interface_ddg');
        expect(ddgEntry?.lowerIsBetter).toBe(true);

        const readyCaps: ProteinStatsCapabilitiesResponse = {
            stats_toolkit_status: 'ready',
            reason: null,
            available_tools: ['inference.bootstrap_interval'],
            missing_tools: [],
        };
        const fetchMock = vi.fn().mockResolvedValue({
            ok: true,
            json: async () => readyCaps,
        });

        const { host } = mount(
            <ProteinAdvancedStatsPanel
                jobs={[
                    { id: 'j1', name: 'Job 1', model_id: 'boltz2', design_count: 10 },
                    { id: 'j2', name: 'Job 2', model_id: 'protenix', design_count: 10 },
                ]}
                selectedJobIds={['j1', 'j2']}
                defaultExpanded={true}
                fetchImpl={fetchMock as unknown as typeof fetch}
            />,
        );
        await act(async () => {
            await Promise.resolve();
        });

        const options = Array.from(host.querySelectorAll('option')).map((o) => o.getAttribute('value'));
        for (const key of SEVEN_UNIVERSAL) {
            expect(options).toContain(key);
        }
    });

    it('wires all 7 universal metrics across analytics, sort fields, cards, scalar layers, and scientific analytics', () => {
        const coreKeys = new Set(CORE_METRICS.map((m) => m.key));
        const sortOptionValues = new Set(SORT_OPTIONS.map((o) => o.value));
        for (const key of SEVEN_UNIVERSAL) {
            expect(coreKeys.has(key)).toBe(true);
            expect(SERVER_SORT_FIELDS.has(key)).toBe(true);
            expect(sortOptionValues.has(key)).toBe(true);
            expect(metricLabel(key).length).toBeGreaterThan(0);
            expect(describeCohortMetric(key).description).not.toBe('A recorded model measurement.');
        }
        expect(ASCENDING_DEFAULT_SORT_FIELDS.has('interface_ddg')).toBe(true);
        expect(getMetricColor('interface_ddg', -25)).toBe('text-emerald-400');
        expect(getMetricColor('pdockq', 0.65)).toBe('text-emerald-400');
        expect(getMetricColor('lis', 0.55)).toBe('text-emerald-400');

        const design = makeDesign({
            ipsae_min: 0.71,
            pdockq: 0.62,
            pdockq2: 0.58,
            lis: 0.44,
            ranking_score: 0.88,
            buried_sasa: 1420.5,
            interface_ddg: -18.4,
        });

        const detailCards = buildSelectedDesignMetricCards({
            selectedDesign: design,
            selectedDesignSupportsPpiFlowAnalysis: false,
            selectedDesignSupportsAntibodyAnalysis: false,
            selectedDesignSupportsSequenceAnalysis: false,
            selectedDesignReviewCapabilities: { interface: true },
            selectedDesignSource: 'validation',
            selectedDesignPpiflowRecord: null,
            selectedDesignProvenance: null,
            selectedDesignFampnnMaxResiduePsce: null,
            selectedDesignCalibyPottsEnergy: null,
            selectedDesignCalibyScPlddt: null,
            selectedDesignCalibyScRmsd: null,
            antibodyData: null,
            rfMetricScope: 'cdr_loops',
            rfMetricLabels: { epitope: 'Epitope', distance: 'Dist', short: 'CDR' },
        });
        const cardLabels = detailCards.map((c) => c.label);
        expect(cardLabels).toContain('ipSAE (min)');
        expect(cardLabels).toContain('pDockQ');
        expect(cardLabels).toContain('pDockQ2');
        expect(cardLabels).toContain('LIS');
        expect(cardLabels).toContain('Ranking Score');
        expect(cardLabels).toContain('Buried SASA');
        expect(cardLabels).toContain('Interface ΔΔG');

        const viewerCards = buildStructureViewerSummaryCards({ confidenceLabel: 'pLDDT', selectedDesign: design });
        expect(viewerCards.map((c) => c.label)).toEqual(expect.arrayContaining([
            'ipSAE (min)', 'pDockQ', 'pDockQ2', 'LIS', 'Ranking Score', 'Buried SASA', 'Interface ΔΔG',
        ]));

        const scalarLayers = buildStructureScalarMetricLayers({
            activeJobId: 'job-1',
            selectedDesign: design,
            structureAnalysis: null,
        });
        expect(scalarLayers.map((l) => l.descriptor.id)).toEqual(expect.arrayContaining([
            'ipsae', 'ipsae-min', 'pdockq', 'pdockq2', 'lis', 'ranking-score', 'buried-sasa', 'interface-ddg',
        ]));

        const evidence = scalarEvidence(design);
        expect(evidence.entries.map((e) => e.key)).toEqual(expect.arrayContaining([...SEVEN_UNIVERSAL]));

        const sha = '0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef';
        const point = parseScientificPoint({
            id: 'd1',
            name: 'd1',
            contract_revision: 1,
            source_job_id: 'j1',
            cohort_key: 'v1:universal:j1',
            metrics: { pdockq: 0.62, interface_ddg: -18.4 },
            metric_states: {
                pdockq: { state: 'ok', value: 0.62, reason_code: null },
                interface_ddg: { state: 'ok', value: -18.4, reason_code: null },
            },
            metric_descriptors: {
                pdockq: { metric_id: 'pdockq', source: 'canonical_artifact', scope: 'interface', unit: 'score', direction: 'higher', producer_version: '1', derivation_version: '1' },
                interface_ddg: { metric_id: 'interface_ddg', source: 'canonical_artifact', scope: 'interface', unit: 'REU', direction: 'lower', producer_version: '1', derivation_version: '1' },
            },
            metric_sources: {
                pdockq: { artifact_sha256: sha, candidate_id: 'd1', document_id: 'primary' },
                interface_ddg: { artifact_sha256: sha, candidate_id: 'd1', document_id: 'primary' },
            },
        });
        expect(point.metrics.pdockq).toBe(0.62);
        expect(point.metrics.interface_ddg).toBe(-18.4);
    });

    it('useLegacyAnalyticsState resolves ipsae_min, interface_ddg, and normalized_metrics without legacy interface capability', () => {
        const design = makeDesign({
            id: 'design-univ',
            viewer_capabilities: [],
            ipsae_min: 0.68,
            interface_ddg: -14.2,
            normalized_metrics: {
                interface: { pdockq2: 0.59, buried_sasa: 1250 },
            },
        });
        let captured: ReturnType<typeof useLegacyAnalyticsState> | null = null;
        function Harness() {
            captured = useLegacyAnalyticsState({
                designs: [design],
                job: undefined,
                plotlyMetricsData: undefined,
                selectedDesignIds: [],
            });
            return null;
        }
        const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
        mount(<QueryClientProvider client={qc}><Harness /></QueryClientProvider>);
        expect(captured).not.toBeNull();
        expect(captured!.availableMetricKeys).toContain('ipsae_min');
        expect(captured!.availableMetricKeys).toContain('interface_ddg');
        expect(captured!.availableMetricKeys).toContain('pdockq2');
        expect(captured!.availableMetricKeys).toContain('buried_sasa');
    });

    it('exposes typed fetchDesignNormalizedMetrics and fetchJobNormalizedMetrics for /api/designs/*/metrics', async () => {
        const getSpy = vi.spyOn(api, 'get').mockResolvedValue({
            data: {
                design_id: 'd1',
                job_id: 'j1',
                core_scalars: { pdockq: 0.61 },
                namespaces: ['interface'],
                metrics: { interface: { pdockq: 0.61 } },
            },
        } as never);
        const single = await fetchDesignNormalizedMetrics('d1', 'interface');
        expect(getSpy).toHaveBeenCalledWith('/api/designs/d1/metrics', {
            params: { namespace: 'interface' },
            signal: undefined,
        });
        expect(single.data.core_scalars.pdockq).toBe(0.61);

        await fetchJobNormalizedMetrics('j1');
        expect(getSpy).toHaveBeenLastCalledWith('/api/designs/by-job/j1/metrics', {
            params: undefined,
            signal: undefined,
        });
    });
});
