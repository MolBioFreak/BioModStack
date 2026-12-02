import { useCallback, useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { nativePlddtLayers } from '../../structureViewer/metrics/nativeConfidenceLayer';
import { parseScientificNativeMetric, parseScientificPae } from '../../lib/scientificViewerIdentity';
import type { ReferenceStructure } from '../../components/ReferenceSelector';
import {
    fetchChainMetrics,
    fetchDesignResidueMetrics,
    fetchPAEData,
    fetchViewerVolumes,
    type FampnnPsceChainMetric,
} from '../../lib/api';
import { inferDesignAnalysisLens } from '../../components/designOutputSource';
import type { MetricLayer } from '../../structureViewer/metrics/metricContracts.js';
import { resolveGovernedStructureWorkbenchContext } from '../../structureViewer/contracts/governedStructureWorkbenchContext.js';
import {
    buildConforNetsConformerNavigation,
    buildConforNetsConformerSet,
    buildPlddtResidueColorMap,
    buildStructureViewerQuickViews,
    buildStructureViewerSections,
    getConforNetsDefaultChainId,
    getConforNetsScalarPlddt,
    resolveConforNetsOverlayIds,
    resolveEffectiveStructureViewerColorMode,
    resolveStructureViewerConfidenceSemantics,
    type StructureViewerQuickViewSpec,
    type StructureViewerSectionId,
} from '../../components/structureViewerSemantics.js';
import type { ChainBoundary, OverlayView, StructureViewerPaneProps } from './types';
import {
    asRecord,
    buildFampnnPscePlot,
    buildStructureMetricCards,
    extractRfaConfidenceScope,
    extractRfaModifiableResidueMask,
    formatAnalysisStatus,
    formatMetricValue,
    getDesignOriginLabel,
    getFampnnPayload,
    getFampnnScalar,
    getMetricSectionTitle,
    getRfLoopEntries,
    getStageGuidance,
    normalizeRfScreeningScope,
    plddtColor,
    RF_SCOPE_LABELS,
} from './helpers';
import {
    buildDerivedComponents,
    buildFampnnPsceResidueColors,
    buildInterfaceMetricLayers,
    buildPairMetricLayers,
    buildResidueMetricLayer,
    buildStructureScalarMetricLayers,
    buildSubunitMeanPlddtLayer,
} from './metricLayers';
import type { PAEData } from '../../lib/api';

export function useStructureViewerData(props: StructureViewerPaneProps) {
    const {
        selectedDesignId,
        setSelectedDesignId,
        designs,
        selectedDesign,
        colorMode,
        setColorMode,
        structureFormat,
        antibodySelections,
        antibodyStructureUrl,
        viewerAnalyses,
        activeJob,
        getMetricColor,
        rfMetricScope,
    } = props;

    const [overlayView, setOverlayView] = useState<OverlayView>('metrics');
    const [conforNetsOverlayIds, setConforNetsOverlayIds] = useState<string[]>([]);
    const [focusedMetricSection, setFocusedMetricSection] = useState<StructureViewerSectionId>('summary');
    const [rawPlddtProfile, setPlddtProfile] = useState<number[]>([]);
    const [rawResidueMetricNumbers, setResidueMetricNumbers] = useState<number[]>([]);
    const [residueMetricsCandidateId, setResidueMetricsCandidateId] = useState<string | null>(null);
    const plddtProfile = useMemo(
        () => (residueMetricsCandidateId === selectedDesignId ? rawPlddtProfile : []),
        [rawPlddtProfile, residueMetricsCandidateId, selectedDesignId],
    );
    const residueMetricNumbers = useMemo(
        () => (residueMetricsCandidateId === selectedDesignId ? rawResidueMetricNumbers : []),
        [rawResidueMetricNumbers, residueMetricsCandidateId, selectedDesignId],
    );
    const [selectedChain, setSelectedChain] = useState<string | null>(null);

    const designOrigin = getDesignOriginLabel(selectedDesign);
    const volumeViewerSupported = Boolean(selectedDesign?.viewer_capabilities?.includes('volume_viewer'));
    const governedVolumeInventoryQuery = useQuery({
        queryKey: ['viewer-volume-inventory', activeJob?.id],
        queryFn: () => fetchViewerVolumes(activeJob!.id).then((response) => response.data),
        enabled: Boolean(activeJob?.id && activeJob.status === 'completed' && volumeViewerSupported),
        retry: false,
        staleTime: 30_000,
    });
    const governedWorkbenchContext = useMemo(
        () => resolveGovernedStructureWorkbenchContext({
            activeJobId: activeJob?.id,
            design: selectedDesign,
            inventory: governedVolumeInventoryQuery.data,
        }),
        [activeJob?.id, governedVolumeInventoryQuery.data, selectedDesign],
    );
    const awaitingGovernedWorkbenchIdentity = Boolean(
        activeJob?.status === 'completed'
        && activeJob.params?.ui_contract === 'generic_structure_viewer'
        && volumeViewerSupported
        && governedVolumeInventoryQuery.isFetching,
    );
    const designLens = selectedDesign ? inferDesignAnalysisLens(selectedDesign as UntypedApiValue) : null;
    const selectedDesignPpiflowRecord = asRecord(asRecord(selectedDesign?.provenance)?.ppiflow);
    const fampnnPayload = useMemo(() => getFampnnPayload(selectedDesign), [selectedDesign]);
    const fampnnAvgPsce = useMemo(() => {
        const directValue = selectedDesign?.fampnn_psce;
        if (typeof directValue === 'number' && Number.isFinite(directValue)) return directValue;
        return getFampnnScalar(fampnnPayload, 'fampnn_avg_psce', 'avg_psce');
    }, [fampnnPayload, selectedDesign?.fampnn_psce]);
    const fampnnMaxResiduePsce = useMemo(() => {
        const directValue = selectedDesign?.fampnn_max_residue_psce;
        if (typeof directValue === 'number' && Number.isFinite(directValue)) return directValue;
        return getFampnnScalar(fampnnPayload, 'fampnn_max_residue_psce', 'max_residue_psce');
    }, [fampnnPayload, selectedDesign?.fampnn_max_residue_psce]);
    const sourceBackboneReference = useMemo<ReferenceStructure | null>(() => {
        if (designLens !== 'ppiflow') return null;
        const sourceName = typeof selectedDesignPpiflowRecord?.source_design_name === 'string' && selectedDesignPpiflowRecord.source_design_name.trim()
            ? selectedDesignPpiflowRecord.source_design_name.trim()
            : 'Source Backbone';
        return {
            url: `/api/designs/${selectedDesign?.id}/source-pdb`,
            format: 'pdb',
            name: `Source Backbone • ${sourceName}`,
        };
    }, [designLens, selectedDesign?.id, selectedDesignPpiflowRecord]);

    const conforNetsConformerSet = useMemo(() => buildConforNetsConformerSet(designs, selectedDesignId), [designs, selectedDesignId]);
    const conforNetsNavigation = useMemo(() => buildConforNetsConformerNavigation(conforNetsConformerSet), [conforNetsConformerSet]);
    const resolvedConforNetsOverlayIds = useMemo(
        () => resolveConforNetsOverlayIds(conforNetsConformerSet, conforNetsOverlayIds),
        [conforNetsConformerSet, conforNetsOverlayIds],
    );
    const conforNetsDefaultChainId = useMemo(
        () => getConforNetsDefaultChainId(selectedDesign ?? null) ?? (conforNetsConformerSet ? 'A' : null),
        [conforNetsConformerSet, selectedDesign],
    );
    const conforNetsScalarPlddt = getConforNetsScalarPlddt(selectedDesign ?? null);
    const conforNetsArtifactManifest = asRecord(asRecord(selectedDesign?.confidence_metrics)?.confornets_artifact_manifest);
    const conforNetsTensorCountRaw = conforNetsArtifactManifest?.full_confidence_tensor_count;
    const conforNetsFullConfidenceTensorCount = typeof conforNetsTensorCountRaw === 'number' && Number.isFinite(conforNetsTensorCountRaw)
        ? conforNetsTensorCountRaw
        : typeof conforNetsTensorCountRaw === 'string' && conforNetsTensorCountRaw.trim() && Number.isFinite(Number(conforNetsTensorCountRaw))
            ? Number(conforNetsTensorCountRaw)
            : null;
    const conforNetsUsesScalarPlddtFallback = Boolean(
        conforNetsConformerSet && conforNetsScalarPlddt !== null && conforNetsFullConfidenceTensorCount === 0,
    );
    useEffect(() => {
        const isAlreadyResolved = conforNetsOverlayIds.length === resolvedConforNetsOverlayIds.length
            && conforNetsOverlayIds.every((id, index) => id === resolvedConforNetsOverlayIds[index]);
        if (!isAlreadyResolved) setConforNetsOverlayIds(resolvedConforNetsOverlayIds);
    }, [conforNetsOverlayIds, resolvedConforNetsOverlayIds]);
    const selectConforNetsConformerByIndex = useCallback((nextIndex: number) => {
        if (!conforNetsConformerSet) return;
        const lastIndex = conforNetsConformerSet.conformers.length - 1;
        const clampedIndex = Math.min(Math.max(nextIndex, 0), lastIndex);
        const nextConformer = conforNetsConformerSet.conformers[clampedIndex];
        if (nextConformer && nextConformer.id !== selectedDesignId) setSelectedDesignId(nextConformer.id);
    }, [conforNetsConformerSet, selectedDesignId, setSelectedDesignId]);
    const toggleConforNetsOverlay = useCallback((conformerId: string) => {
        setConforNetsOverlayIds((currentIds) => (
            currentIds.includes(conformerId)
                ? currentIds.filter((id) => id !== conformerId)
                : [...currentIds, conformerId]
        ));
    }, []);

    const preferredRfMetricScope = normalizeRfScreeningScope(activeJob?.params?.rfantibody_screen_reference_scope) ?? 'cdr_loops';
    const effectiveRfMetricScope = rfMetricScope ?? preferredRfMetricScope;
    const rfMetricLabels = RF_SCOPE_LABELS[effectiveRfMetricScope];
    const rfLoopEntries = getRfLoopEntries(selectedDesign ?? null);
    const rfaConfidenceScope = useMemo(() => extractRfaConfidenceScope(selectedDesign, designLens), [designLens, selectedDesign]);
    const rfaModifiableResidueMask = useMemo(() => extractRfaModifiableResidueMask(rfaConfidenceScope), [rfaConfidenceScope]);
    const confidenceSemantics = useMemo(
        () => resolveStructureViewerConfidenceSemantics({ activeJobModelId: activeJob?.model_id, designLens }),
        [activeJob?.model_id, designLens],
    );
    const bfactorLabel = rfaModifiableResidueMask ? 'RFA Mod pLDDT' : confidenceSemantics.shortLabel;
    const headlineConfidenceLabel = rfaModifiableResidueMask ? 'RFA Modifiable pLDDT' : confidenceSemantics.headlineLabel;

    const structureAnalysisRun = viewerAnalyses?.structureAnalysisRun ?? null;
    const structureAnalysis = viewerAnalyses?.structureAnalysis ?? null;
    const structureAnalysisBusy = viewerAnalyses?.structureAnalysisBusy ?? false;
    const onRunStructureAnalysis = viewerAnalyses?.onRunStructureAnalysis;
    const structureAnalysisStatus = structureAnalysisRun?.status ?? 'missing';
    const structureAnalysisStatusCopy = formatAnalysisStatus(structureAnalysisStatus);

    const chainMetricsRun = viewerAnalyses?.chainMetricsRun ?? null;
    const requiresBoundMetrics = selectedDesign?.core_protein_scientific_contract != null || Boolean(selectedDesign?.scientific_structure_document);
    const residueQuery = useQuery({
        queryKey: ['viewer-residue-metrics', selectedDesignId],
        enabled: Boolean(selectedDesignId),
        queryFn: async ({ signal }) => (await fetchDesignResidueMetrics(selectedDesignId!, undefined, signal)).data,
        retry: false,
    });
    const nativeMetrics = Boolean(selectedDesign?.scientific_structure_document || residueQuery.data?.schema_name === 'core_protein_viewer_metric');
    const chainQuery = useQuery({
        queryKey: ['viewer-native-chains', selectedDesignId],
        enabled: Boolean(selectedDesignId && nativeMetrics),
        queryFn: async ({ signal }) => (await fetchChainMetrics(selectedDesignId!, undefined, signal)).data,
        retry: false,
    });
    const nativeDocument = selectedDesign?.id === selectedDesignId && selectedDesign.scientific_structure_document?.candidateId === selectedDesignId
        && !(colorMode === 'cdr' && antibodyStructureUrl) ? selectedDesign.scientific_structure_document : null;
    const nativeResidue = useMemo(() => parseScientificNativeMetric(residueQuery.data, nativeDocument, 'residue_plddt', selectedDesignId ?? undefined), [residueQuery.data, nativeDocument, selectedDesignId]);
    const nativeChains = useMemo(() => parseScientificNativeMetric(chainQuery.data, nativeDocument, 'chain_metrics', selectedDesignId ?? undefined), [chainQuery.data, nativeDocument, selectedDesignId]);
    const nativeLayers = useMemo(() => nativePlddtLayers(nativeResidue), [nativeResidue]);
    const nativeResidueLayer = nativeLayers.residue;
    const nativeTokenAtomLayer = nativeLayers.atomTokens;
    const chainMetrics = useMemo(() => requiresBoundMetrics ? {} : viewerAnalyses?.chainMetrics ?? {}, [requiresBoundMetrics, viewerAnalyses?.chainMetrics]);
    const chainMetricsBusy = viewerAnalyses?.chainMetricsBusy ?? false;
    const onRunChainMetrics = viewerAnalyses?.onRunChainMetrics;
    const chainMetricsStatusCopy = formatAnalysisStatus(chainMetricsRun?.status ?? 'missing');

    const fampnnPsceProfileRun = viewerAnalyses?.fampnnPsceProfileRun ?? null;
    const fampnnPsceProfile = viewerAnalyses?.fampnnPsceProfile ?? null;
    const fampnnPscePolicy = fampnnPsceProfile?.policy;
    const [psceChainDraft, setPsceChainDraft] = useState('');
    const [psceCbetaDraft, setPsceCbetaDraft] = useState('');
    useEffect(() => {
        setPsceChainDraft(fampnnPscePolicy?.chain_id ?? '');
        setPsceCbetaDraft(fampnnPscePolicy ? (fampnnPscePolicy.ignore_cbeta ? 'exclude' : 'include') : '');
    }, [selectedDesignId, fampnnPscePolicy]);
    const fampnnPsceChains = useMemo(() => (fampnnPsceProfile?.chains ?? {}) as Record<string, FampnnPsceChainMetric>, [fampnnPsceProfile?.chains]);
    const fampnnPsceBusy = viewerAnalyses?.fampnnPsceBusy ?? false;
    const onRunFampnnPsceProfile = viewerAnalyses?.onRunFampnnPsceProfile;
    const fampnnPsceStatus = fampnnPsceProfileRun?.status ?? 'missing';
    const fampnnPsceStatusCopy = formatAnalysisStatus(fampnnPsceStatus);

    const paeRun = viewerAnalyses?.paeMatrixRun ?? null;
    const directPae = useQuery({
        queryKey: ['viewer-native-pae', selectedDesignId, nativeDocument?.contentSha256],
        enabled: Boolean(nativeDocument && selectedDesignId),
        queryFn: async ({ signal }) => (await fetchPAEData(selectedDesignId!, 1024, signal)).data,
        retry: false,
    });
    const paeRaw = directPae.data ?? viewerAnalyses?.paeMatrixData ?? null;
    const paeData = requiresBoundMetrics || nativeMetrics ? null : paeRaw as PAEData | null;
    const scientificPae = useMemo(() => paeRaw != null && (requiresBoundMetrics || nativeMetrics || asRecord(paeRaw)?.schema_name === 'core_protein_viewer_metric')
        ? parseScientificPae(paeRaw, nativeDocument, selectedDesignId ?? undefined) : null,
    [paeRaw, requiresBoundMetrics, nativeMetrics, nativeDocument, selectedDesignId]);
    const tokenPae = scientificPae?.status === 'ok' && scientificPae.axisKind === 'model_token' ? scientificPae : null;
    const paeMatrix = requiresBoundMetrics || nativeMetrics || scientificPae ? (scientificPae?.status === 'ok' ? scientificPae.matrix : null) : paeData?.pae_matrix ?? null;
    const paeBusy = viewerAnalyses?.paeMatrixBusy ?? false;
    const onRunPaeMatrix = nativeDocument ? undefined : viewerAnalyses?.onRunPaeMatrix;
    const paeStatusCopy = nativeDocument ? (directPae.isPending ? 'Loading native PAE…' : directPae.isError ? 'Native PAE request failed' : 'Native PAE read from retained result') : formatAnalysisStatus(paeRun?.status ?? 'missing');

    const ipsaeInterfaceRun = viewerAnalyses?.ipsaeInterfaceRun ?? null;
    const ipsaeInterface = viewerAnalyses?.ipsaeInterface ?? null;
    const ipsaeInterfaceBusy = viewerAnalyses?.ipsaeInterfaceBusy ?? false;
    const onRunIpsaeInterface = viewerAnalyses?.onRunIpsaeInterface;
    const ipsaeInterfaceStatusCopy = formatAnalysisStatus(ipsaeInterfaceRun?.status ?? 'missing');

    const contactMapRun = viewerAnalyses?.contactMapRun ?? null;
    const contactMap = requiresBoundMetrics ? null : viewerAnalyses?.contactMap ?? null;
    const contactMapBusy = viewerAnalyses?.contactMapBusy ?? false;
    const onRunContactMap = viewerAnalyses?.onRunContactMap;
    const contactMapStatusCopy = formatAnalysisStatus(contactMapRun?.status ?? 'missing');

    const chainPairIptm = viewerAnalyses?.chainPairIptm ?? null;
    const chainPairIptmLoading = viewerAnalyses?.chainPairIptmLoading ?? false;

    useEffect(() => {
        const data = !requiresBoundMetrics && !nativeMetrics ? residueQuery.data : null;
        setResidueMetricsCandidateId(selectedDesignId);
        setPlddtProfile(Array.isArray(data?.plddt) ? data.plddt : []);
        setResidueMetricNumbers(Array.isArray(data?.residue_numbers) ? data.residue_numbers : []);
    }, [requiresBoundMetrics, nativeMetrics, residueQuery.data, selectedDesignId]);

    const chainBoundaries = useMemo<ChainBoundary[]>(() => {
        const chainIds = Object.keys(chainMetrics).sort();
        let offset = 0;
        const boundaries: ChainBoundary[] = [];
        for (const chainId of chainIds) {
            const length = chainMetrics[chainId]?.length || 0;
            boundaries.push({ id: chainId, start: offset, end: offset + length });
            offset += length;
        }
        return boundaries;
    }, [chainMetrics]);
    const fampnnPsceChainIds = useMemo(() => Object.keys(fampnnPsceChains).sort(), [fampnnPsceChains]);
    const fampnnPsceBoundaries = useMemo<ChainBoundary[]>(() => {
        let offset = 0;
        const boundaries: ChainBoundary[] = [];
        for (const chainId of fampnnPsceChainIds) {
            const length = fampnnPsceChains[chainId]?.length || 0;
            boundaries.push({ id: chainId, start: offset, end: offset + length });
            offset += length;
        }
        return boundaries;
    }, [fampnnPsceChainIds, fampnnPsceChains]);
    const fampnnPsceProfileValues = useMemo(() => fampnnPsceChainIds.flatMap((chainId) => fampnnPsceChains[chainId]?.psce || []), [fampnnPsceChainIds, fampnnPsceChains]);
    const fampnnDerivedSummary = useMemo(() => {
        if (!fampnnPsceProfileValues.length) return null;
        const total = fampnnPsceProfileValues.reduce((sum, value) => sum + value, 0);
        return { avg_psce: total / fampnnPsceProfileValues.length, max_psce: Math.max(...fampnnPsceProfileValues), min_psce: Math.min(...fampnnPsceProfileValues) };
    }, [fampnnPsceProfileValues]);
    const effectiveFampnnAvgPsce = fampnnAvgPsce ?? fampnnDerivedSummary?.avg_psce ?? null;
    const effectiveFampnnMaxResiduePsce = fampnnMaxResiduePsce ?? fampnnDerivedSummary?.max_psce ?? null;

    const hasResidueConfidence = plddtProfile.length > 0 || Object.keys(chainMetrics).length > 0;
    const hasFampnnPsceProfile = fampnnPsceChainIds.length > 0;
    const hasPae = Array.isArray(paeMatrix) && paeMatrix.length > 0;
    const hasStructureSummary = Boolean(structureAnalysis);
    const hasIpsaeInterface = Boolean(ipsaeInterface && ((typeof ipsaeInterface.ipsae === 'number' && Number.isFinite(ipsaeInterface.ipsae)) || (ipsaeInterface.pair_scores?.length ?? 0) > 0));
    const hasContactMap = Array.isArray(contactMap?.distance_matrix) && contactMap.distance_matrix.length > 0;
    const hasChainPairIptm = Array.isArray(chainPairIptm?.iptm_matrix) && chainPairIptm.iptm_matrix.length > 0;
    const hasFampnnDesign = designLens === 'fampnn';
    const hasFrustrationSummary = selectedDesign?.frustration_high_count != null || selectedDesign?.frustration_min_count != null || !!selectedDesign?.frustration_residues?.length;
    const hasDesignabilitySection = hasFampnnDesign || hasFampnnPsceProfile || hasFrustrationSummary;
    const designabilityStatusCopy = hasFampnnDesign ? fampnnPsceStatusCopy : hasFrustrationSummary ? 'Available' : 'Not available';

    const viewerSections = useMemo(() => buildStructureViewerSections({ hasResidueConfidence, hasPaeMatrix: hasPae, hasStructureSummary, hasIpsaeInterface, hasChainPairIptm, hasContactMap, hasFampnnDesign, hasFampnnPsceProfile, hasFrustrationSummary }), [hasChainPairIptm, hasContactMap, hasFampnnDesign, hasFampnnPsceProfile, hasFrustrationSummary, hasIpsaeInterface, hasPae, hasResidueConfidence, hasStructureSummary]);
    const viewerQuickViews = useMemo(() => buildStructureViewerQuickViews({ confidenceLabel: bfactorLabel, hasResidueConfidence, hasPaeMatrix: hasPae, hasStructureSummary, hasIpsaeInterface, hasChainPairIptm, hasContactMap, hasFampnnDesign, hasFampnnPsceProfile, hasFrustrationSummary, hasCdrOverlay: Boolean(antibodySelections?.length) }), [antibodySelections?.length, bfactorLabel, hasChainPairIptm, hasContactMap, hasFampnnDesign, hasFampnnPsceProfile, hasFrustrationSummary, hasIpsaeInterface, hasPae, hasResidueConfidence, hasStructureSummary]);
    const quickViewById = useMemo(() => new Map(viewerQuickViews.map((quickView) => [quickView.id, quickView] as const)), [viewerQuickViews]);
    const fampnnPsceChartMax = useMemo(() => {
        const maxValue = fampnnPsceProfileValues.length ? Math.max(...fampnnPsceProfileValues) : 0;
        return Math.max(2.0, Math.ceil(maxValue * 2) / 2);
    }, [fampnnPsceProfileValues]);

    useEffect(() => {
        if (designLens !== 'fampnn' || !selectedDesignId) return;
        if (hasFampnnPsceProfile || fampnnPsceBusy || fampnnPsceStatus !== 'missing' || !onRunFampnnPsceProfile) return;
        onRunFampnnPsceProfile();
    }, [designLens, fampnnPsceBusy, fampnnPsceStatus, hasFampnnPsceProfile, onRunFampnnPsceProfile, selectedDesignId]);

    const effectiveColorMode = resolveEffectiveStructureViewerColorMode({ requestedMode: colorMode, hasResidueConfidence, hasFampnnPsceProfile, hasFrustrationResidues: Boolean(selectedDesign?.frustration_residues?.length) });
    const applyQuickView = useCallback((quickView: StructureViewerQuickViewSpec) => {
        setFocusedMetricSection(quickView.sectionId);
        setOverlayView(quickView.overlayView);
        setColorMode(quickView.colorMode);
    }, [setColorMode]);
    const handleOverlayTabClick = useCallback((nextOverlayView: OverlayView) => {
        setOverlayView(nextOverlayView);
        if (nextOverlayView === 'plddt') { setFocusedMetricSection('confidence'); return; }
        if (nextOverlayView === 'psce') { setFocusedMetricSection('designability'); return; }
        if (nextOverlayView === 'pae') { setFocusedMetricSection('geometry'); return; }
        if (effectiveColorMode === 'frustration') { setFocusedMetricSection('designability'); return; }
        if (effectiveColorMode === 'cdr') setFocusedMetricSection('confidence');
    }, [effectiveColorMode]);
    const isQuickViewActive = useCallback((quickView: StructureViewerQuickViewSpec) => (
        focusedMetricSection === quickView.sectionId && overlayView === quickView.overlayView && effectiveColorMode === quickView.colorMode
    ), [effectiveColorMode, focusedMetricSection, overlayView]);

    const viewerStructureUrl = effectiveColorMode === 'cdr' && antibodyStructureUrl ? antibodyStructureUrl : (selectedDesignId ? `/api/designs/${selectedDesignId}/pdb` : undefined);
    const viewerStructureFormat = effectiveColorMode === 'cdr' && antibodyStructureUrl ? 'pdb' : structureFormat;
    const viewerOverlayStructures = useMemo(() => {
        if (!conforNetsConformerSet || effectiveColorMode === 'cdr') return [];
        const conformerById = new Map(conforNetsConformerSet.conformers.map((conformer) => [conformer.id, conformer]));
        return resolvedConforNetsOverlayIds.map((id) => {
            const conformer = conformerById.get(id);
            return {
                id,
                structureUrl: `/api/designs/${id}/pdb`,
                format: viewerStructureFormat,
                label: conformer?.frameIndex == null ? (conformer?.name ?? id) : `Frame ${conformer.frameIndex} • ${conformer.name}`,
            };
        });
    }, [conforNetsConformerSet, effectiveColorMode, resolvedConforNetsOverlayIds, viewerStructureFormat]);

    useEffect(() => {
        if (selectedChain && !new Set([...Object.keys(chainMetrics), ...fampnnPsceChainIds]).has(selectedChain)) setSelectedChain(null);
    }, [chainMetrics, fampnnPsceChainIds, selectedChain]);
    useEffect(() => {
        if ((overlayView === 'plddt' && !hasResidueConfidence) || (overlayView === 'psce' && !hasFampnnPsceProfile) || (overlayView === 'pae' && !hasPae)) {
            setOverlayView('metrics');
            setFocusedMetricSection('summary');
        }
    }, [hasFampnnPsceProfile, hasPae, hasResidueConfidence, overlayView]);

    const metricSectionTitle = getMetricSectionTitle(designLens);
    const stageGuidance = getStageGuidance(designLens, hasResidueConfidence);
    const structureMetricCards = buildStructureMetricCards({ selectedDesign, designLens, effectiveRfMetricScope, effectiveFampnnAvgPsce, effectiveFampnnMaxResiduePsce, headlineConfidenceLabel, getMetricColor });
    const chainMetricChainCount = Object.keys(chainMetrics).length;
    const confidenceResidueCount = plddtProfile.length > 0 ? plddtProfile.length : Object.values(chainMetrics).reduce((sum, metric) => sum + (metric?.length || 0), 0);
    const confidenceOverlayReadyCopy = conforNetsUsesScalarPlddtFallback ? `Uniform scalar pLDDT ${formatMetricValue(conforNetsScalarPlddt, 1)}; no residue tensor.` : `${headlineConfidenceLabel} overlay ready: ${bfactorLabel} residue/chain map.`;
    const interfacePairScoreCount = ipsaeInterface?.pair_scores?.length ?? 0;
    const chainPairIptmChainCount = chainPairIptm?.chain_ids?.length ?? 0;
    const overlayTabs = [
        { id: 'metrics', label: 'Metrics' },
        ...(hasResidueConfidence ? [{ id: 'plddt', label: bfactorLabel }] : []),
        ...(hasFampnnPsceProfile ? [{ id: 'psce', label: 'PSCE' }] : []),
        ...(hasPae ? [{ id: 'pae', label: 'PAE' }] : []),
    ] as Array<{ id: OverlayView; label: string }>;

    const plddtResidueColors = useMemo(() => {
        if (effectiveColorMode !== 'plddt') return undefined;
        return buildPlddtResidueColorMap({ chainMetrics, plddtProfile, residueNumbers: residueMetricNumbers, fallbackChainId: conforNetsDefaultChainId, scalarPlddtFallback: conforNetsScalarPlddt, preferScalarFallback: conforNetsUsesScalarPlddtFallback, residueMask: rfaModifiableResidueMask, maskMode: rfaModifiableResidueMask ? 'include_only' : 'none', colorForValue: plddtColor });
    }, [chainMetrics, conforNetsDefaultChainId, conforNetsScalarPlddt, conforNetsUsesScalarPlddtFallback, effectiveColorMode, plddtProfile, residueMetricNumbers, rfaModifiableResidueMask]);
    const fampnnPsceResidueColors = useMemo(() => buildFampnnPsceResidueColors({ effectiveColorMode, hasFampnnPsceProfile, fampnnPsceChainIds, fampnnPsceChains }), [effectiveColorMode, fampnnPsceChainIds, fampnnPsceChains, hasFampnnPsceProfile]);
    const residueMetricLayer = useMemo(() => buildResidueMetricLayer({ selectedDesign, effectiveColorMode, plddtResidueColors, chainMetrics, conforNetsDefaultChainId, residueMetricNumbers, plddtProfile, conforNetsScalarPlddt, bfactorLabel, fampnnPsceResidueColors, fampnnPsceChainIds, fampnnPsceChains }), [bfactorLabel, chainMetrics, conforNetsDefaultChainId, conforNetsScalarPlddt, effectiveColorMode, fampnnPsceChainIds, fampnnPsceChains, fampnnPsceResidueColors, plddtProfile, plddtResidueColors, residueMetricNumbers, selectedDesign]);
    const pairMetricLayers = useMemo(() => buildPairMetricLayers({ chainMetrics, contactMap, paeData, paeMatrix, scientificPae, requiresBoundMetrics }), [chainMetrics, contactMap, paeData, paeMatrix, scientificPae, requiresBoundMetrics]);
    const derivedComponents = useMemo(() => buildDerivedComponents(chainMetrics), [chainMetrics]);
    const interfaceMetricLayers = useMemo(() => buildInterfaceMetricLayers({ activeJobId: activeJob?.id, ipsaeInterface, ipsaeInterfaceRun }), [activeJob?.id, ipsaeInterface, ipsaeInterfaceRun]);
    const structureScalarMetricLayers = useMemo(() => buildStructureScalarMetricLayers({ activeJobId: activeJob?.id, selectedDesign, structureAnalysis }), [activeJob?.id, selectedDesign, structureAnalysis]);
    const subunitMeanPlddtLayer = useMemo(() => buildSubunitMeanPlddtLayer({ activeJobId: activeJob?.id, selectedDesignId: selectedDesign?.id, chainMetrics }), [activeJob?.id, chainMetrics, selectedDesign?.id]);
    const allMetricLayers = useMemo<readonly MetricLayer[]>(() => [...(nativeResidueLayer ? [nativeResidueLayer] : []), ...(nativeTokenAtomLayer ? [nativeTokenAtomLayer] : []), ...structureScalarMetricLayers, ...(subunitMeanPlddtLayer ? [subunitMeanPlddtLayer] : []), ...pairMetricLayers, ...interfaceMetricLayers], [nativeResidueLayer, nativeTokenAtomLayer, interfaceMetricLayers, pairMetricLayers, structureScalarMetricLayers, subunitMeanPlddtLayer]);
    const fampnnPscePlot = useMemo(() => buildFampnnPscePlot({ selectedDesign, hasFampnnPsceProfile, selectedChain, fampnnPsceChainIds, fampnnPsceChains }), [fampnnPsceChainIds, fampnnPsceChains, hasFampnnPsceProfile, selectedChain, selectedDesign]);

    return {
        overlayView, focusedMetricSection, plddtProfile, selectedChain, setSelectedChain,
        designOrigin, governedWorkbenchContext, awaitingGovernedWorkbenchIdentity, designLens,
        sourceBackboneReference, conforNetsConformerSet, conforNetsNavigation, resolvedConforNetsOverlayIds,
        selectConforNetsConformerByIndex, toggleConforNetsOverlay,
        effectiveRfMetricScope, rfMetricLabels, rfLoopEntries, confidenceSemantics, bfactorLabel,
        structureAnalysisRun, structureAnalysis, structureAnalysisBusy, onRunStructureAnalysis, structureAnalysisStatus, structureAnalysisStatusCopy,
        chainMetricsRun, requiresBoundMetrics, residueQuery, nativeMetrics, chainQuery, nativeDocument, nativeResidue, nativeChains, nativeResidueLayer,
        chainMetrics, chainMetricsBusy, onRunChainMetrics, chainMetricsStatusCopy,
        fampnnPsceProfileRun, fampnnPsceProfile, psceChainDraft, setPsceChainDraft, psceCbetaDraft, setPsceCbetaDraft,
        fampnnPsceChains, fampnnPsceBusy, onRunFampnnPsceProfile, fampnnPsceStatusCopy,
        paeRun, scientificPae, tokenPae, paeMatrix, paeBusy, onRunPaeMatrix, paeStatusCopy,
        ipsaeInterfaceRun, ipsaeInterface, ipsaeInterfaceBusy, onRunIpsaeInterface, ipsaeInterfaceStatusCopy,
        contactMapRun, contactMapBusy, onRunContactMap, contactMapStatusCopy,
        chainPairIptm, chainPairIptmLoading, chainBoundaries, fampnnPsceChainIds, fampnnPsceBoundaries,
        fampnnPsceProfileValues, hasResidueConfidence, hasFampnnPsceProfile, hasIpsaeInterface, hasContactMap,
        hasChainPairIptm, hasFampnnDesign, hasFrustrationSummary, hasDesignabilitySection, designabilityStatusCopy,
        viewerSections, quickViewById, fampnnPsceChartMax, effectiveColorMode, applyQuickView, handleOverlayTabClick, isQuickViewActive,
        viewerStructureUrl, viewerStructureFormat, viewerOverlayStructures, metricSectionTitle, stageGuidance, structureMetricCards,
        chainMetricChainCount, confidenceResidueCount, confidenceOverlayReadyCopy, interfacePairScoreCount, chainPairIptmChainCount,
        overlayTabs, plddtResidueColors, residueMetricLayer, derivedComponents, allMetricLayers, fampnnPscePlot,
    };
}
