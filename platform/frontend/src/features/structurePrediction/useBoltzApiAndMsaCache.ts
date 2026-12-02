import { useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
    api,
    estimateBoltzApiJob,
    fetchBoltzApiProviderStatus,
    submitBoltzApiJob,
    type BoltzApiEstimateResponse,
    type BoltzApiProviderStatus,
} from '../../lib/api';
import type { LigandEntry } from '../../components/LigandSelector';
import { buildBoltzApiStructureRequest, type StructurePredictionMode } from '../../components/structurePredictionUiState.js';
import type { MsaCacheResult } from './types';

interface UseBoltzApiAndMsaCacheInput {
    isBoltzApi: boolean;
    msaNeeded: boolean;
    workflowRequest: { model_id: string; params: Record<string, UntypedApiValue> } | null;
    jobName: string;
    sequence: string;
    primaryChainId: string;
    ligands: LigandEntry[];
    sequenceBatchInput: string;
    boltzNumSamples: number;
    boltzUseMsa: boolean;
    predictionMode: StructurePredictionMode;
    navigateAfterSubmission: (jobResponse: unknown) => Promise<void>;
    setLaunchError: (error: string | null) => void;
}

export function useBoltzApiAndMsaCache({
    isBoltzApi,
    msaNeeded,
    workflowRequest,
    jobName,
    sequence,
    primaryChainId,
    ligands,
    sequenceBatchInput,
    boltzNumSamples,
    boltzUseMsa,
    predictionMode,
    navigateAfterSubmission,
    setLaunchError,
}: UseBoltzApiAndMsaCacheInput) {
    const queryClient = useQueryClient();
    const [msaCacheResult, setMsaCacheResult] = useState<MsaCacheResult | null>(null);
    const [boltzApiStatus, setBoltzApiStatus] = useState<BoltzApiProviderStatus | null>(null);
    const [boltzApiEstimate, setBoltzApiEstimate] = useState<BoltzApiEstimateResponse | null>(null);
    const [boltzApiEstimateApproved, setBoltzApiEstimateApproved] = useState(false);
    const [boltzApiEstimateError, setBoltzApiEstimateError] = useState<string | null>(null);
    const [boltzApiEstimating, setBoltzApiEstimating] = useState(false);
    const [boltzApiClientRequestId, setBoltzApiClientRequestId] = useState(() => crypto.randomUUID());

    const boltzApiSubmitMutation = useMutation({
        mutationFn: submitBoltzApiJob,
        onSuccess: async (response) => {
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            await navigateAfterSubmission(response.data);
        },
        onError: (error: UntypedApiValue) => {
            const detail = error?.response?.data?.detail;
            setBoltzApiEstimateError(detail?.message || error?.message || 'Boltz API job could not be queued.');
        },
    });

    useEffect(() => {
        if (!isBoltzApi) return;
        let cancelled = false;
        fetchBoltzApiProviderStatus().then(({ data }) => { if (!cancelled) setBoltzApiStatus(data); }).catch(() => {
            if (!cancelled) { setBoltzApiStatus(null); setBoltzApiEstimateError('Boltz API provider status could not be loaded.'); }
        });
        return () => { cancelled = true; };
    }, [isBoltzApi]);

    useEffect(() => {
        setBoltzApiEstimate(null);
        setBoltzApiEstimateApproved(false);
        setBoltzApiEstimateError(null);
        setBoltzApiClientRequestId(crypto.randomUUID());
    }, [sequence, primaryChainId, ligands, sequenceBatchInput, boltzNumSamples, boltzUseMsa, predictionMode, isBoltzApi]);

    const msaCacheKey = JSON.stringify(msaNeeded && workflowRequest ? { model_id: workflowRequest.model_id, params: workflowRequest.params } : null);
    const msaCacheLoading = Boolean(msaNeeded && workflowRequest && msaCacheResult?.key !== msaCacheKey);
    const msaCacheError = msaCacheResult?.key === msaCacheKey ? msaCacheResult.error : null;
    const msaCacheReady = msaCacheResult?.key === msaCacheKey && msaCacheResult.state === 'ready';
    const msaCacheSummary = msaCacheLoading
        ? 'Cache: checking native request...'
        : msaCacheError
            ? 'Cache: unavailable'
            : msaCacheReady
                ? 'Cache: native request ready'
                : `Cache: ${msaCacheResult?.key === msaCacheKey ? msaCacheResult.state : 'unresolved'}`;

    useEffect(() => {
        if (!msaNeeded || msaCacheKey === 'null') return;
        let active = true;
        const payload = JSON.parse(msaCacheKey) as { model_id: string; params: Record<string, UntypedApiValue> };
        const timer = setTimeout(() => {
            api.post('/api/msa/provider-cache/inspect', payload).then(({ data }) => {
                if (active) setMsaCacheResult({ key: msaCacheKey, state: data.state, error: null });
            }).catch((err: UntypedApiValue) => {
                if (active) setMsaCacheResult({ key: msaCacheKey, state: 'unresolved', error: err?.response?.data?.detail || err?.message || 'Cache inspection failed' });
            });
        }, 300);
        return () => { active = false; clearTimeout(timer); };
    }, [msaCacheKey, msaNeeded]);

    const handleBoltzApiSubmit = async (submission: { remotePrimaryChainId: string; remoteComponents: UntypedApiValue[] }, hasBatchEntries: boolean) => {
        if (hasBatchEntries) {
            setLaunchError('Boltz API submission currently queues one remote prediction per launch. Remove the sequence batch first.');
            return;
        }
        const request = buildBoltzApiStructureRequest({
            name: jobName, clientRequestId: boltzApiClientRequestId, sequence: sequence.trim(),
            primaryChainId: submission.remotePrimaryChainId, complexComponents: submission.remoteComponents,
            numSamples: boltzNumSamples, useMsa: boltzUseMsa,
        });
        if (!boltzApiEstimate) {
            setBoltzApiEstimating(true); setBoltzApiEstimateError(null);
            try {
                const { data } = await estimateBoltzApiJob(request);
                setBoltzApiEstimate(data); setBoltzApiEstimateApproved(false);
            } catch (error: UntypedApiValue) {
                const detail = error?.response?.data?.detail;
                setBoltzApiEstimateError(detail?.message || error?.message || 'Boltz API cost estimate failed.');
            } finally { setBoltzApiEstimating(false); }
            return;
        }
        if (!boltzApiEstimateApproved) {
            setLaunchError('Review and approve the current Boltz API cost estimate before queueing the remote job.');
            return;
        }
        boltzApiSubmitMutation.mutate({ ...request, approved_estimate_fingerprint: boltzApiEstimate.estimate_fingerprint });
    };

    return {
        boltzApiStatus, boltzApiEstimate, boltzApiEstimateApproved, setBoltzApiEstimateApproved,
        boltzApiEstimateError, boltzApiEstimating, boltzApiSubmitMutation, handleBoltzApiSubmit,
        msaCacheLoading, msaCacheError, msaCacheReady, msaCacheSummary,
    };
}
