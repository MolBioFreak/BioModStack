import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { exportMolBioBranch, fetchMolecularRevision, fetchSavedMolBioAlignment } from '../../../lib/api';
import { MOLECULAR_MEMBER_ADAPTER } from '../../../lib/molecularProjectMembership';
import { molecularAlignmentHref } from '../../alignments/MolecularAlignmentSources';
import type { ProjectAttachmentSource } from '../../project-manager/ProjectAttachmentDialog';
import type { ActivePanel, NucleotideSequenceListItem, SequenceData } from '../types';
import { downloadBranchBundle } from '../utils/branchTransfer';
import {
    activateMobileMolBioSequence,
    resolveMolBioMobileSequenceIntent,
    type MolBioMobileSequenceIntent,
    type MolBioMobileSurface,
} from '../utils/mobileLayout';
import {
    MOLECULAR_WORKSPACE_STORAGE_KEY,
    molecularWorkspaceId,
    serializeMolecularWorkspaceIdentity,
    useMolecularWorkspaceRestoreEffect,
    type PersistedMolecularWorkspace,
} from '../utils/molecularWorkspaceState';
import type { useMolecularQuery } from './useMolecularQuery';
import type { useSequenceShelfAndPersistence } from './useSequenceShelfAndPersistence';
import type { useWorkspaceTabs } from './useWorkspaceTabs';
import {
    assertExactMolecularRevisionIdentity,
    sequenceDataFromMolecularRevision,
    sourceDisplayStrandForSequenceData,
    type MolecularWorkspaceRestorePayload,
    type ViewMode,
    type WorkspaceTab,
} from './workspaceHelpers';
import { findCurrentRevisionSummary, loadPersistedMolecularWorkspaces } from './workspaceImportExport';

