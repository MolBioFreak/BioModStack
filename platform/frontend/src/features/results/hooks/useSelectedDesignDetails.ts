import { useEffect, useMemo } from 'react';
import {
    inferDesignOutputSource,
    type OutputSourceFilter,
} from '../../../components/designOutputSource';
import { supportsViewerCapability } from '../../../lib/resultCapabilities';
import { RF_SCOPE_LABELS } from '../constants';
import type { AntibodyLoopRow } from '../types';
import {
    asRecord,
    formatSequenceViewerText,
    getCalibyScalar,
    getFampnnMaxResiduePsce,
    getFampnnRecord,
    getPpiflowRecord,
    getPpiflowSampleIndex,
    getPpiflowSourceKey,
    getPpiflowSourceOrdinal,
    parseStageSequenceEntries,
} from '../modelRecordHelpers';
import {
    getPreferredRfMetricScope,
    getRfLoopEntries,
    getRfLoopSummary,
    isFiniteNumber,
    normalizeLoopScopeLabel,
} from '../reviewSortFilterHelpers';
import {
    buildSelectedDesignLineageRows,
    buildSelectedDesignPpiflowLoopRows,
    buildSelectedDesignPpiflowSummaryRows,
    buildSelectedDesignSequenceSource,
    buildSelectedDesignStageSettings,
    buildSelectedDesignStageSettingsRows,
} from '../designDetailBuilders';
import { buildSelectedDesignMetricCards } from '../designMetricCardBuilders';
import {
    buildOverviewStats,
    buildRfReviewFallbackStats,
} from '../overviewStatsBuilders';
import type { ResultsCoreState } from './useResultsCoreState';
import type { ResultsJobsState } from './useResultsJobs';
import type { ResultsDesignsState } from './useResultsDesigns';
import type { ResultsTableProjectionState } from './useResultsTableProjection';
import type { DesignAnalysisQueriesState } from './useDesignAnalysisQueries';
import type { OverviewAnalysisSummaryState } from './useOverviewAnalysisSummary';

