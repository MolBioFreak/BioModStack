import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { createLatestAsyncResourceController } from '../../../lib/latestAsyncResource';
import type { MolecularRevision } from '../../../lib/api';
import {
    fetchRestrictionAnalysisBatch,
    fetchRestrictionCatalogBrowse,
    fetchRestrictionCatalogDetails,
    parseRestrictionProducts,
    simulateRestrictionDigest,
    type RestrictionAnalysisBatch,
    type RestrictionCatalogReceipt,
    type RestrictionCatalogSummary,
    type RestrictionDigestSimulation,
    type RestrictionProductReleaseReceipt,
    type RestrictionSource,
} from '../../../lib/restrictionAnalysis';
import type { ActivePanel, SequenceData } from '../types';
import { fetchCurrentRevisionRef, type CurrentRevisionRef } from '../utils/currentRevision';
import type { MolBioMobileSurface } from '../utils/mobileLayout';
import { DEFAULT_MAPPED_ENZYMES } from '../utils/restrictionLabels';

interface UseRestrictionAuthorityArgs {
    activeWorkspaceId: string;
    activePanel: ActivePanel;
    selectedSequenceId: string | null;
    selectedExactMolecularRevision: MolecularRevision | null;
    isDirty: boolean;
    sequenceData: SequenceData;
    cutsitesVisible: boolean;
    isMobileMolBio: boolean;
    mobileSurface: MolBioMobileSurface;
    isToolPanelCollapsed: boolean;
    studioDigestOpen?: boolean;
}

