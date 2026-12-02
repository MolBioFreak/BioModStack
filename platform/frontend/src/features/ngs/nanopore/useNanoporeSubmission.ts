import { useEffect, useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';

import {
    issueMolBioNgsReceipt,
    prepareOntNgsJob,
    submitOntNgsJob,
    type OntNgsPreparedReview,
} from '../../../lib/api';
import { extractApiErrorMessage } from './helpers';
import { buildNanoporeSubmissionRequest, type NanoporeBuildRequestInput } from './submissionPayload';

interface UseNanoporeSubmissionParams {
    workflowId: string;
    buildRequestInput: NanoporeBuildRequestInput;
    selectedMolbioSequenceId: string;
    selectedMolbioRevisionId: string;
    approvedComparisonPanelId: string;
    comparisonPanelSelectable: boolean;
    molbioRevisionPairError: string | null;
    requiresReference: boolean;
    selectedManagedReferenceRevisionId: string;
    managedReferenceBlocker: string | null;
    exactDomainExperimentId: string | null;
    exactStateRevisionId: string | null;
    hasSelectedManagedReference: boolean;
    submissionBlockers: string[];
    contextHref: (path: string, extra?: Record<string, string | null | undefined>) => string;
    setError: (error: string | null) => void;
}

export function useNanoporeSubmission({
    workflowId,
    buildRequestInput,
    selectedMolbioSequenceId,
    selectedMolbioRevisionId,
    approvedComparisonPanelId,
    comparisonPanelSelectable,
    molbioRevisionPairError,
    requiresReference,
    selectedManagedReferenceRevisionId,
    managedReferenceBlocker,
    exactDomainExperimentId,
    exactStateRevisionId,
    hasSelectedManagedReference,
    submissionBlockers,
    contextHref,
    setError,
}: UseNanoporeSubmissionParams) {
    const navigate = useNavigate();
    const queryClient = useQueryClient();
    const buildRequest = (molbioNgsReceiptId = '', comparisonPanelReceiptId = '') =>
        buildNanoporeSubmissionRequest(buildRequestInput, molbioNgsReceiptId, comparisonPanelReceiptId);

    // One prepared request per scientific/placement/context generation. UI-only
    // disclosures and query refreshes do not invalidate retained snapshots.
    const requestSignature = JSON.stringify([
        workflowId,
        buildRequest(),
        selectedMolbioSequenceId,
        selectedMolbioRevisionId,
        approvedComparisonPanelId,
        exactDomainExperimentId,
        exactStateRevisionId,
        window.location.search,
    ]);
    const [generation, setGeneration] = useState(() => ({ signature: requestSignature, version: 0 }));
    let currentVersion = generation.version;
    if (generation.signature !== requestSignature) {
        currentVersion = generation.version + 1;
        setGeneration({ signature: requestSignature, version: currentVersion });
    }
    const requestKey = String(currentVersion);
    const currentRequestKey = useRef(requestKey);
    const retainedReview = useRef<{ key: string; prepared: OntNgsPreparedReview } | null>(null);
    const [review, setReview] = useState<{ key: string; prepared: OntNgsPreparedReview; finish: (approved: boolean) => void } | null>(null);

    useEffect(() => {
        currentRequestKey.current = requestKey;
        if (retainedReview.current?.key !== requestKey) retainedReview.current = null;
        if (review && review.key !== requestKey) { review.finish(false); setReview(null); }
    }, [requestKey, review]);
    useEffect(() => () => { currentRequestKey.current = ''; }, []);
    useEffect(() => () => { review?.finish(false); }, [review]);

    const submitMutation = useMutation({
        mutationFn: async (key: string) => {
            const search = window.location.search;
            const isCurrent = () => currentRequestKey.current === key && window.location.search === search;
            const reviewAndSubmit = async (prepared: OntNgsPreparedReview) => {
                if (!isCurrent()) return null;
                const approved = await new Promise<boolean>((finish) => setReview({ key, prepared, finish }));
                setReview((current) => current?.key === key ? null : current);
                if (!approved || !isCurrent()) return null;
                return submitOntNgsJob(prepared.workflow_id, {
                    ...prepared.request,
                    execution_plan_approval: prepared.preview.approval_digest,
                }, prepared.preview.request.launch_context_id ?? null);
            };
            if (retainedReview.current?.key === key) return reviewAndSubmit(retainedReview.current.prepared);
            let molbioNgsReceiptId = '';
            let comparisonPanelReceiptId = '';

            if (molbioRevisionPairError) {
                throw new Error(molbioRevisionPairError);
            }
            if (selectedMolbioSequenceId && selectedMolbioRevisionId) {
                const receiptResponse = await issueMolBioNgsReceipt(selectedMolbioSequenceId, { revision_id: selectedMolbioRevisionId });
                if (!isCurrent()) return null;
                molbioNgsReceiptId = receiptResponse.data.receipt_id.trim();
                if (!molbioNgsReceiptId) throw new Error('The immutable MolBio handoff did not return a receipt.');
                if (approvedComparisonPanelId && comparisonPanelSelectable) {
                    const panelResponse = await fetch(`/api/molbio/ngs-comparison-panels/${encodeURIComponent(approvedComparisonPanelId)}/receipts`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ expected_receipt_id: molbioNgsReceiptId }),
                    });
                    if (!panelResponse.ok) throw new Error('Unable to prepare the approved comparison-panel receipt.');
                    const panelReceipt = await panelResponse.json() as { receipt_id?: string };
                    comparisonPanelReceiptId = String(panelReceipt.receipt_id || '').trim();
                    if (!comparisonPanelReceiptId) throw new Error('The approved comparison panel did not return a receipt.');
                }
            } else if (requiresReference || selectedManagedReferenceRevisionId) {
                if (managedReferenceBlocker) throw new Error(managedReferenceBlocker);
                if (!exactDomainExperimentId || !exactStateRevisionId || !hasSelectedManagedReference) {
                    throw new Error('Exact Domain Experiment, state revision, and managed reference revision are required.');
                }
            }

            if (!isCurrent()) return null;
            const jobPayload = buildRequest(molbioNgsReceiptId, comparisonPanelReceiptId);
            if (!jobPayload.execution_target_id) return submitOntNgsJob(workflowId, jobPayload);
            const prepared = (await prepareOntNgsJob(workflowId, jobPayload)).data;
            if (!isCurrent()) return null;
            if (prepared.workflow_id !== workflowId || !/^[0-9a-f]{64}$/.test(prepared.preview.approval_digest)
                || prepared.request.execution_target_id !== jobPayload.execution_target_id
                || prepared.preview.request.execution_target_id !== jobPayload.execution_target_id) {
                throw new Error('Execution-plan preparation does not bind this workflow. Refresh and review again.');
            }
            retainedReview.current = { key, prepared };
            return reviewAndSubmit(prepared);
        },
        onSuccess: (response, key) => {
            if (!response || currentRequestKey.current !== key) return;
            retainedReview.current = null;
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            const submittedJobId = response.data?.id;
            if (submittedJobId) {
                navigate(contextHref('/ngs', { section: 'analyses', job_id: submittedJobId }));
                return;
            }
            navigate(contextHref('/ngs'));
        },
        onError: (err: unknown, key) => {
            if (currentRequestKey.current !== key) return;
            setError(extractApiErrorMessage(err));
        },
    });

    const submissionPending = submitMutation.isPending && submitMutation.variables === requestKey;
    const handleValidate = () => {
        setError(submissionBlockers.length > 0 ? submissionBlockers.join(' ') : null);
    };
    const handleSubmit = () => {
        if (submissionBlockers.length > 0) {
            setError(submissionBlockers.join(' '));
            return;
        }
        setError(null);
        currentRequestKey.current = requestKey;
        submitMutation.mutate(requestKey);
    };

    return {
        requestKey,
        review,
        submissionPending,
        handleValidate,
        handleSubmit,
    };
}
