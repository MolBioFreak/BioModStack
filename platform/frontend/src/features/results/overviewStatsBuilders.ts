import type { Design } from '../../lib/api';
import { inferDesignOutputSource } from '../../components/designOutputSource';
import { applyAuthoritativeDesignSummary } from '../../lib/clientDerivedResultsPolicy';
import { getBindingTier, summarizeBindingMetricUsage } from './metricHelpers';
import {
    getFampnnMaxResiduePsce,
    getPpiflowAnchorRecord,
    getPpiflowScoreRecord,
    getPpiflowSourceKey,
} from './modelRecordHelpers';
import { isFiniteNumber } from './reviewSortFilterHelpers';
import type {
    GateBackboneSummary,
    ReviewBackboneRow,
    ReviewRepresentative,
    RfReviewSet,
} from './types';

export function buildReviewBackboneRows(input: {
    reviewSelectionRequired: boolean;
    backboneSummary: UntypedApiValue;
    currentGateBackboneSummary: GateBackboneSummary | null;
    gateCandidateBackboneSummary: GateBackboneSummary | null;
    gateRawBackboneSummary: GateBackboneSummary | null;
    gateFilteredBackboneSummary: GateBackboneSummary | null;
}): ReviewBackboneRow[] {
    const {
        reviewSelectionRequired,
        backboneSummary,
        currentGateBackboneSummary,
        gateCandidateBackboneSummary,
        gateRawBackboneSummary,
        gateFilteredBackboneSummary,
    } = input;
    if (reviewSelectionRequired) return [];
    const ids = new Set<number>();
    const apiBackbones = (backboneSummary?.backbones || {}) as Record<string, UntypedApiValue>;
    const currentEntries = (currentGateBackboneSummary?.backbones || {}) as Record<string, UntypedApiValue>;
    for (const key of Object.keys(currentEntries)) {
        const parsed = Number(key);
        if (Number.isFinite(parsed)) ids.add(parsed);
    }
    if (!ids.size) {
        for (const key of Object.keys(apiBackbones)) {
            const parsed = Number(key);
            if (Number.isFinite(parsed)) ids.add(parsed);
        }
    }

    return Array.from(ids)
        .sort((a, b) => a - b)
        .map((backboneId) => {
            const idKey = String(backboneId);
            const apiEntry = apiBackbones[idKey];
            const currentEntry = currentEntries[idKey];
            const summaryEntry = apiEntry ?? currentEntry;
            const candidateEntry = gateCandidateBackboneSummary?.backbones?.[idKey];
            const rawEntry = gateRawBackboneSummary?.backbones?.[idKey];
            const filteredEntry = gateFilteredBackboneSummary?.backbones?.[idKey];
            return {
                id: backboneId,
                count: currentEntry?.count ?? apiEntry?.count ?? 0,
                avgPlddt: summaryEntry?.avg_plddt ?? null,
                avgIptm: summaryEntry?.avg_iptm ?? null,
                avgH3: summaryEntry?.avg_cdr_h3_length ?? null,
                avgTargetContacts: summaryEntry?.avg_target_contacts ?? null,
                minTargetContacts: summaryEntry?.min_target_contacts ?? null,
                maxTargetContacts: summaryEntry?.max_target_contacts ?? null,
                avgEpitopeContacts: summaryEntry?.avg_epitope_contacts ?? null,
                minEpitopeContacts: summaryEntry?.min_epitope_contacts ?? null,
                maxEpitopeContacts: summaryEntry?.max_epitope_contacts ?? null,
                avgEpitopeDistance: summaryEntry?.avg_epitope_distance ?? null,
                minEpitopeDistance: summaryEntry?.min_epitope_distance ?? null,
                maxEpitopeDistance: summaryEntry?.max_epitope_distance ?? null,
                representative: summaryEntry?.representative ?? null,
                candidateCount: candidateEntry?.count ?? null,
                rawCount: rawEntry?.count ?? null,
                filteredCount: filteredEntry?.count ?? null,
                previewName: candidateEntry?.sample_names?.[0] || null,
            };
        });
}

