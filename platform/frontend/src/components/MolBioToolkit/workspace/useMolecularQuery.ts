import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation } from 'react-router-dom';
import type { MolecularRevision } from '../../../lib/api';
import { useGlobalExperimentContext } from '../../experiments/GlobalExperimentContext';
import type { ActivePanel, SavedAlignmentDetail } from '../types';
import { resolveMolecularOpenRequest, type MolecularOpenRequest } from '../utils/molecularWorkspaceState';
import type { WorkspaceTab } from './workspaceHelpers';

export function useMolecularQuery() {
    const location = useLocation();
    const {
        workspaces,
        workspaceId,
        globalExperimentId,
        domainExperimentId,
        stateRevisionId,
        updateQueryParams,
        contextHref,
    } = useGlobalExperimentContext();

    const queryParams = useMemo(() => new URLSearchParams(location.search), [location.search]);
    const requestedCanonicalMolecularSequenceId = queryParams.get('molbio_sequence_id')?.trim() || null;
    const requestedCanonicalMolecularRevisionId = queryParams.get('molbio_revision_id')?.trim() || null;
    const requestedLegacyMolecularSequenceId = queryParams.get('sequence_id')?.trim() || null;
    const requestedLegacyMolecularRevisionId = queryParams.get('revision_id')?.trim() || null;

    const molecularOpenRequest = useMemo(() => resolveMolecularOpenRequest(queryParams), [queryParams]);
    const molecularOpenRequestKey = useMemo(() => JSON.stringify(molecularOpenRequest), [molecularOpenRequest]);
    const [approvedMolecularOpenRequestKey, setApprovedMolecularOpenRequestKey] = useState<string | null>(null);
    // Local tab changes update the URL asynchronously. Until it catches up, the
    // previous URL must not be treated as a new external open request.
    const localMolecularNavigationRef = useRef<string | null>(null);

    const molecularOpenRequestApproved = approvedMolecularOpenRequestKey === molecularOpenRequestKey;
    const requestedMolecularSequenceId = molecularOpenRequest.kind === 'current' || molecularOpenRequest.kind === 'exact'
        ? molecularOpenRequest.sequenceId
        : null;
    const requestedMolecularRevisionId = molecularOpenRequest.kind === 'exact'
        ? molecularOpenRequest.revisionId
        : null;
    const requestedPcrExperimentId = queryParams.get('pcr_experiment_id')?.trim() || null;
    const requestedPcrRevisionId = queryParams.get('pcr_revision_id')?.trim() || null;
    const hasPcrRevisionQuery = requestedPcrExperimentId !== null || requestedPcrRevisionId !== null;
    const hasExactMolecularPair = molecularOpenRequest.kind === 'exact';
    const hasIncompleteMolecularPair = molecularOpenRequest.kind === 'invalid';

    const [exactMolecularRevision, setExactMolecularRevision] = useState<MolecularRevision | null>(null);
    const [exactMolecularLoading, setExactMolecularLoading] = useState(false);
    const [exactMolecularError, setExactMolecularError] = useState<string | null>(null);

    const deepLinkSequenceId = requestedLegacyMolecularSequenceId;
    const deepLinkRevisionId = requestedLegacyMolecularRevisionId;
    const deepLinkOperationId = queryParams.get('molbio_operation_id')?.trim() || queryParams.get('operation_id')?.trim() || null;
    const deepLinkReceiptId = queryParams.get('receipt_id')?.trim() || null;
    const requestedPanelParam = (queryParams.get('panel') || '').trim().toLowerCase();
    const requestedInitialPanel: ActivePanel | null = requestedPanelParam === 'alignment' || requestedPanelParam === 'align'
        ? 'align'
        : null;
    const [goldenGateLinkedOperation, setGoldenGateLinkedOperation] = useState<string | null>(null);
    const [showLinkedGoldenGate, setShowLinkedGoldenGate] = useState(false);
    const [deepLinkOperationState, setDeepLinkOperationState] = useState<'loading' | 'loaded' | 'unavailable' | null>(null);
    const [savedAlignmentRecord, setSavedAlignmentRecord] = useState<SavedAlignmentDetail | null>(null);
    const clearSavedAlignmentRecord = useCallback(() => setSavedAlignmentRecord(null), []);

    const urlProjectId = queryParams.get('project_id')?.trim() || queryParams.get('workspace_id')?.trim() || workspaceId || null;
    const activeShelfProjectId = urlProjectId;
    const shelfSourceValue = activeShelfProjectId
        ? `project:${activeShelfProjectId}`
        : (queryParams.get('shelf') === 'all' ? 'all' : 'unassigned');
    const hasExactPinnedFourTuple = Boolean(
        workspaceId && globalExperimentId && domainExperimentId && stateRevisionId && activeShelfProjectId === workspaceId,
    );
    const projectShelfScope = JSON.stringify([activeShelfProjectId, globalExperimentId, domainExperimentId, stateRevisionId]);
    const showAllConstructs = !activeShelfProjectId;
    const libraryScope = JSON.stringify([projectShelfScope, shelfSourceValue]);
    const shelfProjectOptions = useMemo(() => {
        const items = (workspaces ?? []).map(p => ({ id: p.id, name: p.name }));
        if (activeShelfProjectId && !items.some((item) => item.id === activeShelfProjectId)) {
            return [{ id: activeShelfProjectId, name: activeShelfProjectId }, ...items];
        }
        return items;
    }, [activeShelfProjectId, workspaces]);

    const [showInputModal, setShowInputModal] = useState(false);
    useEffect(() => {
        if (queryParams.get('action') !== 'add-plasmid') return;
        setShowInputModal(true);
        updateQueryParams({ action: null }, { replace: true });
    }, [queryParams, updateQueryParams]);

    useEffect(() => {
        if (localMolecularNavigationRef.current === molecularOpenRequestKey) {
            localMolecularNavigationRef.current = null;
        }
    }, [molecularOpenRequestKey]);

    const approveMolecularOpenRequest = useCallback((request: MolecularOpenRequest) => {
        setApprovedMolecularOpenRequestKey(JSON.stringify(request));
    }, []);

    const markLocalMolecularNavigation = useCallback((nextRequestKey: string | null) => {
        localMolecularNavigationRef.current = nextRequestKey;
    }, []);

    const hasPendingLocalNavigation = useCallback(() => Boolean(localMolecularNavigationRef.current), []);

    const setMolecularQueryForWorkspace = useCallback((workspace: WorkspaceTab | null) => {
        const nextRequestKey = JSON.stringify(workspace?.exactMolecularRevision
            ? {
                kind: 'exact',
                sequenceId: workspace.exactMolecularRevision.sequence_id,
                revisionId: workspace.exactMolecularRevision.revision_id,
            }
            : workspace?.sequenceId
                ? { kind: 'current', sequenceId: workspace.sequenceId }
                : { kind: 'none' });
        localMolecularNavigationRef.current = nextRequestKey === molecularOpenRequestKey ? null : nextRequestKey;
        if (workspace?.exactMolecularRevision) {
            approveMolecularOpenRequest({
                kind: 'exact',
                sequenceId: workspace.exactMolecularRevision.sequence_id,
                revisionId: workspace.exactMolecularRevision.revision_id,
            });
            updateQueryParams({
                molbio_sequence_id: workspace.exactMolecularRevision.sequence_id,
                molbio_revision_id: workspace.exactMolecularRevision.revision_id,
            });
            return;
        }
        if (workspace?.sequenceId) {
            approveMolecularOpenRequest({ kind: 'current', sequenceId: workspace.sequenceId });
            updateQueryParams({
                molbio_sequence_id: workspace.sequenceId,
                molbio_revision_id: null,
            });
            return;
        }
        approveMolecularOpenRequest({ kind: 'none' });
        updateQueryParams({ molbio_sequence_id: null, molbio_revision_id: null });
    }, [approveMolecularOpenRequest, molecularOpenRequestKey, updateQueryParams]);

    return {
        location, workspaces, workspaceId, globalExperimentId, domainExperimentId, stateRevisionId,
        updateQueryParams, contextHref, queryParams,
        requestedCanonicalMolecularSequenceId, requestedCanonicalMolecularRevisionId,
        requestedLegacyMolecularSequenceId, requestedLegacyMolecularRevisionId,
        molecularOpenRequest, molecularOpenRequestKey, setApprovedMolecularOpenRequestKey,
        molecularOpenRequestApproved, requestedMolecularSequenceId, requestedMolecularRevisionId,
        hasPcrRevisionQuery, hasExactMolecularPair, hasIncompleteMolecularPair,
        exactMolecularRevision, setExactMolecularRevision, exactMolecularLoading, setExactMolecularLoading,
        exactMolecularError, setExactMolecularError,
        deepLinkSequenceId, deepLinkRevisionId, deepLinkOperationId, deepLinkReceiptId,
        requestedInitialPanel,
        goldenGateLinkedOperation, setGoldenGateLinkedOperation, showLinkedGoldenGate, setShowLinkedGoldenGate,
        deepLinkOperationState, setDeepLinkOperationState,
        savedAlignmentRecord, setSavedAlignmentRecord, clearSavedAlignmentRecord,
        urlProjectId, activeShelfProjectId, shelfSourceValue, hasExactPinnedFourTuple,
        showAllConstructs, libraryScope, shelfProjectOptions,
        showInputModal, setShowInputModal,
        approveMolecularOpenRequest, markLocalMolecularNavigation, hasPendingLocalNavigation,
        setMolecularQueryForWorkspace,
    };
}
