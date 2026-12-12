import type {
    AntibodyData,
    ChainMetric,
    ContactMapData,
    FampnnPsceProfile,
    IpsaeInterfaceAnalysis,
    PersistedAnalysisRun,
    StructureAnalysis,
} from '../../lib/api';
import { formatApiErrorMessage, formatMetric } from './metricHelpers';
import type { OverviewAnalysisItem } from './types';

export interface BuildStructureViewerAnalysesInput {
    selectedDesignId: string;
    structureAnalysisRun: PersistedAnalysisRun<StructureAnalysis> | null | undefined;
    structureAnalysis: StructureAnalysis | null | undefined;
    selectedDesignCanRunStructureSummary: boolean;
    onRunStructureSummaryAnalysis: () => void;
    structureAnalysisBusy: boolean;
    chainMetricsAnalysisRun: PersistedAnalysisRun<Record<string, ChainMetric>> | null | undefined;
    chainMetricsAnalysis: Record<string, ChainMetric> | null | undefined;
    selectedDesignCanRunChainMetrics: boolean;
    onRunChainMetricsAnalysis: () => void;
    chainMetricsAnalysisBusy: boolean;
    fampnnPsceProfileAnalysisRun: PersistedAnalysisRun<FampnnPsceProfile> | null | undefined;
    fampnnPsceProfileAnalysis: FampnnPsceProfile | null | undefined;
    selectedDesignCanRunSequenceAnalysis: boolean;
    onRunFampnnPsceProfileAnalysis: () => void;
    fampnnPsceProfileAnalysisBusy: boolean;
    paeMatrixAnalysisRun: PersistedAnalysisRun<UntypedApiValue> | null | undefined;
    paeMatrixAnalysis: UntypedApiValue;
    selectedDesignCanRunPaeMatrix: boolean;
    onRunPaeMatrixAnalysis: () => void;
    paeMatrixAnalysisBusy: boolean;
    ipsaeAnalysisRun: PersistedAnalysisRun<IpsaeInterfaceAnalysis> | null | undefined;
    ipsaeAnalysis: IpsaeInterfaceAnalysis | null | undefined;
    selectedDesignCanRunIpsae: boolean;
    onRunIpsaeAnalysis: () => void;
    ipsaeAnalysisBusy: boolean;
    contactMapAnalysisRun: PersistedAnalysisRun<ContactMapData> | null | undefined;
    contactMapAnalysis: ContactMapData | null | undefined;
    selectedDesignCanRunContactMap: boolean;
    onRunContactMapAnalysis: () => void;
    contactMapAnalysisBusy: boolean;
    chainPairIptmData: UntypedApiValue;
    chainPairIptmLoading: boolean;
}