export function buildOverviewStats(input: {
    nativeResults: boolean;
    statsDesigns: Design[];
    serverSummary: UntypedApiValue;
    totalDesigns: number;
    useClientSourcePagination: boolean;
}) {
    const {
        nativeResults,
        statsDesigns,
        serverSummary: designsDataSummary,
        totalDesigns,
        useClientSourcePagination,
    } = input;
    const designsData = designsDataSummary ? { data: { summary: designsDataSummary } } : undefined;
    const designs = nativeResults ? [] : statsDesigns;
    if (designs.length === 0) return null;
    const plddts = designs.map(d => d.plddt_overall).filter((v): v is number => v != null);
    const paes = designs.map(d => d.pae_overall).filter((v): v is number => v != null);
    const ptms = designs.map(d => d.ptm).filter((v): v is number => v != null);
    const iptms = designs.map(d => d.iptm).filter((v): v is number => v != null);
    const ipsaes = designs.map(d => d.ipsae).filter((v): v is number => v != null);
    const affinities = designs.map(d => d.affinity_score).filter((v): v is number => v != null);
    const binderProbs = designs.map(d => d.binder_probability).filter((v): v is number => v != null);
    const epitopeContacts = designs.map(d => d.epitope_contact_count).filter((v): v is number => v != null);
    const targetContacts = designs.map(d => d.target_contact_count).filter((v): v is number => v != null);
    const epitopeDistances = designs.map(d => d.epitope_min_distance).filter((v): v is number => v != null);
    const targetDistances = designs.map(d => d.target_min_distance).filter((v): v is number => v != null);
    const hotspotCoverage = designs.map(d => d.rfa_hotspot_covered_count).filter((v): v is number => v != null);
    const psces = designs.map(d => d.fampnn_psce).filter((v): v is number => v != null);
    const maxResiduePsces = designs.map(d => getFampnnMaxResiduePsce(d)).filter((v): v is number => v != null);
    const ppiflowDeltas = designs.map(d => d.maturation_selected_delta_interface ?? d.maturation_delta_interface).filter((v): v is number => v != null);
    const ppiflowInterfaceScores = designs.map(d => d.maturation_selected_interface_score ?? d.maturation_interface_score).filter((v): v is number => v != null);
    const ppiflowRmsd = designs.map(d => d.maturation_selected_rmsd ?? d.maturation_rmsd).filter((v): v is number => v != null);
    const ppiflowSeqIdentity = designs
        .map(d => {
            const score = getPpiflowScoreRecord(d as UntypedApiValue);
            return typeof score?.sequence_identity === 'number' ? score.sequence_identity : null;
        })
        .filter((v): v is number => v != null);
    const ppiflowAnchorCounts = designs
        .map(d => {
            const anchors = getPpiflowAnchorRecord(d as UntypedApiValue);
            return typeof anchors?.anchor_count === 'number' ? anchors.anchor_count : null;
        })
        .filter((v): v is number => v != null);
    const ppiflowClashCounts = designs
        .map(d => {
            const score = getPpiflowScoreRecord(d as UntypedApiValue);
            return typeof score?.clash_count_ca === 'number' ? score.clash_count_ca : null;
        })
        .filter((v): v is number => v != null);
    const ppiflowDesigns = designs.filter((d) => inferDesignOutputSource(d as UntypedApiValue) === 'ppiflow');
    const ppiflowUniqueSources = new Set(ppiflowDesigns.map((d) => getPpiflowSourceKey(d as UntypedApiValue)).filter(Boolean));
    const frustrationHigh = designs.map(d => d.frustration_high_count).filter((v): v is number => v != null);
    const frustrationPct = designs.map(d => d.frustration_pct_high).filter((v): v is number => v != null);
    const screenPassed = designs.filter((d) => d.passed_screen === true).length;
    const screenFailed = designs.filter((d) => d.passed_screen === false).length;
    const screeningReasons = new Map<string, number>();
    const bindingMetricUsage = summarizeBindingMetricUsage(designs);

    const tierCounts = { A: 0, B: 0, C: 0, D: 0, none: 0 };
    designs.forEach(d => {
        const tier = getBindingTier(d);
        if (tier.tier === 'A') tierCounts.A++;
        else if (tier.tier === 'B') tierCounts.B++;
        else if (tier.tier === 'C') tierCounts.C++;
        else if (tier.tier === 'D') tierCounts.D++;
        else tierCounts.none++;
        const reason = String(d.screening_reason || '').trim();
        if (reason) {
            screeningReasons.set(reason, (screeningReasons.get(reason) || 0) + 1);
        }
    });

    const sampleStats = {
        total: totalDesigns, // Use API total, not current page length
        pageSize: designs.length, // Current page count
        favorites: designs.filter(d => d.is_favorite).length,
        avgPlddt: plddts.length ? plddts.reduce((a, b) => a + b, 0) / plddts.length : null,
        avgPae: paes.length ? paes.reduce((a, b) => a + b, 0) / paes.length : null,
        avgPtm: ptms.length ? ptms.reduce((a, b) => a + b, 0) / ptms.length : null,
        avgIptm: iptms.length ? iptms.reduce((a, b) => a + b, 0) / iptms.length : null,
        avgIpsae: ipsaes.length ? ipsaes.reduce((a, b) => a + b, 0) / ipsaes.length : null,
        avgAffinity: affinities.length ? affinities.reduce((a, b) => a + b, 0) / affinities.length : null,
        avgBinderProb: binderProbs.length ? binderProbs.reduce((a, b) => a + b, 0) / binderProbs.length : null,
        avgEpitopeContacts: epitopeContacts.length ? epitopeContacts.reduce((a, b) => a + b, 0) / epitopeContacts.length : null,
        avgTargetContacts: targetContacts.length ? targetContacts.reduce((a, b) => a + b, 0) / targetContacts.length : null,
        avgEpitopeDistance: epitopeDistances.length ? epitopeDistances.reduce((a, b) => a + b, 0) / epitopeDistances.length : null,
        avgTargetDistance: targetDistances.length ? targetDistances.reduce((a, b) => a + b, 0) / targetDistances.length : null,
        avgHotspotCoverage: hotspotCoverage.length ? hotspotCoverage.reduce((a, b) => a + b, 0) / hotspotCoverage.length : null,
        avgPsce: psces.length ? psces.reduce((a, b) => a + b, 0) / psces.length : null,
        avgMaxResiduePsce: maxResiduePsces.length ? maxResiduePsces.reduce((a, b) => a + b, 0) / maxResiduePsces.length : null,
        avgPpiflowDeltaInterface: ppiflowDeltas.length ? ppiflowDeltas.reduce((a, b) => a + b, 0) / ppiflowDeltas.length : null,
        avgPpiflowInterfaceScore: ppiflowInterfaceScores.length ? ppiflowInterfaceScores.reduce((a, b) => a + b, 0) / ppiflowInterfaceScores.length : null,
        avgPpiflowRmsd: ppiflowRmsd.length ? ppiflowRmsd.reduce((a, b) => a + b, 0) / ppiflowRmsd.length : null,
        avgPpiflowSeqIdentity: ppiflowSeqIdentity.length ? ppiflowSeqIdentity.reduce((a, b) => a + b, 0) / ppiflowSeqIdentity.length : null,
        avgPpiflowAnchors: ppiflowAnchorCounts.length ? ppiflowAnchorCounts.reduce((a, b) => a + b, 0) / ppiflowAnchorCounts.length : null,
        ppiflowUniqueSources: ppiflowUniqueSources.size,
        ppiflowImproved: ppiflowDeltas.filter((value) => value < 0).length,
        ppiflowStable: ppiflowDeltas.filter((value) => value >= 0 && value <= 25).length,
        ppiflowDegraded: ppiflowDeltas.filter((value) => value > 25).length,
        ppiflowZeroClash: ppiflowClashCounts.filter((value) => value === 0).length,
        ppiflowClashy: ppiflowClashCounts.filter((value) => value > 0).length,
        ppiflowLowDrift: ppiflowRmsd.filter((value) => value <= 1.0).length,
        avgFrustrationHigh: frustrationHigh.length ? frustrationHigh.reduce((a, b) => a + b, 0) / frustrationHigh.length : null,
        avgFrustrationPctHigh: frustrationPct.length ? frustrationPct.reduce((a, b) => a + b, 0) / frustrationPct.length : null,
        annotatedWithFrustration: frustrationHigh.length,
        highConfidence: plddts.filter(v => v >= 80).length,
        lowError: paes.filter(v => v <= 5).length,
        highContacts: epitopeContacts.filter(v => v >= 5).length,
        tierA: tierCounts.A,
        tierB: tierCounts.B,
        tierC: tierCounts.C,
        tierD: tierCounts.D,
        bindingMetricLabel: bindingMetricUsage.label,
        bindingMetricThresholds: bindingMetricUsage.detail,
        bindingMetricDetail: bindingMetricUsage.thresholds,
        psceExcellent: psces.filter((value) => value <= 0.9).length,
        psceGood: psces.filter((value) => value > 0.9 && value <= 1.2).length,
        psceModerate: psces.filter((value) => value > 1.2 && value <= 1.6).length,
        psceReview: psces.filter((value) => value > 1.6).length,
        worstPsceClean: maxResiduePsces.filter((value) => value <= 1.6).length,
        worstPsceWatch: maxResiduePsces.filter((value) => value > 1.6 && value <= 2.4).length,
        worstPsceOutlier: maxResiduePsces.filter((value) => value > 2.4 && value <= 3.0).length,
        worstPsceSevere: maxResiduePsces.filter((value) => value > 3.0).length,
        screenPassed,
        screenFailed,
        topScreeningReasons: Array.from(screeningReasons.entries())
            .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
            .slice(0, 4),
    };
    const serverSummary = designsData?.data.summary;
    if (!serverSummary || useClientSourcePagination) return sampleStats;
    return applyAuthoritativeDesignSummary(sampleStats, serverSummary, designs.length);
}

