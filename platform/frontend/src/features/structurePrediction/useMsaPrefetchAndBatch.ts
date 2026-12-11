import { useCallback, useEffect, useMemo, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import {
    AUTO_CHUNK_THRESHOLD,
    buildBatchChunkPlan,
    clampBatchChunkSize,
    DEFAULT_APO_CHUNK_SIZE,
    extractUniqueProteinSequences,
    getDefaultBatchChunkSize,
    parseBulkSequenceInput,
} from '../../lib/bulkBatchParser';
import type { ColabfoldMsaSettings, NeurosnapMsaSettings, SavedMsaProvider } from '../../lib/msaPolicy';
import {
    buildMsaPrefetchSettings,
    cancelMsaPrefetchOperation,
    getMsaPrefetchOperation,
    importA3mToMsaCache,
    inspectMsaPrefetch,
    isMsaPrefetchInspectResponse,
    isMsaPrefetchOperation,
    isMsaPrefetchTerminal,
    MSA_PREFETCH_POLL_INTERVAL_MS,
    resolveMsaPrefetchProvider,
    startMsaPrefetch,
    type MsaImportA3mResponse,
    type MsaPrefetchInspectResponse,
    type MsaPrefetchOperation,
} from '../../lib/msaPrefetchApi';
import type { VariantSequence } from '../../utils/mutationUtils';
import { variantsToFastaText } from './helpers';
import type { MsaPrefetchControlState, ProteinBatchTarget } from './types';

interface UseMsaPrefetchAndBatchInput {
    initialValues?: Record<string, UntypedApiValue>;
    initialMutagenesisVariants: VariantSequence[];
    complexMode: boolean;
    proteinBatchTargets: ProteinBatchTarget[];
    sequence: string;
    chemistryComponents: Array<{ id?: string | null; type?: string | null; sequence?: string | null }>;
    msaNeeded: boolean;
    showMsaOptions: boolean;
    msaProvider: SavedMsaProvider;
    colabfoldMsa: ColabfoldMsaSettings;
    neurosnapMsa: NeurosnapMsaSettings;
    colabfoldApiHost: string;
    colabfoldBatchSize: number;
}

export function useMsaPrefetchAndBatch({
    initialValues,
    initialMutagenesisVariants,
    complexMode,
    proteinBatchTargets,
    sequence,
    chemistryComponents,
    msaNeeded,
    showMsaOptions,
    msaProvider,
    colabfoldMsa,
    neurosnapMsa,
    colabfoldApiHost,
    colabfoldBatchSize,
}: UseMsaPrefetchAndBatchInput) {
    const queryClient = useQueryClient();

    const [sequenceBatchInput, setSequenceBatchInput] = useState(() => (
        initialValues?.sequence_batch_input || (initialMutagenesisVariants.length > 0 ? variantsToFastaText(initialMutagenesisVariants) : '')
    ));
    const [sequenceBatchPrefix, setSequenceBatchPrefix] = useState(
        initialValues?.sequence_batch_prefix || initialValues?.sequence_name || initialValues?.name || 'variant',
    );
    const [sequenceBatchComponentId, setSequenceBatchComponentId] = useState(initialValues?.sequence_batch_component_id || '');
    const [sequenceBatchAutoSplit, setSequenceBatchAutoSplit] = useState<boolean>(
        initialValues?.sequence_batch_auto_split !== undefined
            ? Boolean(initialValues.sequence_batch_auto_split)
            : true,
    );
    const [customBatchChunkSize, setCustomBatchChunkSize] = useState<number | null>(() => {
        const raw = initialValues?.sequence_batch_chunk_size;
        if (raw === undefined || raw === null || raw === '') return null;
        return clampBatchChunkSize(raw, DEFAULT_APO_CHUNK_SIZE);
    });

    const parsedBatch = useMemo(
        () => parseBulkSequenceInput(sequenceBatchInput, { prefix: sequenceBatchPrefix }),
        [sequenceBatchInput, sequenceBatchPrefix],
    );
    const batchEntriesPreview = parsedBatch.entries;
    const batchError = parsedBatch.error;
    const hasBatchEntries = batchEntriesPreview.length > 0;
    const resolvedSequenceBatchComponentId = sequenceBatchComponentId || proteinBatchTargets[0]?.id || '';
    const replacementError = hasBatchEntries && complexMode && proteinBatchTargets.filter((target) => target.id === resolvedSequenceBatchComponentId).length !== 1
        ? 'Select an existing, unambiguous protein component to replace.'
        : undefined;

    const handleApplyVariantsToBatch = useCallback((variants: VariantSequence[], mode: 'replace' | 'append') => {
        const fasta = variantsToFastaText(variants);
        if (!fasta) return;
        setSequenceBatchInput((prev: string) => (mode === 'replace' || !prev.trim() ? fasta : `${prev.trimEnd()}\n${fasta}`));
    }, []);

    const defaultBatchChunkSize = getDefaultBatchChunkSize(complexMode);
    const sequenceBatchChunkSize = customBatchChunkSize ?? defaultBatchChunkSize;
    const setSequenceBatchChunkSize = useCallback((nextSize: number) => {
        setCustomBatchChunkSize(clampBatchChunkSize(nextSize, defaultBatchChunkSize));
    }, [defaultBatchChunkSize]);

    const showBatchChunkingControls = batchEntriesPreview.length > AUTO_CHUNK_THRESHOLD;
    const batchChunkPlan = useMemo(
        () => buildBatchChunkPlan(batchEntriesPreview, sequenceBatchChunkSize),
        [batchEntriesPreview, sequenceBatchChunkSize],
    );
    const shouldAutoSplitBatch = showBatchChunkingControls && sequenceBatchAutoSplit && batchChunkPlan.chunkCount > 1;

    const uniqueMsaSequences = useMemo(
        () => extractUniqueProteinSequences({
            primarySequence: sequence,
            batchEntries: batchEntriesPreview,
            complexComponents: chemistryComponents,
            complexMode,
            batchComponentId: resolvedSequenceBatchComponentId,
        }),
        [sequence, batchEntriesPreview, chemistryComponents, complexMode, resolvedSequenceBatchComponentId],
    );
    const uniqueMsaSequencesKey = useMemo(() => JSON.stringify(uniqueMsaSequences), [uniqueMsaSequences]);
    const resolvedPrefetchProvider = resolveMsaPrefetchProvider(msaProvider);
    const prefetchEndpoint = resolvedPrefetchProvider === 'colabfold_api'
        ? (colabfoldApiHost.trim() || undefined)
        : undefined;
    const prefetchSettings = useMemo(
        () => buildMsaPrefetchSettings(resolvedPrefetchProvider, colabfoldMsa, neurosnapMsa),
        [resolvedPrefetchProvider, colabfoldMsa, neurosnapMsa],
    );
    const prefetchSettingsKey = useMemo(() => JSON.stringify(prefetchSettings), [prefetchSettings]);

    const [prefetchInspect, setPrefetchInspect] = useState<MsaPrefetchInspectResponse | null>(null);
    const [prefetchInspectLoading, setPrefetchInspectLoading] = useState(false);
    const [prefetchInspectError, setPrefetchInspectError] = useState<string | null>(null);
    const [prefetchInspectNonce, setPrefetchInspectNonce] = useState(0);
    const [prefetchOp, setPrefetchOp] = useState<MsaPrefetchOperation | null>(null);
    const [prefetchStarting, setPrefetchStarting] = useState(false);
    const [prefetchCancelling, setPrefetchCancelling] = useState(false);
    const [prefetchError, setPrefetchError] = useState<string | null>(null);
    const [importingA3m, setImportingA3m] = useState(false);
    const [importA3mResult, setImportA3mResult] = useState<MsaImportA3mResponse | null>(null);
    const [importA3mError, setImportA3mError] = useState<string | null>(null);

    useEffect(() => {
        setPrefetchOp((prev) => (prev && isMsaPrefetchTerminal(prev.status) ? null : prev));
    }, [uniqueMsaSequencesKey, resolvedPrefetchProvider, prefetchEndpoint]);

    const shouldInspectMsaPrefetch = msaNeeded
        && msaProvider !== 'local'
        && uniqueMsaSequences.length > 0
        && (showMsaOptions || hasBatchEntries);

    useEffect(() => {
        if (!shouldInspectMsaPrefetch) {
            setPrefetchInspect(null);
            setPrefetchInspectLoading(false);
            setPrefetchInspectError(null);
            return;
        }
        let active = true;
        const controller = new AbortController();
        setPrefetchInspectLoading(true);
        setPrefetchInspectError(null);
        const sequences = JSON.parse(uniqueMsaSequencesKey) as string[];
        const settings = JSON.parse(prefetchSettingsKey) as Record<string, unknown>;
        const timer = setTimeout(() => {
            inspectMsaPrefetch({
                sequences,
                provider: resolvedPrefetchProvider,
                settings,
                endpoint: prefetchEndpoint,
            }, controller.signal).then((data) => {
                if (!active) return;
                if (isMsaPrefetchInspectResponse(data)) {
                    setPrefetchInspect(data);
                    setPrefetchInspectError(null);
                } else {
                    setPrefetchInspect(null);
                    setPrefetchInspectError(null);
                }
            }).catch((error: unknown) => {
                if (!active || controller.signal.aborted) return;
                setPrefetchInspect(null);
                setPrefetchInspectError(error instanceof Error ? error.message : 'Cache inspection unavailable');
            }).finally(() => {
                if (active) setPrefetchInspectLoading(false);
            });
        }, 300);
        return () => {
            active = false;
            clearTimeout(timer);
            controller.abort();
        };
    }, [shouldInspectMsaPrefetch, uniqueMsaSequencesKey, resolvedPrefetchProvider, prefetchSettingsKey, prefetchEndpoint, prefetchInspectNonce]);

    const runningPrefetchOpId = prefetchOp?.status === 'running' ? prefetchOp.operation_id : null;
    useEffect(() => {
        if (!runningPrefetchOpId) return;
        let active = true;
        let inFlight = false;
        const poll = async () => {
            if (!active || inFlight) return;
            inFlight = true;
            try {
                const next = await getMsaPrefetchOperation(runningPrefetchOpId);
                if (!active || !isMsaPrefetchOperation(next)) return;
                setPrefetchOp(next);
                if (isMsaPrefetchTerminal(next.status)) {
                    setPrefetchInspectNonce((n) => n + 1);
                    void queryClient.invalidateQueries({ queryKey: ['msaPrefetchOperations'] });
                }
            } catch (error: unknown) {
                if (!active) return;
                setPrefetchError(error instanceof Error ? error.message : 'Failed to poll MSA prefetch status.');
            } finally {
                inFlight = false;
            }
        };
        const timer = setInterval(() => { void poll(); }, MSA_PREFETCH_POLL_INTERVAL_MS);
        return () => {
            active = false;
            clearInterval(timer);
        };
    }, [runningPrefetchOpId, queryClient]);

    const handleStartMsaPrefetch = useCallback(async () => {
        if (uniqueMsaSequences.length === 0 || msaProvider === 'local') return;
        setPrefetchStarting(true);
        setPrefetchError(null);
        try {
            const op = await startMsaPrefetch({
                sequences: uniqueMsaSequences,
                provider: resolvedPrefetchProvider,
                settings: prefetchSettings,
                endpoint: prefetchEndpoint,
                ...(resolvedPrefetchProvider === 'colabfold_api' ? { batch_size: colabfoldBatchSize } : {}),
            });
            setPrefetchOp(op);
            if (isMsaPrefetchTerminal(op.status)) {
                setPrefetchInspectNonce((n) => n + 1);
            }
            void queryClient.invalidateQueries({ queryKey: ['msaPrefetchOperations'] });
        } catch (error: unknown) {
            setPrefetchError(error instanceof Error ? error.message : 'Failed to start MSA prefetch.');
        } finally {
            setPrefetchStarting(false);
        }
    }, [uniqueMsaSequences, msaProvider, resolvedPrefetchProvider, prefetchSettings, prefetchEndpoint, colabfoldBatchSize, queryClient]);

    const handleCancelMsaPrefetch = useCallback(async () => {
        if (!prefetchOp || prefetchOp.status !== 'running') return;
        setPrefetchCancelling(true);
        setPrefetchError(null);
        try {
            const result = await cancelMsaPrefetchOperation(prefetchOp.operation_id);
            if (result?.operation && isMsaPrefetchOperation(result.operation)) {
                setPrefetchOp(result.operation);
            } else {
                setPrefetchOp((prev) => (prev ? { ...prev, status: 'cancelled' } : null));
            }
            setPrefetchInspectNonce((n) => n + 1);
            void queryClient.invalidateQueries({ queryKey: ['msaPrefetchOperations'] });
        } catch (error: unknown) {
            setPrefetchError(error instanceof Error ? error.message : 'Failed to cancel MSA prefetch.');
        } finally {
            setPrefetchCancelling(false);
        }
    }, [prefetchOp, queryClient]);

    const handleImportA3mFiles = useCallback(async (files: FileList | File[]) => {
        const list = Array.from(files);
        if (list.length === 0) return;
        if (msaProvider === 'local') {
            setImportA3mError('Select ColabFold API or Neurosnap API before importing .a3m files.');
            return;
        }
        setImportingA3m(true);
        setImportA3mError(null);
        setImportA3mResult(null);
        try {
            const entries = await Promise.all(
                list.map(async (file) => ({
                    a3m_text: await file.text(),
                    source_name: file.name,
                })),
            );
            const result = await importA3mToMsaCache({
                provider: resolvedPrefetchProvider,
                settings: prefetchSettings,
                endpoint: prefetchEndpoint,
                entries,
            });
            setImportA3mResult(result);
            setPrefetchInspectNonce((n) => n + 1);
        } catch (error: unknown) {
            setImportA3mError(error instanceof Error ? error.message : 'Failed to import .a3m files into cache.');
        } finally {
            setImportingA3m(false);
        }
    }, [msaProvider, resolvedPrefetchProvider, prefetchSettings, prefetchEndpoint]);

    const msaPrefetch: MsaPrefetchControlState = useMemo(() => ({
        uniqueSequenceCount: uniqueMsaSequences.length,
        inspect: prefetchInspect,
        inspectLoading: prefetchInspectLoading,
        inspectError: prefetchInspectError,
        operation: prefetchOp,
        starting: prefetchStarting,
        cancelling: prefetchCancelling,
        error: prefetchError,
        importingA3m,
        importA3mResult,
        importA3mError,
        onStartPrefetch: () => { void handleStartMsaPrefetch(); },
        onCancelPrefetch: () => { void handleCancelMsaPrefetch(); },
        onImportA3mFiles: (files) => { void handleImportA3mFiles(files); },
    }), [
        uniqueMsaSequences.length,
        prefetchInspect,
        prefetchInspectLoading,
        prefetchInspectError,
        prefetchOp,
        prefetchStarting,
        prefetchCancelling,
        prefetchError,
        importingA3m,
        importA3mResult,
        importA3mError,
        handleStartMsaPrefetch,
        handleCancelMsaPrefetch,
        handleImportA3mFiles,
    ]);

    return {
        sequenceBatchInput,
        setSequenceBatchInput,
        sequenceBatchPrefix,
        setSequenceBatchPrefix,
        sequenceBatchComponentId,
        setSequenceBatchComponentId,
        resolvedSequenceBatchComponentId,
        batchEntriesPreview,
        batchError,
        hasBatchEntries,
        replacementError,
        handleApplyVariantsToBatch,
        batchFormat: parsedBatch.format,
        batchChainCount: parsedBatch.chainCount,
        batchUniqueMonomerCount: parsedBatch.uniqueSequences.length,
        showBatchChunkingControls,
        sequenceBatchAutoSplit,
        setSequenceBatchAutoSplit,
        sequenceBatchChunkSize,
        setSequenceBatchChunkSize,
        batchChunkPlan,
        shouldAutoSplitBatch,
        msaPrefetch,
    };
}
