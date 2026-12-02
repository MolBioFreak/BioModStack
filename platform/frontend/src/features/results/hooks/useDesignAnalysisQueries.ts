import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import {
    fetchChainPairIptm,
    fetchDesignAnalysis,
    triggerDesignAnalysis,
    type AntibodyData,
    type ChainMetric,
    type ContactMapData,
    type FampnnPsceProfile,
    type IpsaeInterfaceAnalysis,
    type PersistedAnalysisRun,
    type StructureAnalysis,
} from '../../../lib/api';
import { parseScientificPae } from '../../../lib/scientificViewerIdentity';
import { jobPollingInterval } from '../../../lib/queryPolling';
import { useOverviewAnalysis } from './useOverviewAnalysis';
import type { ResultsCoreState } from './useResultsCoreState';
import type { ResultsDesignsState } from './useResultsDesigns';

export function useDesignAnalysisQueries(core: ResultsCoreState, designsState: ResultsDesignsState) {
    const { queryClient, activeTab, selectedDesignId } = core;
    const { selectedDesign, selectedDesignSupportsStructureViewer, hasNativeSpatialDocument, selectedDesignCanRunStructureSummary, selectedDesignCanRunAntibodyAnalysis, selectedDesignCanRunChainMetrics, selectedDesignCanRunSequenceAnalysis, selectedDesignCanRunIpsae, selectedDesignCanRunPaeMatrix, selectedDesignCanRunContactMap, selectedDesignLens } = designsState;
    const { data: structureAnalysisRun, error: structureAnalysisQueryError } = useOverviewAnalysis<StructureAnalysis>(
        selectedDesignId, 'structure_summary',
        !!selectedDesignId && selectedDesignCanRunStructureSummary && (activeTab === 'structure' || activeTab === 'overview'),
        activeTab === 'overview', ['residue_count', 'chain_count'],
    );
    const structureAnalysis = structureAnalysisRun?.status === 'completed'
        ? (structureAnalysisRun.result as StructureAnalysis | null)
        : null;
    const runStructureAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<StructureAnalysis>(selectedDesignId, 'structure_summary');
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'structure_summary', selectedDesignId] });
        },
    });
    const structureAnalysisBusy = runStructureAnalysis.isPending
        || structureAnalysisRun?.status === 'queued'
        || structureAnalysisRun?.status === 'running';
    const structureViewerAnalysisEnabled = !!selectedDesignId && selectedDesignSupportsStructureViewer && (activeTab === 'overview' || activeTab === 'structure');

    const { data: antibodyAnalysisRun, error: antibodyAnalysisQueryError } = useQuery({
        queryKey: ['design-analysis', 'antibody_annotation_pack', selectedDesignId],
        queryFn: () => (
            selectedDesignId
                ? fetchDesignAnalysis<AntibodyData>(selectedDesignId, 'antibody_annotation_pack').then((response) => response.data)
                : null
        ),
        enabled: !!selectedDesignId && selectedDesignCanRunAntibodyAnalysis && (activeTab === 'antibody' || activeTab === 'structure' || activeTab === 'overview'),
        retry: false,
        refetchInterval: (query) => {
            const status = (query.state.data as PersistedAnalysisRun<AntibodyData> | null | undefined)?.status;
            return status === 'queued' || status === 'running' ? jobPollingInterval(1500, query) : false;
        },
    });
    const antibodyData = antibodyAnalysisRun?.status === 'completed'
        ? (antibodyAnalysisRun.result as AntibodyData | null)
        : null;
    const runAntibodyAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<AntibodyData>(selectedDesignId, 'antibody_annotation_pack');
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'antibody_annotation_pack', selectedDesignId] });
        },
    });
    const antibodyAnalysisBusy = runAntibodyAnalysis.isPending
        || antibodyAnalysisRun?.status === 'queued'
        || antibodyAnalysisRun?.status === 'running';
    const antibodyAnalysisStatus = antibodyAnalysisRun?.status ?? 'missing';
    const antibodyAnalysisStatusCopy = antibodyAnalysisStatus === 'completed'
        ? 'Cached'
        : antibodyAnalysisStatus === 'running'
            ? 'Running'
            : antibodyAnalysisStatus === 'queued'
                ? 'Queued'
                : antibodyAnalysisStatus === 'failed'
                    ? 'Failed'
                    : 'Not computed';
    const autoTriggeredAntibodyAnalysisRef = useRef<Set<string>>(new Set());
    useEffect(() => {
        if (activeTab !== 'antibody' || !selectedDesignId || !selectedDesignCanRunAntibodyAnalysis) return;
        if (antibodyAnalysisStatus !== 'missing' || antibodyAnalysisBusy) return;
        if (autoTriggeredAntibodyAnalysisRef.current.has(selectedDesignId)) return;
        autoTriggeredAntibodyAnalysisRef.current.add(selectedDesignId);
        runAntibodyAnalysis.mutate();
    }, [activeTab, selectedDesignId, selectedDesignCanRunAntibodyAnalysis, antibodyAnalysisBusy, antibodyAnalysisStatus, runAntibodyAnalysis]);

    const { data: chainMetricsAnalysisRun, error: chainMetricsAnalysisQueryError } = useOverviewAnalysis<Record<string, ChainMetric>>(
        selectedDesignId, 'chain_metrics',
        structureViewerAnalysisEnabled && selectedDesignCanRunChainMetrics,
        activeTab === 'overview', ['chain_count'],
    );
    const chainMetricsAnalysis = chainMetricsAnalysisRun?.status === 'completed'
        ? (chainMetricsAnalysisRun.result as Record<string, ChainMetric> | null)
        : null;
    const runChainMetricsAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<Record<string, ChainMetric>>(selectedDesignId, 'chain_metrics');
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'chain_metrics', selectedDesignId] });
        },
    });
    const chainMetricsAnalysisBusy = runChainMetricsAnalysis.isPending
        || chainMetricsAnalysisRun?.status === 'queued'
        || chainMetricsAnalysisRun?.status === 'running';

    const [fampnnRequestedPolicy, setFampnnRequestedPolicy] = useState<{ designId: string; params: Record<string, unknown> } | null>(null);
    const fampnnActiveParams = fampnnRequestedPolicy?.designId === selectedDesignId ? fampnnRequestedPolicy.params : {};
    const { data: fampnnPsceProfileAnalysisRun } = useQuery({
        queryKey: ['design-analysis', 'fampnn_psce_profile', selectedDesignId, fampnnActiveParams],
        queryFn: () => (
            selectedDesignId
                ? fetchDesignAnalysis<FampnnPsceProfile>(selectedDesignId, 'fampnn_psce_profile', fampnnActiveParams).then((response) => response.data)
                : null
        ),
        enabled: structureViewerAnalysisEnabled && selectedDesignCanRunSequenceAnalysis && selectedDesignLens === 'fampnn',
        staleTime: 60000,
        refetchInterval: (query) => {
            const status = (query.state.data as PersistedAnalysisRun<FampnnPsceProfile> | null | undefined)?.status;
            return status === 'queued' || status === 'running' ? jobPollingInterval(1500, query) : false;
        },
    });
    const fampnnPsceProfileAnalysis = fampnnPsceProfileAnalysisRun?.status === 'completed'
        ? (fampnnPsceProfileAnalysisRun.result as FampnnPsceProfile | null)
        : null;
    const runFampnnPsceProfileAnalysis = useMutation({
        mutationFn: async (params: Record<string, unknown> = {}) => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<FampnnPsceProfile>(selectedDesignId, 'fampnn_psce_profile', params);
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'fampnn_psce_profile', selectedDesignId] });
        },
    });
    const fampnnPsceProfileAnalysisBusy = runFampnnPsceProfileAnalysis.isPending
        || fampnnPsceProfileAnalysisRun?.status === 'queued'
        || fampnnPsceProfileAnalysisRun?.status === 'running';

    const { data: ipsaeAnalysisRun, error: ipsaeAnalysisQueryError } = useOverviewAnalysis<IpsaeInterfaceAnalysis>(
        selectedDesignId, 'ipsae_interface',
        structureViewerAnalysisEnabled && selectedDesignCanRunIpsae,
        activeTab === 'overview', ['ipsae'], undefined, ['ipsae_chain_pair'],
    );
    const ipsaeAnalysis = ipsaeAnalysisRun?.status === 'completed'
        ? (ipsaeAnalysisRun.result as IpsaeInterfaceAnalysis | null)
        : null;
    const runIpsaeAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<IpsaeInterfaceAnalysis>(selectedDesignId, 'ipsae_interface');
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'ipsae_interface', selectedDesignId] });
        },
    });
    const ipsaeAnalysisBusy = runIpsaeAnalysis.isPending
        || ipsaeAnalysisRun?.status === 'queued'
        || ipsaeAnalysisRun?.status === 'running';

    const { data: paeMatrixAnalysisRun, error: paeMatrixAnalysisQueryError } = useQuery({
        queryKey: ['design-analysis', 'pae_matrix', selectedDesignId],
        queryFn: () => (
            selectedDesignId
                ? fetchDesignAnalysis<unknown>(selectedDesignId, 'pae_matrix', { max_size: 200 }).then((response) => response.data)
                : null
        ),
        enabled: structureViewerAnalysisEnabled && selectedDesignCanRunPaeMatrix,
        staleTime: 60000,
        refetchInterval: (query) => {
            const status = (query.state.data as PersistedAnalysisRun<unknown> | null | undefined)?.status;
            return status === 'queued' || status === 'running' ? jobPollingInterval(1500, query) : false;
        },
    });
    const paeMatrixSummary = useMemo(() => {
        const raw = !hasNativeSpatialDocument && paeMatrixAnalysisRun?.status === 'completed' ? paeMatrixAnalysisRun.result : null;
        if (!raw) return null;
        if (typeof raw === 'object' && 'schema_name' in raw && raw.schema_name === 'core_protein_viewer_metric') {
            const parsed = parseScientificPae(raw, selectedDesign?.scientific_structure_document,selectedDesignId ?? undefined);
            return parsed.status === 'ok' ? `${parsed.matrix.length} × ${parsed.matrix[0].length} matrix` : parsed.reason;
        }
        return typeof raw === 'object' && 'size' in raw && typeof raw.size === 'number' && Number.isSafeInteger(raw.size)
            ? `${raw.size} × ${raw.size} matrix` : null;
    }, [hasNativeSpatialDocument, paeMatrixAnalysisRun, selectedDesignId, selectedDesign?.scientific_structure_document]);
    const paeMatrixAnalysis = !hasNativeSpatialDocument && paeMatrixAnalysisRun?.status === 'completed'
        ? (paeMatrixAnalysisRun.result ?? null)
        : null;
    const runPaeMatrixAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            if (hasNativeSpatialDocument) throw new Error('Native PAE is read directly from the retained result');
            const response = await triggerDesignAnalysis<unknown>(selectedDesignId, 'pae_matrix', { max_size: 200 });
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'pae_matrix', selectedDesignId] });
        },
    });
    const paeMatrixAnalysisBusy = runPaeMatrixAnalysis.isPending
        || paeMatrixAnalysisRun?.status === 'queued'
        || paeMatrixAnalysisRun?.status === 'running';

    const { data: contactMapAnalysisRun, error: contactMapAnalysisQueryError } = useOverviewAnalysis<ContactMapData>(
        selectedDesignId, 'contact_map',
        structureViewerAnalysisEnabled && selectedDesignCanRunContactMap,
        activeTab === 'overview', ['size'], { max_size: 300 },
    );
    const contactMapAnalysis = contactMapAnalysisRun?.status === 'completed'
        ? (contactMapAnalysisRun.result as ContactMapData | null)
        : null;
    const runContactMapAnalysis = useMutation({
        mutationFn: async () => {
            if (!selectedDesignId) {
                throw new Error('No design selected');
            }
            const response = await triggerDesignAnalysis<ContactMapData>(selectedDesignId, 'contact_map', { max_size: 300 });
            return response.data;
        },
        onSuccess: () => {
            queryClient.invalidateQueries({ queryKey: ['design-analysis', 'contact_map', selectedDesignId] });
        },
    });
    const contactMapAnalysisBusy = runContactMapAnalysis.isPending
        || contactMapAnalysisRun?.status === 'queued'
        || contactMapAnalysisRun?.status === 'running';

    const { data: chainPairIptmData, isLoading: chainPairIptmLoading } = useQuery({
        queryKey: ['design-chain-pair-iptm', selectedDesignId],
        queryFn: () => (
            selectedDesignId
                ? fetchChainPairIptm(selectedDesignId).then((response) => response.data)
                : null
        ),
        enabled: structureViewerAnalysisEnabled && selectedDesignCanRunIpsae,
        staleTime: 60000,
    });

    const onRunChainMetricsAnalysis = useCallback(() => {
        if (!selectedDesignId || chainMetricsAnalysisBusy) return;
        runChainMetricsAnalysis.mutate();
    }, [chainMetricsAnalysisBusy, runChainMetricsAnalysis, selectedDesignId]);
    const onRunFampnnPsceProfileAnalysis = useCallback((params: { chain_id: string; ignore_cbeta: boolean } | Record<string, never> = {}) => {
        if (!selectedDesignId || fampnnPsceProfileAnalysisBusy) return;
        setFampnnRequestedPolicy({ designId: selectedDesignId, params });
        runFampnnPsceProfileAnalysis.mutate(params);
    }, [fampnnPsceProfileAnalysisBusy, runFampnnPsceProfileAnalysis, selectedDesignId]);
    const onRunPaeMatrixAnalysis = useCallback(() => {
        if (!selectedDesignId || paeMatrixAnalysisBusy) return;
        runPaeMatrixAnalysis.mutate();
    }, [paeMatrixAnalysisBusy, runPaeMatrixAnalysis, selectedDesignId]);
    const onRunIpsaeAnalysis = useCallback(() => {
        if (!selectedDesignId || ipsaeAnalysisBusy) return;
        runIpsaeAnalysis.mutate();
    }, [ipsaeAnalysisBusy, runIpsaeAnalysis, selectedDesignId]);
    const onRunContactMapAnalysis = useCallback(() => {
        if (!selectedDesignId || contactMapAnalysisBusy) return;
        runContactMapAnalysis.mutate();
    }, [contactMapAnalysisBusy, runContactMapAnalysis, selectedDesignId]);
    const onRunStructureSummaryAnalysis = useCallback(() => {
        if (!selectedDesignId || structureAnalysisBusy) return;
        runStructureAnalysis.mutate();
    }, [runStructureAnalysis, selectedDesignId, structureAnalysisBusy]);

    return { structureAnalysis, runStructureAnalysis, structureAnalysisBusy, structureViewerAnalysisEnabled, antibodyData, runAntibodyAnalysis, antibodyAnalysisBusy, antibodyAnalysisStatus, antibodyAnalysisStatusCopy, autoTriggeredAntibodyAnalysisRef, chainMetricsAnalysis, runChainMetricsAnalysis, chainMetricsAnalysisBusy, fampnnRequestedPolicy, setFampnnRequestedPolicy, fampnnActiveParams, fampnnPsceProfileAnalysis, runFampnnPsceProfileAnalysis, fampnnPsceProfileAnalysisBusy, ipsaeAnalysis, runIpsaeAnalysis, ipsaeAnalysisBusy, paeMatrixSummary, paeMatrixAnalysis, runPaeMatrixAnalysis, paeMatrixAnalysisBusy, contactMapAnalysis, runContactMapAnalysis, contactMapAnalysisBusy, onRunChainMetricsAnalysis, onRunFampnnPsceProfileAnalysis, onRunPaeMatrixAnalysis, onRunIpsaeAnalysis, onRunContactMapAnalysis, onRunStructureSummaryAnalysis, structureAnalysisRun, structureAnalysisQueryError, antibodyAnalysisRun, antibodyAnalysisQueryError, chainMetricsAnalysisRun, chainMetricsAnalysisQueryError, fampnnPsceProfileAnalysisRun, ipsaeAnalysisRun, ipsaeAnalysisQueryError, paeMatrixAnalysisRun, paeMatrixAnalysisQueryError, contactMapAnalysisRun, contactMapAnalysisQueryError, chainPairIptmData, chainPairIptmLoading };
}

export type DesignAnalysisQueriesState = ReturnType<typeof useDesignAnalysisQueries>;