export function buildStructureViewerAnalyses(input: BuildStructureViewerAnalysesInput) {
    const {
        selectedDesignId,
        structureAnalysisRun,
        structureAnalysis,
        selectedDesignCanRunStructureSummary,
        onRunStructureSummaryAnalysis,
        structureAnalysisBusy,
        chainMetricsAnalysisRun,
        chainMetricsAnalysis,
        selectedDesignCanRunChainMetrics,
        onRunChainMetricsAnalysis,
        chainMetricsAnalysisBusy,
        fampnnPsceProfileAnalysisRun,
        fampnnPsceProfileAnalysis,
        selectedDesignCanRunSequenceAnalysis,
        onRunFampnnPsceProfileAnalysis,
        fampnnPsceProfileAnalysisBusy,
        paeMatrixAnalysisRun,
        paeMatrixAnalysis,
        selectedDesignCanRunPaeMatrix,
        onRunPaeMatrixAnalysis,
        paeMatrixAnalysisBusy,
        ipsaeAnalysisRun,
        ipsaeAnalysis,
        selectedDesignCanRunIpsae,
        onRunIpsaeAnalysis,
        ipsaeAnalysisBusy,
        contactMapAnalysisRun,
        contactMapAnalysis,
        selectedDesignCanRunContactMap,
        onRunContactMapAnalysis,
        contactMapAnalysisBusy,
        chainPairIptmData,
        chainPairIptmLoading,
    } = input;
    return {
    structureAnalysisRun: structureAnalysisRun ?? null,
    structureAnalysis: structureAnalysis ?? null,
    onRunStructureAnalysis: selectedDesignId && selectedDesignCanRunStructureSummary ? onRunStructureSummaryAnalysis : undefined,
    structureAnalysisBusy,
    chainMetricsRun: chainMetricsAnalysisRun ?? null,
    chainMetrics: chainMetricsAnalysis ?? null,
    onRunChainMetrics: selectedDesignId && selectedDesignCanRunChainMetrics ? onRunChainMetricsAnalysis : undefined,
    chainMetricsBusy: chainMetricsAnalysisBusy,
    fampnnPsceProfileRun: fampnnPsceProfileAnalysisRun ?? null,
    fampnnPsceProfile: fampnnPsceProfileAnalysis ?? null,
    onRunFampnnPsceProfile: selectedDesignId && selectedDesignCanRunSequenceAnalysis ? onRunFampnnPsceProfileAnalysis : undefined,
    fampnnPsceBusy: fampnnPsceProfileAnalysisBusy,
    paeMatrixRun: paeMatrixAnalysisRun ?? null,
    paeMatrixData: paeMatrixAnalysis ?? null,
    onRunPaeMatrix: selectedDesignId && selectedDesignCanRunPaeMatrix ? onRunPaeMatrixAnalysis : undefined,
    paeMatrixBusy: paeMatrixAnalysisBusy,
    ipsaeInterfaceRun: ipsaeAnalysisRun ?? null,
    ipsaeInterface: ipsaeAnalysis ?? null,
    onRunIpsaeInterface: selectedDesignId && selectedDesignCanRunIpsae ? onRunIpsaeAnalysis : undefined,
    ipsaeInterfaceBusy: ipsaeAnalysisBusy,
    contactMapRun: contactMapAnalysisRun ?? null,
    contactMap: contactMapAnalysis ?? null,
    onRunContactMap: selectedDesignId && selectedDesignCanRunContactMap ? onRunContactMapAnalysis : undefined,
    contactMapBusy: contactMapAnalysisBusy,
    chainPairIptm: chainPairIptmData ?? null,
    chainPairIptmLoading,
    };
}

export type StructureViewerAnalyses = ReturnType<typeof buildStructureViewerAnalyses>;

export interface BuildOverviewAnalysisItemsInput {
    selectedDesignSupportsStructureSummary: boolean;
    selectedDesignCanRunStructureSummary: boolean;
    structureAnalysisRun: PersistedAnalysisRun<StructureAnalysis> | null | undefined;
    structureAnalysisQueryError: unknown;
    structureAnalysisBusy: boolean;
    structureAnalysis: StructureAnalysis | null | undefined;
    runStructureAnalysis: () => Promise<unknown>;
    selectedDesignSupportsAntibodyAnalyzer: boolean;
    selectedDesignCanRunAntibodyAnalysis: boolean;
    antibodyAnalysisRun: PersistedAnalysisRun<AntibodyData> | null | undefined;
    antibodyAnalysisQueryError: unknown;
    antibodyAnalysisBusy: boolean;
    antibodyData: AntibodyData | null | undefined;
    runAntibodyAnalysis: () => Promise<unknown>;
    selectedDesignSupportsChainMetrics: boolean;
    selectedDesignCanRunChainMetrics: boolean;
    chainMetricsAnalysisRun: PersistedAnalysisRun<Record<string, ChainMetric>> | null | undefined;
    chainMetricsAnalysisQueryError: unknown;
    chainMetricsAnalysisBusy: boolean;
    chainMetricsAnalysis: Record<string, ChainMetric> | null | undefined;
    runChainMetricsAnalysis: () => Promise<unknown>;
    selectedDesignSupportsIpsae: boolean;
    selectedDesignCanRunIpsae: boolean;
    ipsaeAnalysisRun: PersistedAnalysisRun<IpsaeInterfaceAnalysis> | null | undefined;
    ipsaeAnalysisQueryError: unknown;
    ipsaeAnalysisBusy: boolean;
    ipsaeAnalysis: IpsaeInterfaceAnalysis | null | undefined;
    runIpsaeAnalysis: () => Promise<unknown>;
    selectedDesignSupportsPaeMatrix: boolean;
    selectedDesignCanRunPaeMatrix: boolean;
    paeMatrixAnalysisRun: PersistedAnalysisRun<UntypedApiValue> | null | undefined;
    paeMatrixAnalysisQueryError: unknown;
    paeMatrixAnalysisBusy: boolean;
    paeMatrixSummary: string | null;
    runPaeMatrixAnalysis: () => Promise<unknown>;
    selectedDesignSupportsContactMap: boolean;
    selectedDesignCanRunContactMap: boolean;
    contactMapAnalysisRun: PersistedAnalysisRun<ContactMapData> | null | undefined;
    contactMapAnalysisQueryError: unknown;
    contactMapAnalysisBusy: boolean;
    contactMapAnalysis: ContactMapData | null | undefined;
    runContactMapAnalysis: () => Promise<unknown>;
}