export function useMolecularDeepLinksAndRestore(
    query: ReturnType<typeof useMolecularQuery>,
    tabs: ReturnType<typeof useWorkspaceTabs>,
    shelf: ReturnType<typeof useSequenceShelfAndPersistence>,
    onMobileSequenceActivated: (surface: MolBioMobileSurface) => void,
) {
    const navigate = useNavigate();
    const [alignmentBusy, setAlignmentBusy] = useState(false);
    const [alignmentError, setAlignmentError] = useState('');
    const alignmentTransferGenerationRef = useRef(0);
    const [projectAttachmentSource, setProjectAttachmentSource] = useState<ProjectAttachmentSource | null>(null);
    const [projectAttachmentError, setProjectAttachmentError] = useState<string | null>(null);
    const projectAttachmentRequestRef = useRef(0);
    const [projectExportHref, setProjectExportHref] = useState<string | null>(null);
    const openedDeepLinkRef = useRef<string | null>(null);
    const browserLeaveApprovedRef = useRef(false);
    const mobileSequenceIntentRef = useRef<MolBioMobileSequenceIntent | null>(null);
    const pendingMobileDemoRef = useRef<SequenceData | null>(null);
    const [pendingMobileDemoVersion, setPendingMobileDemoVersion] = useState(0);

    const {
        workspaceId, globalExperimentId, domainExperimentId, updateQueryParams,
        hasExactMolecularPair, molecularOpenRequest, molecularOpenRequestKey, molecularOpenRequestApproved,
        setApprovedMolecularOpenRequestKey, hasPendingLocalNavigation,
        requestedMolecularSequenceId, requestedMolecularRevisionId,
        requestedCanonicalMolecularSequenceId, requestedCanonicalMolecularRevisionId,
        requestedLegacyMolecularSequenceId, requestedLegacyMolecularRevisionId,
        deepLinkSequenceId, deepLinkRevisionId, deepLinkOperationId, requestedInitialPanel,
        setExactMolecularRevision, setExactMolecularLoading, setExactMolecularError,
        setGoldenGateLinkedOperation, setDeepLinkOperationState,
        savedAlignmentRecord, setSavedAlignmentRecord, clearSavedAlignmentRecord,
    } = query;
    const {
        workspaceTabs, setWorkspaceTabs, activeWorkspaceId, setActiveWorkspaceId,
        selectedSequenceId, setSelectedSequenceId, isDirty, setIsDirty,
        activePanel, setActivePanel, activeDisplayStrand, setActiveDisplayStrand,
        workspaceViewModes, setWorkspaceViewModes, hydrate, sequenceData, historyState,
        selectedExactMolecularRevision, workspaceRestoreComplete, setWorkspaceRestoreComplete,
        setWorkspaceRestoreNotice, beginSequenceLoad, openExactMolecularWorkspace,
        discardActiveWorkspace, requestWorkspaceTransition,
    } = tabs;
    const { invalidateGetSequence, loadSequence, loadDemo } = shelf;
    const loadSequenceRef = useRef(loadSequence);
    loadSequenceRef.current = loadSequence;

    useEffect(() => {
        setAlignmentBusy(false);
        setAlignmentError('');
        const ref = alignmentTransferGenerationRef;
        return () => { ref.current += 1; };
    }, [workspaceId, globalExperimentId, domainExperimentId]);

    useEffect(() => {
        projectAttachmentRequestRef.current += 1;
        setProjectAttachmentSource(null);
        setProjectAttachmentError(null);
    }, [selectedSequenceId, selectedExactMolecularRevision?.revision_id, isDirty]);

    // Exact immutable molecular revision fetch
    useEffect(() => {
        if (!workspaceRestoreComplete || !molecularOpenRequestApproved) return;
        if (!hasExactMolecularPair || !requestedMolecularSequenceId || !requestedMolecularRevisionId) {
            setExactMolecularRevision(null);
            setExactMolecularLoading(false);
            setExactMolecularError(null);
            return;
        }
        const mobileIntentResolution = resolveMolBioMobileSequenceIntent(
            mobileSequenceIntentRef.current, requestedMolecularSequenceId, requestedMolecularRevisionId,
        );
        if (!mobileIntentResolution.allow) return;
        if (mobileIntentResolution.clearIntent) {
            mobileSequenceIntentRef.current = null;
            beginSequenceLoad();
            invalidateGetSequence();
        }
        let cancelled = false;
        setExactMolecularRevision(null);
        setExactMolecularLoading(true);
        setExactMolecularError(null);
        void fetchMolecularRevision(requestedMolecularSequenceId, requestedMolecularRevisionId)
            .then((revision) => {
                assertExactMolecularRevisionIdentity(revision, requestedMolecularSequenceId, requestedMolecularRevisionId);
                const nextSequence = sequenceDataFromMolecularRevision(revision);
                if (cancelled) return;
                setExactMolecularRevision(revision);
                openExactMolecularWorkspace(revision, nextSequence);
            })
            .catch((revisionError) => {
                if (!cancelled) setExactMolecularError(revisionError instanceof Error ? revisionError.message : String(revisionError));
            })
            .finally(() => { if (!cancelled) setExactMolecularLoading(false); });
        return () => { cancelled = true; };
    }, [beginSequenceLoad, hasExactMolecularPair, invalidateGetSequence, molecularOpenRequestApproved, openExactMolecularWorkspace, requestedMolecularRevisionId, requestedMolecularSequenceId, setExactMolecularError, setExactMolecularLoading, setExactMolecularRevision, workspaceRestoreComplete]);

    // Current requested molecular sequence load
    useEffect(() => {
        if (!workspaceRestoreComplete || !molecularOpenRequestApproved) return;
        if (!requestedMolecularSequenceId || requestedMolecularRevisionId) return;
        const mobileIntentResolution = resolveMolBioMobileSequenceIntent(
            mobileSequenceIntentRef.current, requestedMolecularSequenceId, requestedMolecularRevisionId,
        );
        if (!mobileIntentResolution.allow) return;
        if (mobileIntentResolution.clearIntent) mobileSequenceIntentRef.current = null;
        const currentTab = workspaceTabs.find((tab) => tab.id === activeWorkspaceId);
        if (selectedSequenceId === requestedMolecularSequenceId && currentTab && !currentTab.exactMolecularRevision) return;
        void loadSequence(requestedMolecularSequenceId);
    }, [activeWorkspaceId, loadSequence, molecularOpenRequestApproved, requestedMolecularRevisionId, requestedMolecularSequenceId, selectedSequenceId, workspaceRestoreComplete, workspaceTabs]);

    // Honor ?panel=alignment / ?panel=align deep-links automatically
    useEffect(() => {
        if (!workspaceRestoreComplete || !requestedInitialPanel) return;
        setActivePanel(requestedInitialPanel);
    }, [requestedInitialPanel, setActivePanel, workspaceRestoreComplete]);

    // Legacy sequence_id / revision_id deep-link (unified onto read-only exact opener)
    useEffect(() => {
        if (!workspaceRestoreComplete || !deepLinkSequenceId) return;
        const identity = `${deepLinkSequenceId}:${deepLinkRevisionId ?? 'current'}`;
        if (openedDeepLinkRef.current === identity) return;
        openedDeepLinkRef.current = identity;
        const controller = new AbortController();
        void (async () => {
            try {
                if (!deepLinkRevisionId) {
                    const loaded = await loadSequenceRef.current(deepLinkSequenceId);
                    if (!loaded && !controller.signal.aborted && openedDeepLinkRef.current === identity) {
                        openedDeepLinkRef.current = null;
                    }
                    return;
                }
                setExactMolecularRevision(null);
                setExactMolecularLoading(true);
                setExactMolecularError(null);
                const revision = await fetchMolecularRevision(deepLinkSequenceId, deepLinkRevisionId);
                if (controller.signal.aborted) return;
                assertExactMolecularRevisionIdentity(revision, deepLinkSequenceId, deepLinkRevisionId);
                const nextSequence = sequenceDataFromMolecularRevision(revision);
                setExactMolecularRevision(revision);
                openExactMolecularWorkspace(revision, nextSequence);
            } catch (err) {
                if (!controller.signal.aborted) {
                    console.error('Failed to reopen exact molecular record:', err);
                    if (deepLinkRevisionId) {
                        setExactMolecularError(err instanceof Error ? err.message : String(err));
                    }
                    if (openedDeepLinkRef.current === identity) {
                        openedDeepLinkRef.current = null;
                    }
                }
            } finally {
                if (!controller.signal.aborted && deepLinkRevisionId) {
                    setExactMolecularLoading(false);
                }
            }
        })();
        return () => {
            controller.abort();
            if (openedDeepLinkRef.current === identity) {
                openedDeepLinkRef.current = null;
            }
        };
    }, [
        deepLinkRevisionId,
        deepLinkSequenceId,
        openExactMolecularWorkspace,
        setExactMolecularError,
        setExactMolecularLoading,
        setExactMolecularRevision,
        workspaceRestoreComplete,
    ]);

    // Operation deep-link
    useEffect(() => {
        if (!deepLinkOperationId) {
            setDeepLinkOperationState(null);
            setSavedAlignmentRecord(null);
            return;
        }
        const controller = new AbortController();
        setGoldenGateLinkedOperation(null);
        setSavedAlignmentRecord(null);
        setDeepLinkOperationState('loading');
        void fetch(`/api/molbio/operations/${encodeURIComponent(deepLinkOperationId)}`, { signal: controller.signal })
            .then(async (response) => {
                if (!response.ok) throw new Error('operation unavailable');
                const detail = await response.json() as {
                    operation_type?: string;
                    operation_kind?: string;
                    operation_id?: string;
                    inputs?: Array<{ revision_id?: string }>;
                    outputs?: Array<{ revision_id?: string; document_id?: string; role?: string }>;
                };
                const linkedRevisionIds = [...(detail.inputs ?? []), ...(detail.outputs ?? [])].map((item) => item.revision_id).filter(Boolean);
                if (detail.operation_id !== deepLinkOperationId || (deepLinkRevisionId && !linkedRevisionIds.includes(deepLinkRevisionId))) {
                    throw new Error('operation identity mismatch');
                }
                if (controller.signal.aborted) return;
                setDeepLinkOperationState('loaded');
                const opType = detail.operation_type ?? detail.operation_kind;
                if (opType === 'golden_gate_design') {
                    setGoldenGateLinkedOperation(deepLinkOperationId);
                } else if (opType === 'alignment') {
                    const savedResp = await fetchSavedMolBioAlignment(deepLinkOperationId, controller.signal);
                    if (controller.signal.aborted) return;
                    setSavedAlignmentRecord(savedResp.data);
                    setActivePanel('align');
                    if (
                        !requestedCanonicalMolecularSequenceId
                        && !deepLinkSequenceId
                        && savedResp.data.reference_sequence_id
                        && savedResp.data.reference_revision_id
                    ) {
                        updateQueryParams(
                            {
                                molbio_sequence_id: savedResp.data.reference_sequence_id,
                                molbio_revision_id: savedResp.data.reference_revision_id,
                            },
                            { replace: true },
                        );
                    }
                    return;
                }
                if (!controller.signal.aborted && !requestedCanonicalMolecularSequenceId && !deepLinkSequenceId) {
                    const outputs = detail.outputs ?? [];
                    const target = outputs.find((item) => item.role === 'product' && item.document_id && item.revision_id)
                        ?? outputs.find((item) => item.document_id && item.revision_id);
                    if (target?.document_id && target.revision_id) {
                        updateQueryParams({ molbio_sequence_id: target.document_id, molbio_revision_id: target.revision_id }, { replace: true });
                    }
                }
            })
            .catch(() => {
                if (!controller.signal.aborted) setDeepLinkOperationState('unavailable');
            });
        return () => { controller.abort(); };
    }, [
        deepLinkOperationId,
        deepLinkRevisionId,
        deepLinkSequenceId,
        requestedCanonicalMolecularSequenceId,
        setActivePanel,
        setDeepLinkOperationState,
        setGoldenGateLinkedOperation,
        setSavedAlignmentRecord,
        updateQueryParams,
    ]);

    // Dirty-workspace approval gate for external URL changes
    useEffect(() => {
        if (!workspaceRestoreComplete || molecularOpenRequestApproved || hasPendingLocalNavigation()) return;
        if (molecularOpenRequest.kind === 'none' || molecularOpenRequest.kind === 'invalid') {
            setApprovedMolecularOpenRequestKey(molecularOpenRequestKey);
            return;
        }
        const currentTab = workspaceTabs.find((tab) => tab.id === activeWorkspaceId);
        const activeWorkspaceIsDirty = Boolean(currentTab && (currentTab.dirty || isDirty));
        requestWorkspaceTransition(
            molecularOpenRequest.kind === 'exact' ? 'open the requested immutable molecular revision' : 'open the requested current molecular workspace',
            () => setApprovedMolecularOpenRequestKey(molecularOpenRequestKey),
            { dirty: activeWorkspaceIsDirty, workspaceId: activeWorkspaceId, discard: discardActiveWorkspace },
        );
    }, [activeWorkspaceId, discardActiveWorkspace, hasPendingLocalNavigation, isDirty, molecularOpenRequest, molecularOpenRequestApproved, molecularOpenRequestKey, requestWorkspaceTransition, setApprovedMolecularOpenRequestKey, workspaceRestoreComplete, workspaceTabs]);

    // Unsaved-changes browser navigation guards
    useEffect(() => {
        const hasDirtyWorkspace = isDirty || workspaceTabs.some((tab) => tab.dirty);
        if (!hasDirtyWorkspace) return;
        const handleBeforeUnload = (event: BeforeUnloadEvent) => {
            if (browserLeaveApprovedRef.current) return;
            event.preventDefault();
            event.returnValue = '';
        };
        window.addEventListener('beforeunload', handleBeforeUnload);
        return () => window.removeEventListener('beforeunload', handleBeforeUnload);
    }, [isDirty, workspaceTabs]);

    const handleGuardedRouteClick = useCallback((event: MouseEvent) => {
        if (!isDirty || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        const anchor = (event.target as HTMLElement | null)?.closest<HTMLAnchorElement>('a[href]');
        if (!anchor || anchor.target === '_blank' || anchor.download) return;
        const destination = new URL(anchor.href, window.location.href);
        if (destination.href === window.location.href) return;
        event.preventDefault();
        event.stopPropagation();
        requestWorkspaceTransition('leave this molecular workspace', () => {
            browserLeaveApprovedRef.current = true;
            window.location.assign(destination.href);
        });
    }, [isDirty, requestWorkspaceTransition]);

    useEffect(() => {
        document.addEventListener('click', handleGuardedRouteClick, true);
        return () => document.removeEventListener('click', handleGuardedRouteClick, true);
    }, [handleGuardedRouteClick]);

    // Session restore & persistence
    const publishMolecularWorkspaceRestore = useCallback(({ restored, loaded }: MolecularWorkspaceRestorePayload) => {
        const restoredTabs = loaded.filter((tab): tab is WorkspaceTab => tab !== null);
        const failedCount = restored.tabs.length - restoredTabs.length;
        if (restored.notice || failedCount > 0) {
            setWorkspaceRestoreNotice('Some saved molecular workspaces could not be restored and were skipped.');
        }
        if (restoredTabs.length > 0) {
            const nextActiveId = restored.activeWorkspaceId && restoredTabs.some((tab) => tab.id === restored.activeWorkspaceId)
                ? restored.activeWorkspaceId
                : restoredTabs[0].id;
            const active = restoredTabs.find((tab) => tab.id === nextActiveId) ?? restoredTabs[0];
            setWorkspaceTabs(restoredTabs);
            setActiveWorkspaceId(active.id);
            hydrate(active.historyState);
            setSelectedSequenceId(active.sequenceId);
            setIsDirty(false);
            setActiveDisplayStrand(sourceDisplayStrandForSequenceData(active.historyState.present));
            const restoredViewModes: Record<string, ViewMode> = {};
            restored.tabs.forEach((persisted) => {
                const mode = persisted.viewContext.viewMode;
                if (mode === 'linear' || mode === 'circular' || mode === 'both') restoredViewModes[persisted.id] = mode;
            });
            setWorkspaceViewModes(restoredViewModes);
            const activeIdentity = restored.tabs.find((persisted) => persisted.id === active.id);
            if (activeIdentity?.viewContext.activePanel) setActivePanel(activeIdentity.viewContext.activePanel as ActivePanel);
            const strand = activeIdentity?.viewContext.displayStrand;
            if (strand === 'plus' || strand === 'minus') setActiveDisplayStrand(strand);
        }
        setWorkspaceRestoreComplete(true);
    }, [hydrate, setActiveDisplayStrand, setActivePanel, setActiveWorkspaceId, setIsDirty, setSelectedSequenceId, setWorkspaceRestoreComplete, setWorkspaceRestoreNotice, setWorkspaceTabs, setWorkspaceViewModes]);

    useMolecularWorkspaceRestoreEffect(!workspaceRestoreComplete, loadPersistedMolecularWorkspaces, publishMolecularWorkspaceRestore);

    useEffect(() => {
        if (!workspaceRestoreComplete) return;
        const persisted: PersistedMolecularWorkspace[] = workspaceTabs
            .filter((tab) => Boolean(tab.sequenceId))
            .map((tab) => ({
                id: molecularWorkspaceId(tab.sequenceId as string),
                sequenceId: tab.sequenceId as string,
                lens: tab.exactMolecularRevision ? 'historical' : 'current',
                ...(tab.exactMolecularRevision ? { exactRevisionId: tab.exactMolecularRevision.revision_id } : {}),
                viewContext: {
                    activePanel: tab.id === activeWorkspaceId ? activePanel ?? 'view' : 'view',
                    viewMode: workspaceViewModes[tab.id] ?? 'both',
                    displayStrand: tab.id === activeWorkspaceId ? activeDisplayStrand : undefined,
                },
            }));
        if (persisted.length === 0) { window.localStorage.removeItem(MOLECULAR_WORKSPACE_STORAGE_KEY); return; }
        const persistedActiveId = persisted.some((tab) => tab.id === activeWorkspaceId) ? activeWorkspaceId : persisted[0].id;
        window.localStorage.setItem(MOLECULAR_WORKSPACE_STORAGE_KEY, serializeMolecularWorkspaceIdentity(persisted, persistedActiveId));
    }, [activeDisplayStrand, activePanel, activeWorkspaceId, workspaceRestoreComplete, workspaceTabs, workspaceViewModes]);

    const openProjectExport = useCallback(async () => {
        const sequenceId = selectedExactMolecularRevision?.sequence_id ?? selectedSequenceId;
        if (!sequenceId || isDirty) return;
        setProjectAttachmentError(null);
        const requestId = ++projectAttachmentRequestRef.current;
        try {
            const revision = selectedExactMolecularRevision ?? await findCurrentRevisionSummary(sequenceId);
            if (requestId !== projectAttachmentRequestRef.current) return;
            if (!revision) throw new Error('The saved molecular revision is unavailable.');
            setProjectAttachmentSource({
                adapterId: MOLECULAR_MEMBER_ADAPTER,
                entityId: new URLSearchParams({ sequence_id: sequenceId, revision_id: revision.revision_id }).toString(),
                label: sequenceData.name, revision: revision.revision_id, digest: revision.content_sha256, availability: 'available',
                historyJournal: historyState.journal.map(({ timestamp, label, summary }) => ({ timestamp, label, summary })),
            });
        } catch (err) {
            if (requestId === projectAttachmentRequestRef.current) setProjectAttachmentError(err instanceof Error ? err.message : 'Unable to load saved revision.');
        }
    }, [historyState.journal, isDirty, selectedExactMolecularRevision, selectedSequenceId, sequenceData.name]);

    const exportBranch = useCallback(async () => {
        const sequenceId = selectedExactMolecularRevision?.sequence_id ?? selectedSequenceId;
        const revisionId = selectedExactMolecularRevision?.revision_id ?? (sequenceId ? (await findCurrentRevisionSummary(sequenceId, Number.POSITIVE_INFINITY))?.revision_id : undefined);
        if (!revisionId) throw new Error('The saved molecular revision is unavailable.');
        downloadBranchBundle(await exportMolBioBranch([revisionId]), sequenceData.name);
    }, [selectedExactMolecularRevision, selectedSequenceId, sequenceData.name]);

    const handleAlignSequences = useCallback((selected: NucleotideSequenceListItem[]) => {
        requestWorkspaceTransition('open Alignments', () => {
            const generation = ++alignmentTransferGenerationRef.current;
            setAlignmentBusy(true);
            setAlignmentError('');
            void molecularAlignmentHref(selected).then(href => {
                if (generation === alignmentTransferGenerationRef.current) navigate(href);
            }).catch(err => {
                if (generation === alignmentTransferGenerationRef.current) setAlignmentError(err instanceof Error ? err.message : 'Could not prepare the selected sequences.');
            }).finally(() => {
                if (generation === alignmentTransferGenerationRef.current) setAlignmentBusy(false);
            });
        });
    }, [navigate, requestWorkspaceTransition]);

    const handleMobileSelectSequence = useCallback((sequenceId: string) => {
        mobileSequenceIntentRef.current = {
            sequenceId, supersededSequenceId: requestedMolecularSequenceId, supersededRevisionId: requestedMolecularRevisionId,
        };
        void activateMobileMolBioSequence({
            sequenceId, loadSequence, onActivated: () => onMobileSequenceActivated('map'),
        }).then((activated) => {
            if (!activated && mobileSequenceIntentRef.current?.sequenceId === sequenceId) mobileSequenceIntentRef.current = null;
        });
    }, [loadSequence, onMobileSequenceActivated, requestedMolecularRevisionId, requestedMolecularSequenceId]);

    const handleMobileLoadDemo = useCallback((demo: SequenceData) => {
        mobileSequenceIntentRef.current = null;
        beginSequenceLoad();
        invalidateGetSequence();
        pendingMobileDemoRef.current = demo;
        updateQueryParams({ molbio_sequence_id: null, molbio_revision_id: null, sequence_id: null, revision_id: null });
        setPendingMobileDemoVersion((current) => current + 1);
    }, [beginSequenceLoad, invalidateGetSequence, updateQueryParams]);

    useEffect(() => {
        const pendingDemo = pendingMobileDemoRef.current;
        if (!pendingDemo) return;
        if (requestedCanonicalMolecularSequenceId || requestedCanonicalMolecularRevisionId || requestedLegacyMolecularSequenceId || requestedLegacyMolecularRevisionId) return;
        pendingMobileDemoRef.current = null;
        beginSequenceLoad();
        invalidateGetSequence();
        loadDemo(pendingDemo);
        onMobileSequenceActivated(pendingDemo.circular ? 'map' : 'sequence');
    }, [beginSequenceLoad, invalidateGetSequence, loadDemo, onMobileSequenceActivated, pendingMobileDemoVersion, requestedCanonicalMolecularRevisionId, requestedCanonicalMolecularSequenceId, requestedLegacyMolecularRevisionId, requestedLegacyMolecularSequenceId]);

    return {
        alignmentBusy, alignmentError, handleAlignSequences,
        savedAlignmentRecord, clearSavedAlignmentRecord,
        projectAttachmentSource, setProjectAttachmentSource, projectAttachmentError,
        projectExportHref, setProjectExportHref, openProjectExport, exportBranch,
        handleMobileSelectSequence, handleMobileLoadDemo,
    };
}