export function buildRfReviewFallbackStats(input: {
    isPostRFantibodyReview: boolean;
    reviewSelectionRequired: boolean;
    reviewBackboneRows: ReviewBackboneRow[];
    reviewBackboneTotal: number;
    rfReviewSet: RfReviewSet | null;
    rfFilteredCount: number;
}) {
    const {
        isPostRFantibodyReview,
        reviewSelectionRequired,
        reviewBackboneRows,
        reviewBackboneTotal,
        rfReviewSet,
        rfFilteredCount,
    } = input;
    if (!isPostRFantibodyReview || reviewSelectionRequired || reviewBackboneRows.length === 0) return null;

    const representatives = reviewBackboneRows
        .map((row) => row.representative as ReviewRepresentative | null)
        .filter((representative): representative is ReviewRepresentative => representative != null);
    const average = (values: Array<number | null | undefined>) => {
        const numeric = values.filter(isFiniteNumber);
        return numeric.length ? numeric.reduce((sum, value) => sum + value, 0) / numeric.length : null;
    };
    const total = reviewBackboneTotal || reviewBackboneRows.reduce((sum, row) => sum + (row.count ?? 0), 0);
    const screenPassed = rfReviewSet === 'filtered'
        ? total
        : Math.min(rfFilteredCount, total);
    const screenFailed = Math.max(total - screenPassed, 0);

    return {
        total,
        pageSize: representatives.length,
        favorites: 0,
        avgPlddt: average(representatives.map((representative) => representative.plddt_overall)),
        avgPae: null,
        avgPtm: null,
        avgIptm: null,
        avgIpsae: null,
        avgAffinity: null,
        avgBinderProb: null,
        avgEpitopeContacts: average(representatives.map((representative) => representative.epitope_contact_count)),
        avgTargetContacts: average(representatives.map((representative) => representative.target_contact_count)),
        avgEpitopeDistance: average(representatives.map((representative) => representative.epitope_min_distance)),
        avgTargetDistance: average(representatives.map((representative) => representative.target_min_distance)),
        avgHotspotCoverage: average(representatives.map((representative) => representative.rfa_hotspot_covered_count)),
        avgPsce: null,
        avgMaxResiduePsce: null,
        avgPpiflowDeltaInterface: null,
        avgPpiflowInterfaceScore: null,
        avgPpiflowRmsd: null,
        avgPpiflowSeqIdentity: null,
        avgPpiflowAnchors: null,
        ppiflowUniqueSources: 0,
        ppiflowImproved: 0,
        ppiflowStable: 0,
        ppiflowDegraded: 0,
        ppiflowZeroClash: 0,
        ppiflowClashy: 0,
        ppiflowLowDrift: 0,
        avgFrustrationHigh: null,
        avgFrustrationPctHigh: null,
        annotatedWithFrustration: 0,
        highConfidence: representatives.filter((representative) => (representative.plddt_overall ?? 0) >= 80).length,
        lowError: 0,
        highContacts: representatives.filter((representative) => (representative.epitope_contact_count ?? 0) >= 5).length,
        tierA: 0,
        tierB: 0,
        tierC: 0,
        tierD: 0,
        bindingMetricLabel: 'binding quality',
        bindingMetricThresholds: 'Tier A-D thresholds are unavailable for this review-only aggregate.',
        bindingMetricDetail: 'Open a full design set to recover the normal binding metric distribution summary.',
        psceExcellent: 0,
        psceGood: 0,
        psceModerate: 0,
        psceReview: 0,
        worstPsceClean: 0,
        worstPsceWatch: 0,
        worstPsceOutlier: 0,
        worstPsceSevere: 0,
        screenPassed,
        screenFailed,
        topScreeningReasons: [],
        representativeFallback: true,
    };
}

export type OverviewStats =
    | NonNullable<ReturnType<typeof buildOverviewStats>>
    | NonNullable<ReturnType<typeof buildRfReviewFallbackStats>>;