export function useRestrictionAuthority({
    activeWorkspaceId,
    activePanel,
    selectedSequenceId,
    selectedExactMolecularRevision,
    isDirty,
    sequenceData,
    cutsitesVisible,
    isMobileMolBio,
    mobileSurface,
    isToolPanelCollapsed,
    studioDigestOpen = false,
}: UseRestrictionAuthorityArgs) {
    const queryClient = useQueryClient();
    const [selectedEnzymes, setSelectedEnzymes] = useState<string[]>([...DEFAULT_MAPPED_ENZYMES]);
    const [groupSameSiteLabels, setGroupSameSiteLabels] = useState(true);
    const [restrictionCatalog, setRestrictionCatalog] = useState<RestrictionCatalogReceipt | null>(null);
    const [restrictionCatalogRecords, setRestrictionCatalogRecords] = useState<RestrictionCatalogSummary[]>([]);
    const [restrictionProductEvidence, setRestrictionProductEvidence] = useState<RestrictionProductReleaseReceipt | null>(null);
    const [restrictionAnalysisState, setRestrictionAnalysis] = useState<{ key: string; batch: RestrictionAnalysisBatch } | null>(null);
    const [restrictionAuthorityLoading, setRestrictionAuthorityLoading] = useState(false);
    const [restrictionAuthorityError, setRestrictionAuthorityError] = useState<string | null>(null);
    const [restrictionDigest, setRestrictionDigest] = useState<RestrictionDigestSimulation | null>(null);
    const [restrictionDigestLoading, setRestrictionDigestLoading] = useState(false);
    const [restrictionDigestError, setRestrictionDigestError] = useState<string | null>(null);

    const restrictionCatalogRecordsRef = useRef<RestrictionCatalogSummary[]>([]);
    const restrictionAnalysisAbortRef = useRef<AbortController | null>(null);
    const restrictionAnalysisResultRef = useRef<{ key: string; batch: RestrictionAnalysisBatch } | null>(null);
    const restrictionAnalysisPendingRef = useRef<{
        key: string;
        enzymeIds: Set<string> | null;
        promise: Promise<RestrictionAnalysisBatch | undefined>;
    } | null>(null);
    const restrictionFullCatalogWaitRef = useRef<{
        source: RestrictionSource;
        workspace: string;
        resolve: Array<(batch: RestrictionAnalysisBatch | undefined) => void>;
    } | null>(null);
    const restrictionAnalysisControllerRef = useRef(createLatestAsyncResourceController());
    const restrictionAuthorityControllerRef = useRef(createLatestAsyncResourceController());
    const restrictionDigestControllerRef = useRef(createLatestAsyncResourceController());

    const [currentRevisionRef, setCurrentRevisionRef] = useState<CurrentRevisionRef | null>(null);
    const savedCleanRevision = !selectedExactMolecularRevision && !isDirty && selectedSequenceId
        && currentRevisionRef?.sequenceId === selectedSequenceId ? currentRevisionRef : null;

    const restrictionSource = useMemo<RestrictionSource | null>(() => {
        if (!sequenceData.sequence || sequenceData.sequenceType !== 'dna') return null;
        if (savedCleanRevision && savedCleanRevision.content_length === sequenceData.sequence.length) {
            return {
                kind: 'molecular_revision',
                sequence_id: savedCleanRevision.sequenceId,
                revision_id: savedCleanRevision.revision_id,
                expected_content_sha256: savedCleanRevision.content_sha256,
                topology: sequenceData.circular ? 'circular' : 'linear',
            };
        }
        if (selectedExactMolecularRevision) {
            return {
                kind: 'molecular_revision',
                sequence_id: selectedExactMolecularRevision.sequence_id,
                revision_id: selectedExactMolecularRevision.revision_id,
                expected_content_sha256: selectedExactMolecularRevision.content_sha256,
                topology: sequenceData.circular ? 'circular' : 'linear',
            };
        }
        return {
            kind: 'inline_dna',
            name: sequenceData.name,
            dna: sequenceData.sequence,
            topology: sequenceData.circular ? 'circular' : 'linear',
            molecule_strandedness: sequenceData.moleculeStrandedness ?? 'unknown',
        };
    }, [
        savedCleanRevision,
        selectedExactMolecularRevision,
        sequenceData.circular,
        sequenceData.moleculeStrandedness,
        sequenceData.name,
        sequenceData.sequence,
        sequenceData.sequenceType,
    ]);

    const restrictionAnalysisKey = useMemo(() => JSON.stringify([
        activeWorkspaceId,
        restrictionSource,
        restrictionCatalog?.catalog_id,
        restrictionCatalog?.catalog_sha256,
    ]), [activeWorkspaceId, restrictionCatalog?.catalog_id, restrictionCatalog?.catalog_sha256, restrictionSource]);

    const restrictionAnalysis = restrictionAnalysisState?.key === restrictionAnalysisKey
        ? restrictionAnalysisState.batch
        : null;
    const restrictionAnalysisKeyRef = useRef(restrictionAnalysisKey);
    useLayoutEffect(() => {
        restrictionAnalysisKeyRef.current = restrictionAnalysisKey;
    }, [restrictionAnalysisKey]);

    useEffect(() => {
        restrictionDigestControllerRef.current.begin();
        restrictionAnalysisControllerRef.current.begin();
        restrictionAnalysisResultRef.current = null;
        restrictionAnalysisPendingRef.current = null;
        restrictionAnalysisAbortRef.current?.abort();
        setRestrictionAnalysis(null);
        setRestrictionDigest(null);
        setRestrictionDigestLoading(false);
        setRestrictionDigestError(null);
        setRestrictionAuthorityLoading(false);
    }, [restrictionAnalysisKey]);

    const runRestrictionAnalysis = useCallback((enzymeIds?: string[]): Promise<RestrictionAnalysisBatch | undefined> => {
        if (!restrictionSource || !restrictionCatalog || enzymeIds?.length === 0
            || restrictionAnalysisKeyRef.current !== restrictionAnalysisKey) {
            return Promise.resolve(undefined);
        }
        const pending = restrictionAnalysisPendingRef.current;
        if (pending?.key === restrictionAnalysisKey
            && (pending.enzymeIds === null || (enzymeIds && enzymeIds.every(id => pending.enzymeIds!.has(id))))) {
            return pending.promise;
        }
        const existing = restrictionAnalysisResultRef.current?.key === restrictionAnalysisKey
            ? restrictionAnalysisResultRef.current.batch
            : null;
        if (enzymeIds && existing) {
            const covered = new Set(existing.analysis.enzyme_summaries.map(summary => summary.enzyme_id));
            if (enzymeIds.every(id => covered.has(id))) return Promise.resolve(existing);
        }
        restrictionAnalysisAbortRef.current?.abort();
        const abort = new AbortController();
        restrictionAnalysisAbortRef.current = abort;
        const controller = restrictionAnalysisControllerRef.current;
        const token = controller.begin();
        const isCurrent = () => controller.isCurrent(token) && !abort.signal.aborted
            && restrictionAnalysisKeyRef.current === restrictionAnalysisKey;
        setRestrictionAuthorityLoading(true);
        setRestrictionAuthorityError(null);
        const publish = (batch: RestrictionAnalysisBatch) => {
            const entry = { key: restrictionAnalysisKey, batch };
            restrictionAnalysisResultRef.current = entry;
            setRestrictionAnalysis(entry);
        };
        const promise = fetchRestrictionAnalysisBatch({
            source: restrictionSource,
            catalog: restrictionCatalog,
            records: restrictionCatalogRecordsRef.current,
            enzymeIds,
            signal: abort.signal,
            onProgress: (batch) => {
                if (!isCurrent()) return;
                const covered = new Set(batch.analysis.enzyme_summaries.map(summary => summary.enzyme_id));
                if (!existing || existing.analysis.enzyme_summaries.every(summary => covered.has(summary.enzyme_id))) publish(batch);
            },
        }).then((batch) => {
            if (!isCurrent()) return undefined;
            publish(batch);
            if (batch.failed_enzyme_ids?.length) {
                setRestrictionAuthorityError(`${batch.failed_enzyme_ids.length} enzymes unavailable; successful analysis is retained.`);
            }
            return batch;
        }).catch((err) => {
            if (isCurrent()) setRestrictionAuthorityError(err instanceof Error ? err.message : 'Restriction analysis is unavailable.');
            return undefined;
        }).finally(() => {
            if (isCurrent()) {
                restrictionAnalysisPendingRef.current = null;
                setRestrictionAuthorityLoading(false);
            }
        });
        restrictionAnalysisPendingRef.current = {
            key: restrictionAnalysisKey,
            enzymeIds: enzymeIds ? new Set(enzymeIds) : null,
            promise,
        };
        return promise;
    }, [restrictionAnalysisKey, restrictionCatalog, restrictionSource]);

    const requestFullRestrictionAnalysis = useCallback((): Promise<RestrictionAnalysisBatch | undefined> => {
        if (restrictionCatalog) return runRestrictionAnalysis();
        if (!restrictionSource || restrictionAnalysisKeyRef.current !== restrictionAnalysisKey) return Promise.resolve(undefined);
        return new Promise(resolve => {
            const waiting = restrictionFullCatalogWaitRef.current;
            if (waiting && waiting.source === restrictionSource && waiting.workspace === activeWorkspaceId) {
                waiting.resolve.push(resolve);
            } else {
                waiting?.resolve.forEach(finish => finish(undefined));
                restrictionFullCatalogWaitRef.current = { source: restrictionSource, workspace: activeWorkspaceId, resolve: [resolve] };
            }
        });
    }, [activeWorkspaceId, restrictionAnalysisKey, restrictionCatalog, restrictionSource, runRestrictionAnalysis]);

    useEffect(() => {
        const waiting = restrictionFullCatalogWaitRef.current;
        if (!waiting) return;
        if (waiting.source !== restrictionSource || waiting.workspace !== activeWorkspaceId) {
            restrictionFullCatalogWaitRef.current = null;
            waiting.resolve.forEach(finish => finish(undefined));
        } else if (restrictionCatalog) {
            restrictionFullCatalogWaitRef.current = null;
            void runRestrictionAnalysis().then(batch => waiting.resolve.forEach(finish => finish(batch)));
        }
    }, [activeWorkspaceId, restrictionCatalog, restrictionSource, runRestrictionAnalysis]);

    useEffect(() => () => {
        restrictionAuthorityControllerRef.current.dispose();
        restrictionAnalysisControllerRef.current.dispose();
        restrictionAnalysisAbortRef.current?.abort();
        restrictionDigestControllerRef.current.dispose();
        restrictionFullCatalogWaitRef.current?.resolve.forEach(finish => finish(undefined));
        restrictionFullCatalogWaitRef.current = null;
    }, []);

    const runRestrictionDigest = useCallback((enzymeIds: string[], excludedCleavageGroupIds?: string[]) => {
        const controller = restrictionDigestControllerRef.current;
        const token = controller.begin();
        setRestrictionDigest(null);
        setRestrictionDigestError(null);
        if (!restrictionSource || !restrictionCatalog || enzymeIds.length === 0) {
            setRestrictionDigestLoading(false);
            return;
        }
        setRestrictionDigestLoading(true);
        void simulateRestrictionDigest({
            source: restrictionSource,
            catalog: { catalog_id: restrictionCatalog.catalog_id, expected_catalog_sha256: restrictionCatalog.catalog_sha256 },
            enzymeIds,
            excludedCleavageGroupIds,
        }).then((result) => {
            if (controller.isCurrent(token)) setRestrictionDigest(result);
        }).catch((err) => {
            if (!controller.isCurrent(token)) return;
            setRestrictionDigest(null);
            setRestrictionDigestError(err instanceof Error ? err.message : 'Restriction digest is unavailable.');
        }).finally(() => {
            if (controller.isCurrent(token)) setRestrictionDigestLoading(false);
        });
    }, [restrictionCatalog, restrictionSource]);

    const handleRestrictionDigestSelection = useCallback((enzymeIds: string[]) => {
        void enzymeIds;
        restrictionDigestControllerRef.current.begin();
        setRestrictionDigest(null);
        setRestrictionDigestError(null);
        setRestrictionDigestLoading(false);
    }, []);

    // Saved, unedited molecule: Digest submits its current revision instead of inline DNA.
    useEffect(() => {
        if (isDirty) { setCurrentRevisionRef(null); return undefined; }
        if (activePanel !== 'digest' || !selectedSequenceId || selectedExactMolecularRevision) return undefined;
        const controller = new AbortController();
        void fetchCurrentRevisionRef(selectedSequenceId, controller.signal)
            .then((ref) => { if (!controller.signal.aborted) setCurrentRevisionRef(ref); })
            .catch(() => { if (!controller.signal.aborted) setCurrentRevisionRef(null); });
        return () => controller.abort();
    }, [activePanel, isDirty, selectedExactMolecularRevision, selectedSequenceId]);

    const selectedRestrictionIds = JSON.stringify(selectedEnzymes);
    const requestDiagnosticRestrictionAnalysis = useCallback(() => {
        runRestrictionAnalysis(JSON.parse(selectedRestrictionIds));
    }, [runRestrictionAnalysis, selectedRestrictionIds]);

    const restrictionConsumerVisible = (Boolean(restrictionSource) && cutsitesVisible) || (isMobileMolBio
        ? mobileSurface === 'digest'
        : studioDigestOpen || (!isToolPanelCollapsed && activePanel === 'digest'));

    useEffect(() => {
        if (!restrictionConsumerVisible) return;
        let cancelled = false;
        void queryClient.fetchQuery({
            queryKey: ['molbio-restriction-catalog'],
            queryFn: ({ signal }) => fetchRestrictionCatalogBrowse({ signal }),
            staleTime: 300_000,
        }).then((page) => {
            if (cancelled) return;
            restrictionCatalogRecordsRef.current = page.items;
            setRestrictionCatalog(page.catalog);
            setRestrictionCatalogRecords(page.items);
        }).catch((err) => {
            if (!cancelled) {
                setRestrictionAuthorityError(err instanceof Error ? err.message : 'Restriction catalog unavailable.');
                restrictionFullCatalogWaitRef.current?.resolve.forEach(finish => finish(undefined));
                restrictionFullCatalogWaitRef.current = null;
            }
        });
        return () => { cancelled = true; };
    }, [queryClient, restrictionConsumerVisible]);

    const readRestrictionDetails = useCallback((enzymeIds: string[]) => {
        if (!restrictionCatalog) return Promise.resolve([]);
        const ids = [...new Set(enzymeIds)].sort();
        return queryClient.fetchQuery({
            queryKey: ['molbio-restriction-details', restrictionCatalog.catalog_id, restrictionCatalog.catalog_sha256, ids],
            queryFn: ({ signal }) => fetchRestrictionCatalogDetails({
                enzymeIds: ids,
                catalog: { catalog_id: restrictionCatalog.catalog_id, expected_catalog_sha256: restrictionCatalog.catalog_sha256 },
                signal,
            }),
            staleTime: 300_000,
        });
    }, [queryClient, restrictionCatalog]);

    useEffect(() => {
        if (!restrictionConsumerVisible) return;
        let cancelled = false;
        void queryClient.fetchQuery({
            queryKey: ['molbio-restriction-product-release'],
            queryFn: async ({ signal }) => {
                const response = await fetch('/api/molbio/restriction/products?limit=1', { signal, credentials: 'same-origin' });
                if (!response.ok) throw new Error('Restriction product release unavailable.');
                return parseRestrictionProducts(await response.json()).product_release;
            },
            staleTime: 300_000,
        }).then((receipt) => {
            if (!cancelled) setRestrictionProductEvidence(receipt);
        }).catch(() => {
            if (!cancelled) setRestrictionProductEvidence(null);
        });
        return () => { cancelled = true; };
    }, [queryClient, restrictionConsumerVisible]);

    useEffect(() => {
        if (restrictionConsumerVisible) runRestrictionAnalysis(JSON.parse(selectedRestrictionIds));
    }, [restrictionConsumerVisible, runRestrictionAnalysis, selectedRestrictionIds]);

    return {
        selectedEnzymes, setSelectedEnzymes,
        groupSameSiteLabels, setGroupSameSiteLabels,
        restrictionCatalog, restrictionCatalogRecords, restrictionProductEvidence,
        restrictionAnalysis, restrictionAuthorityLoading, restrictionAuthorityError,
        restrictionDigest, restrictionDigestLoading, restrictionDigestError,
        runRestrictionAnalysis, requestFullRestrictionAnalysis, requestDiagnosticRestrictionAnalysis,
        runRestrictionDigest, handleRestrictionDigestSelection, readRestrictionDetails,
    };
}