export function buildOverviewAnalysisItems(input: BuildOverviewAnalysisItemsInput): OverviewAnalysisItem[] {
    const {
        selectedDesignSupportsStructureSummary,
        selectedDesignCanRunStructureSummary,
        structureAnalysisRun,
        structureAnalysisQueryError,
        structureAnalysisBusy,
        structureAnalysis,
        runStructureAnalysis,
        selectedDesignSupportsAntibodyAnalyzer,
        selectedDesignCanRunAntibodyAnalysis,
        antibodyAnalysisRun,
        antibodyAnalysisQueryError,
        antibodyAnalysisBusy,
        antibodyData,
        runAntibodyAnalysis,
        selectedDesignSupportsChainMetrics,
        selectedDesignCanRunChainMetrics,
        chainMetricsAnalysisRun,
        chainMetricsAnalysisQueryError,
        chainMetricsAnalysisBusy,
        chainMetricsAnalysis,
        runChainMetricsAnalysis,
        selectedDesignSupportsIpsae,
        selectedDesignCanRunIpsae,
        ipsaeAnalysisRun,
        ipsaeAnalysisQueryError,
        ipsaeAnalysisBusy,
        ipsaeAnalysis,
        runIpsaeAnalysis,
        selectedDesignSupportsPaeMatrix,
        selectedDesignCanRunPaeMatrix,
        paeMatrixAnalysisRun,
        paeMatrixAnalysisQueryError,
        paeMatrixAnalysisBusy,
        paeMatrixSummary,
        runPaeMatrixAnalysis,
        selectedDesignSupportsContactMap,
        selectedDesignCanRunContactMap,
        contactMapAnalysisRun,
        contactMapAnalysisQueryError,
        contactMapAnalysisBusy,
        contactMapAnalysis,
        runContactMapAnalysis,
    } = input;
    return ([
    {
        key: 'structure_summary',
        supported: selectedDesignSupportsStructureSummary,
        label: 'Structure Summary',
        scope: 'selected output',
        status: structureAnalysisRun?.status ?? 'missing',
        busy: structureAnalysisBusy,
        error: structureAnalysisRun?.error_message ?? formatApiErrorMessage(structureAnalysisQueryError, ''),
        unavailableReason: !selectedDesignCanRunStructureSummary
            ? 'Required structure artifact is unavailable.'
            : formatApiErrorMessage(structureAnalysisQueryError, ''),
        summary: structureAnalysisRun?.status === 'completed' && typeof structureAnalysisRun.summary?.residue_count === 'number' && typeof structureAnalysisRun.summary?.chain_count === 'number'
            ? `${structureAnalysisRun.summary.residue_count} residues • ${structureAnalysisRun.summary.chain_count} chains`
            : structureAnalysis
            ? `${structureAnalysis.residue_count} residues • ${structureAnalysis.chain_ids?.length ?? 0} chains`
            : null,
        run: () => runStructureAnalysis(),
    },
    {
        key: 'antibody_annotation_pack',
        supported: selectedDesignSupportsAntibodyAnalyzer,
        label: 'ANARCII / Annotation Pack',
        scope: 'selected output',
        status: antibodyAnalysisRun?.status ?? 'missing',
        busy: antibodyAnalysisBusy,
        error: antibodyAnalysisRun?.error_message ?? formatApiErrorMessage(antibodyAnalysisQueryError, ''),
        unavailableReason: !selectedDesignCanRunAntibodyAnalysis
            ? 'Required structure artifact is unavailable.'
            : formatApiErrorMessage(antibodyAnalysisQueryError, ''),
        summary: antibodyData
            ? `${Object.values(antibodyData.cdr_lengths || {}).filter((value) => typeof value === 'number').length} annotated loops`
            : null,
        run: () => runAntibodyAnalysis(),
    },
    {
        key: 'chain_metrics',
        supported: selectedDesignSupportsChainMetrics,
        label: 'Chain Metrics',
        scope: 'selected output',
        status: chainMetricsAnalysisRun?.status ?? 'missing',
        busy: chainMetricsAnalysisBusy,
        error: chainMetricsAnalysisRun?.error_message ?? formatApiErrorMessage(chainMetricsAnalysisQueryError, ''),
        unavailableReason: !selectedDesignCanRunChainMetrics
            ? 'Required structure artifact is unavailable.'
            : formatApiErrorMessage(chainMetricsAnalysisQueryError, ''),
        summary: chainMetricsAnalysisRun?.status === 'completed' && typeof chainMetricsAnalysisRun.summary?.chain_count === 'number'
            ? `${chainMetricsAnalysisRun.summary.chain_count} chains cached`
            : chainMetricsAnalysis
            ? `${Object.keys(chainMetricsAnalysis).length} chains cached`
            : null,
        run: () => runChainMetricsAnalysis(),
    },
    {
        key: 'ipsae_interface',
        supported: selectedDesignSupportsIpsae,
        label: 'ipSAE Interface',
        scope: 'selected output',
        status: ipsaeAnalysisRun?.status ?? 'missing',
        busy: ipsaeAnalysisBusy,
        error: ipsaeAnalysisRun?.error_message ?? formatApiErrorMessage(ipsaeAnalysisQueryError, ''),
        unavailableReason: !selectedDesignCanRunIpsae
            ? 'Required structure and aligned-error artifacts are unavailable.'
            : formatApiErrorMessage(ipsaeAnalysisQueryError, ''),
        summary: ipsaeAnalysisRun?.status === 'completed' && typeof ipsaeAnalysisRun.summary?.ipsae === 'number' && Object.prototype.hasOwnProperty.call(ipsaeAnalysisRun.summary, 'ipsae_chain_pair')
            ? `${formatMetric(ipsaeAnalysisRun.summary.ipsae, 2)} ${ipsaeAnalysisRun.summary.ipsae_chain_pair ? `• ${ipsaeAnalysisRun.summary.ipsae_chain_pair}` : ''}`
            : ipsaeAnalysis
            ? `${formatMetric(ipsaeAnalysis.ipsae, 2)} ${ipsaeAnalysis.ipsae_chain_pair ? `• ${ipsaeAnalysis.ipsae_chain_pair}` : ''}`
            : null,
        run: () => runIpsaeAnalysis(),
    },
    {
        key: 'pae_matrix',
        supported: selectedDesignSupportsPaeMatrix,
        label: 'PAE Matrix',
        scope: 'selected output',
        status: paeMatrixAnalysisRun?.status ?? 'missing',
        busy: paeMatrixAnalysisBusy,
        error: paeMatrixAnalysisRun?.error_message ?? formatApiErrorMessage(paeMatrixAnalysisQueryError, ''),
        unavailableReason: !selectedDesignCanRunPaeMatrix
            ? 'Required aligned-error artifact is unavailable.'
            : formatApiErrorMessage(paeMatrixAnalysisQueryError, ''),
        summary: paeMatrixSummary,
        run: () => runPaeMatrixAnalysis(),
    },
    {
        key: 'contact_map',
        supported: selectedDesignSupportsContactMap,
        label: 'Contact Map',
        scope: 'selected output',
        status: contactMapAnalysisRun?.status ?? 'missing',
        busy: contactMapAnalysisBusy,
        error: contactMapAnalysisRun?.error_message ?? formatApiErrorMessage(contactMapAnalysisQueryError, ''),
        unavailableReason: !selectedDesignCanRunContactMap
            ? 'Required structure artifact is unavailable.'
            : formatApiErrorMessage(contactMapAnalysisQueryError, ''),
        summary: contactMapAnalysisRun?.status === 'completed' && typeof contactMapAnalysisRun.summary?.size === 'number'
            ? `${contactMapAnalysisRun.summary.size} × ${contactMapAnalysisRun.summary.size} matrix`
            : contactMapAnalysis
            ? `${contactMapAnalysis.size} × ${contactMapAnalysis.size} matrix`
            : null,
        run: () => runContactMapAnalysis(),
    },
    ].filter((item) => item.supported));
}