export function useSelectedDesignDetails(core: ResultsCoreState, jobsState: ResultsJobsState, designsState: ResultsDesignsState, tableProjection: ResultsTableProjectionState, analysisQueries: DesignAnalysisQueriesState, analysisSummary: OverviewAnalysisSummaryState) {
    const { selectedJobId, activeTab, setSelectedDesignId, selectedDesignId, antibodySourceFilter, setColorMode, rfReviewSet, rfMetricScope, setRfMetricScope } = core;
    const { activeJob, rfFilteredCount } = jobsState;
    const { isPostRFantibodyReview, reviewSelectionRequired, nativeResults, useClientSourcePagination, designs, orderedDesigns, selectedDesign, selectedDesignSupportsAntibodyAnalysis, selectedDesignSupportsPpiFlowAnalysis, selectedDesignSupportsSequenceAnalysis, selectedDesignReviewCapabilities, selectedDesignLens, reviewBackboneRows, reviewBackboneTotal, designsData, designsLoading } = designsState;
    const { sourceScopedDesigns, totalDesigns } = tableProjection;
    const { antibodyData } = analysisQueries;
    const { antibodySelections } = analysisSummary;
    const preferredRfMetricScope = useMemo(
        () => getPreferredRfMetricScope(activeJob, designs[0] || null),
        [activeJob, designs],
    );
    const selectedDesignRfLoopEntries = useMemo(() => getRfLoopEntries(selectedDesign), [selectedDesign]);
    const selectedDesignRfLoopSummary = useMemo(() => getRfLoopSummary(selectedDesign), [selectedDesign]);
    const rfMetricLabels = RF_SCOPE_LABELS[rfMetricScope];

    useEffect(() => {
        if (!isPostRFantibodyReview) return;
        setRfMetricScope(preferredRfMetricScope);
    }, [isPostRFantibodyReview, preferredRfMetricScope, selectedJobId, setRfMetricScope]);
    const hasCdrAnnotation = Boolean(
        selectedDesign && (
            selectedDesign.cdr_h1_length ||
            selectedDesign.cdr_h2_length ||
            selectedDesign.cdr_h3_length ||
            selectedDesign.cdr_l1_length ||
            selectedDesign.cdr_l2_length ||
            selectedDesign.cdr_l3_length ||
            antibodyData?.cdr_lengths?.H1 ||
            antibodyData?.cdr_lengths?.H2 ||
            antibodyData?.cdr_lengths?.H3 ||
            antibodyData?.cdr_lengths?.L1 ||
            antibodyData?.cdr_lengths?.L2 ||
            antibodyData?.cdr_lengths?.L3
        )
    );
    const hasCdrOverlay = Boolean(antibodySelections?.length);
    useEffect(() => {
        if (selectedDesignLens === 'fampnn') {
            setColorMode('fampnn_psce');
            return;
        }
        if (selectedDesignLens === 'pytorch_frustratometer') {
            setColorMode('default');
            return;
        }
        if (selectedDesignLens === 'validation' || selectedDesignLens === 'protenix') {
            setColorMode('plddt');
            return;
        }
        if (hasCdrAnnotation && hasCdrOverlay) {
            setColorMode('cdr');
            return;
        }
        setColorMode('default');
    }, [hasCdrAnnotation, hasCdrOverlay, selectedDesignLens, selectedJobId, setColorMode]);
    const antibodyDesignGroups = useMemo(() => {
        const grouped: Record<OutputSourceFilter, typeof designs> = { all: [], rfantibody: [], boltzgen: [], fampnn: [], caliby: [], ppiflow: [], confornets: [], esmfold2: [], imported: [], validation: [] };
        for (const design of orderedDesigns) {
            if (!supportsViewerCapability(design, 'antibody_backbone_metrics')) continue;
            const source = inferDesignOutputSource(design);
            grouped.all.push(design);
            if (source !== 'all') grouped[source].push(design);
        }
        grouped.ppiflow.sort((a, b) => {
            const ordinalDelta = (getPpiflowSourceOrdinal(a) ?? Number.MAX_SAFE_INTEGER) - (getPpiflowSourceOrdinal(b) ?? Number.MAX_SAFE_INTEGER);
            if (ordinalDelta !== 0) return ordinalDelta;
            const sourceDelta = getPpiflowSourceKey(a).localeCompare(getPpiflowSourceKey(b));
            if (sourceDelta !== 0) return sourceDelta;
            return (getPpiflowSampleIndex(a) ?? Number.MAX_SAFE_INTEGER) - (getPpiflowSampleIndex(b) ?? Number.MAX_SAFE_INTEGER);
        });
        return grouped;
    }, [orderedDesigns]);
    const antibodyTabDesigns = useMemo(() => {
        if (antibodySourceFilter === 'all') return antibodyDesignGroups.all;
        return antibodyDesignGroups[antibodySourceFilter] || [];
    }, [antibodyDesignGroups, antibodySourceFilter]);
    const selectedDesignSource = selectedDesign ? inferDesignOutputSource(selectedDesign) : 'all';
    const selectedDesignProvenance = useMemo(() => asRecord(selectedDesign?.provenance), [selectedDesign?.provenance]);
    const selectedDesignFampnnPayload = useMemo(() => (
        getFampnnRecord(selectedDesign)
    ), [selectedDesign]);
    const selectedDesignFampnnMaxResiduePsce = useMemo(
        () => getFampnnMaxResiduePsce(selectedDesign),
        [selectedDesign],
    );
    const selectedDesignCalibyPottsEnergy = useMemo(
        () => getCalibyScalar(selectedDesign, 'caliby_potts_energy', 'U'),
        [selectedDesign],
    );
    const selectedDesignCalibyScPlddt = useMemo(
        () => getCalibyScalar(selectedDesign, 'caliby_sc_plddt', 'sc_plddt', 'avg_plddt', 'mean_plddt', 'plddt'),
        [selectedDesign],
    );
    const selectedDesignCalibyScRmsd = useMemo(
        () => getCalibyScalar(selectedDesign, 'caliby_sc_rmsd', 'sc_rmsd', 'rmsd', 'ca_rmsd', 'bb_rmsd', 'backbone_rmsd'),
        [selectedDesign],
    );
    const selectedDesignPpiflowRecord = useMemo(() => (
        getPpiflowRecord(selectedDesign)
    ), [selectedDesign]);
    const selectedDesignHasPpiflowLens = selectedDesignLens === 'ppiflow' || Boolean(selectedDesignPpiflowRecord);
    const selectedDesignSequenceSource = useMemo(
        () => buildSelectedDesignSequenceSource(activeJob, selectedDesign, selectedDesignFampnnPayload),
        [activeJob, selectedDesign, selectedDesignFampnnPayload],
    );
    const selectedDesignSequenceEntries = useMemo(
        () => parseStageSequenceEntries(
            selectedDesignSequenceSource.sequence,
            selectedDesignFampnnPayload?.chain_avg_psce,
            selectedDesign?.detected_antibody_chains,
        ),
        [selectedDesign?.detected_antibody_chains, selectedDesignFampnnPayload, selectedDesignSequenceSource],
    );
    const selectedDesignSequenceSourceLabel = selectedDesignSequenceSource.kind === 'stage'
        ? 'Stage-native sequence output'
        : 'Structure-derived binder sequence';
    const selectedDesignFullSequence = useMemo(
        () => selectedDesignSequenceEntries.map((entry) => entry.sequence).join(''),
        [selectedDesignSequenceEntries],
    );
    const selectedDesignFullSequenceFasta = useMemo(() => {
        if (selectedDesignSequenceEntries.length === 0) return '';
        const recordName = selectedDesign?.name?.trim() || 'selected_design';
        return selectedDesignSequenceEntries
            .map((entry) => `>${recordName}|chain_${entry.chain}\n${entry.sequence}`)
            .join('\n');
    }, [selectedDesign?.name, selectedDesignSequenceEntries]);
    const selectedDesignSequenceChainSummary = useMemo(
        () => selectedDesignSequenceEntries.map((entry) => `${entry.chain} (${entry.length} aa)`).join(' • '),
        [selectedDesignSequenceEntries],
    );
    const selectedDesignSequenceViewerText = useMemo(
        () => formatSequenceViewerText(selectedDesignSequenceEntries),
        [selectedDesignSequenceEntries],
    );
    const selectedDesignStageSettings = useMemo(
        () => buildSelectedDesignStageSettings(
            activeJob,
            selectedDesignHasPpiflowLens,
            selectedDesignPpiflowRecord,
            selectedDesignProvenance,
            selectedDesignSource,
        ),
        [activeJob, selectedDesignHasPpiflowLens, selectedDesignPpiflowRecord, selectedDesignProvenance, selectedDesignSource],
    );
    const activeJobSelectedLoops = useMemo(
        () => normalizeLoopScopeLabel(activeJob?.selected_loop_scope) || '',
        [activeJob?.selected_loop_scope]
    );
    const selectedDesignStageSettingsRows = useMemo(
        () => buildSelectedDesignStageSettingsRows(
            selectedDesignStageSettings,
            selectedDesignSource,
            selectedDesignPpiflowRecord,
            activeJobSelectedLoops,
        ),
        [activeJobSelectedLoops, selectedDesignPpiflowRecord, selectedDesignSource, selectedDesignStageSettings],
    );
    const selectedDesignPpiflowSummaryRows = useMemo(
        () => buildSelectedDesignPpiflowSummaryRows(
            selectedDesign,
            selectedDesignHasPpiflowLens,
            selectedDesignPpiflowRecord,
        ),
        [selectedDesign, selectedDesignHasPpiflowLens, selectedDesignPpiflowRecord],
    );
    const selectedDesignLineageRows = useMemo(
        () => buildSelectedDesignLineageRows(activeJob, selectedDesign),
        [activeJob, selectedDesign],
    );
    const selectedDesignPpiflowLoopRows = useMemo(
        () => buildSelectedDesignPpiflowLoopRows(selectedDesign, selectedDesignSupportsPpiFlowAnalysis),
        [selectedDesign, selectedDesignSupportsPpiFlowAnalysis],
    );

    const selectedDesignMetricCards = useMemo(
        () => buildSelectedDesignMetricCards({
            selectedDesign,
            selectedDesignSupportsPpiFlowAnalysis,
            selectedDesignSupportsAntibodyAnalysis,
            selectedDesignSupportsSequenceAnalysis,
            selectedDesignReviewCapabilities,
            selectedDesignSource,
            selectedDesignPpiflowRecord,
            selectedDesignProvenance,
            selectedDesignFampnnMaxResiduePsce,
            selectedDesignCalibyPottsEnergy,
            selectedDesignCalibyScPlddt,
            selectedDesignCalibyScRmsd,
            antibodyData,
            rfMetricScope,
            rfMetricLabels,
        }),
        [antibodyData, rfMetricLabels, rfMetricScope, selectedDesign, selectedDesignCalibyPottsEnergy, selectedDesignCalibyScPlddt, selectedDesignCalibyScRmsd, selectedDesignFampnnMaxResiduePsce, selectedDesignPpiflowRecord, selectedDesignProvenance, selectedDesignReviewCapabilities, selectedDesignSource, selectedDesignSupportsAntibodyAnalysis, selectedDesignSupportsPpiFlowAnalysis, selectedDesignSupportsSequenceAnalysis],
    );
    useEffect(() => {
        if (reviewSelectionRequired) return;
        if (activeTab !== 'antibody') return;
        if (!selectedDesignId && antibodyTabDesigns.length > 0) {
            setSelectedDesignId(antibodyTabDesigns[0].id);
            return;
        }
        if (selectedDesignId && antibodyTabDesigns.length > 0 && !antibodyTabDesigns.some((d) => d.id === selectedDesignId)) {
            setSelectedDesignId(antibodyTabDesigns[0].id);
        }
    }, [activeTab, antibodyTabDesigns, reviewSelectionRequired, selectedDesignId, setSelectedDesignId]);
    const antibodyLoopRows = useMemo<AntibodyLoopRow[]>(() => {
        if (!selectedDesign) return [];
        const rows: AntibodyLoopRow[] = [
            { chain: 'H', region: 'H1', sequence: selectedDesign.cdr_h1 ?? antibodyData?.cdrs?.H1 ?? null, length: selectedDesign.cdr_h1_length ?? antibodyData?.cdr_lengths?.H1 ?? antibodyData?.cdrs?.H1?.length ?? null },
            { chain: 'H', region: 'H2', sequence: selectedDesign.cdr_h2 ?? antibodyData?.cdrs?.H2 ?? null, length: selectedDesign.cdr_h2_length ?? antibodyData?.cdr_lengths?.H2 ?? antibodyData?.cdrs?.H2?.length ?? null },
            { chain: 'H', region: 'H3', sequence: selectedDesign.cdr_h3 ?? antibodyData?.cdrs?.H3 ?? null, length: selectedDesign.cdr_h3_length ?? antibodyData?.cdr_lengths?.H3 ?? antibodyData?.cdrs?.H3?.length ?? null },
            { chain: 'L', region: 'L1', sequence: selectedDesign.cdr_l1 ?? antibodyData?.cdrs?.L1 ?? null, length: selectedDesign.cdr_l1_length ?? antibodyData?.cdr_lengths?.L1 ?? antibodyData?.cdrs?.L1?.length ?? null },
            { chain: 'L', region: 'L2', sequence: selectedDesign.cdr_l2 ?? antibodyData?.cdrs?.L2 ?? null, length: selectedDesign.cdr_l2_length ?? antibodyData?.cdr_lengths?.L2 ?? antibodyData?.cdrs?.L2?.length ?? null },
            { chain: 'L', region: 'L3', sequence: selectedDesign.cdr_l3 ?? antibodyData?.cdrs?.L3 ?? null, length: selectedDesign.cdr_l3_length ?? antibodyData?.cdr_lengths?.L3 ?? antibodyData?.cdrs?.L3?.length ?? null },
        ];
        return rows.filter((row) => row.sequence || row.length || row.chain === 'H');
    }, [selectedDesign, antibodyData]);
    const antibodyTopFrustrationResidues = useMemo(() => {
        const rows = Array.isArray(selectedDesign?.frustration_residues) ? selectedDesign.frustration_residues : [];
        return [...rows]
            .filter((row) => row && typeof row.pos === 'number' && isFiniteNumber(row.frust))
            .sort((a, b) => Math.abs(b.frust) - Math.abs(a.frust))
            .slice(0, 8);
    }, [selectedDesign]);
    const antibodyHasAnnotation = antibodyLoopRows.some((row) => Boolean(row.sequence));
    // Detect structure format from file extension
    const structureFormat: 'pdb' | 'cif' = /\.(cif|mmcif)$/i.test(selectedDesign?.pdb_path || '') ? 'cif' : 'pdb';
    const isLoading = designsLoading;

    // Quick stats for overview
    const statsDesigns = useClientSourcePagination ? sourceScopedDesigns : designs;
    const stats = useMemo(
        () => buildOverviewStats({
            nativeResults,
            statsDesigns,
            serverSummary: designsData?.data.summary,
            totalDesigns,
            useClientSourcePagination,
        }),
        [nativeResults, statsDesigns, designsData?.data.summary, totalDesigns, useClientSourcePagination],
    );
    const rfReviewFallbackStats = useMemo(
        () => buildRfReviewFallbackStats({
            isPostRFantibodyReview,
            reviewSelectionRequired,
            reviewBackboneRows,
            reviewBackboneTotal,
            rfReviewSet,
            rfFilteredCount,
        }),
        [isPostRFantibodyReview, reviewBackboneRows, reviewBackboneTotal, reviewSelectionRequired, rfFilteredCount, rfReviewSet],
    );
    const overviewStats = reviewSelectionRequired ? null : (stats ?? rfReviewFallbackStats);
    const usingReviewRepresentativeFallback = !stats && !!rfReviewFallbackStats;

    return { preferredRfMetricScope, selectedDesignRfLoopEntries, selectedDesignRfLoopSummary, rfMetricLabels, hasCdrAnnotation, hasCdrOverlay, antibodyDesignGroups, antibodyTabDesigns, selectedDesignSource, selectedDesignProvenance, selectedDesignFampnnPayload, selectedDesignFampnnMaxResiduePsce, selectedDesignCalibyPottsEnergy, selectedDesignCalibyScPlddt, selectedDesignCalibyScRmsd, selectedDesignPpiflowRecord, selectedDesignHasPpiflowLens, selectedDesignSequenceSource, selectedDesignSequenceEntries, selectedDesignSequenceSourceLabel, selectedDesignFullSequence, selectedDesignFullSequenceFasta, selectedDesignSequenceChainSummary, selectedDesignSequenceViewerText, selectedDesignStageSettings, activeJobSelectedLoops, selectedDesignStageSettingsRows, selectedDesignPpiflowSummaryRows, selectedDesignLineageRows, selectedDesignPpiflowLoopRows, selectedDesignMetricCards, antibodyLoopRows, antibodyTopFrustrationResidues, antibodyHasAnnotation, structureFormat, isLoading, statsDesigns, stats, rfReviewFallbackStats, overviewStats, usingReviewRepresentativeFallback };
}

export type SelectedDesignDetailsState = ReturnType<typeof useSelectedDesignDetails>;
