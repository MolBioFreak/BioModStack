import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { createLatestAsyncResourceController } from '../../../lib/latestAsyncResource';
import { DUPLEX_EDIT_REASON, digestFragmentFromImport } from '../../../lib/retainedDigestFragment';
import { fetchNucleotideSequences, fetchProjectHub, importMolBioBranch } from '../../../lib/api';
import { getProjectSequences } from '../../../lib/projectManager';
import { designerProjectSelection } from '../../molbio-ngs/designerProjectSelection';
import { loadDemoPlasmids } from '../demoConstructs';
import { reconcileSavedHistory } from '../hooks/useSequenceHistory';
import { useSequenceOperations } from '../hooks/useSequenceOperations';
import type { NucleotideSequenceListItem, SequenceData } from '../types';
import { branchImportMessage, firstImportedRevision, isBranchBundle } from '../utils/branchTransfer';
import {
    molecularWorkspaceId,
    runDirtyWorkspaceTransition,
    type DirtyWorkspaceChoice,
} from '../utils/molecularWorkspaceState';
import { inferSequenceTypeFromSequence, moleculeLabelForNucleotide } from '../utils/nucleotides';
import { projectHubDNASequencesToConstructShelf, projectSequencesToConstructShelf } from '../utils/projectConstructShelf';
import { normalizeFeatureList, sequenceDataFromApiRecord } from '../utils/sequenceRecord';
import { importViaServer } from '../utils/serverImport';
import type { ImportTopology } from '../utils/topology';
import type { useMolecularQuery } from './useMolecularQuery';
import type { useWorkspaceTabs } from './useWorkspaceTabs';
import { sequencePayloadFromData } from './workspaceHelpers';
import { parseBrowserSequenceFile } from './workspaceImportExport';

export function useSequenceShelfAndPersistence(
    query: ReturnType<typeof useMolecularQuery>,
    tabs: ReturnType<typeof useWorkspaceTabs>,
) {
    const queryClient = useQueryClient();
    const { loading, error, getSequence, invalidateGetSequence, createSequence, updateSequence } = useSequenceOperations();

    const [library, setLibrary] = useState<{ scope: string; items: NucleotideSequenceListItem[] }>({
        scope: query.libraryScope,
        items: [],
    });
    const sequences = library.scope === query.libraryScope ? library.items : [];
    const [libraryLoading, setLibraryLoading] = useState(false);
    const libraryControllerRef = useRef(createLatestAsyncResourceController());
    useEffect(() => () => libraryControllerRef.current.dispose(), []);

    const openShelfIdsKey = JSON.stringify(
        [...new Set(tabs.workspaceTabs.flatMap((tab) => tab.sequenceId ? [tab.sequenceId] : []))].sort(),
    );

    const {
        activeShelfProjectId, domainExperimentId, globalExperimentId, hasExactPinnedFourTuple,
        libraryScope, shelfSourceValue, stateRevisionId, workspaceId, updateQueryParams,
        approveMolecularOpenRequest, markLocalMolecularNavigation,
        requestedMolecularRevisionId, requestedMolecularSequenceId,
    } = query;
    const {
        setWorkspaceRestoreNotice, beginSequenceLoad, isSequenceLoadCurrent,
        workspaceTabs, activeWorkspaceId, activeWorkspace, historyState, sequenceData,
        selectedSequenceId, isDirty, setIsDirty, hydrate, setWorkspaceTabs, setActiveWorkspaceId,
        setSelectedSequenceId, activeExactMolecularRevision, isExactAuthorityNow,
        getLatestWorkspaceState, captureEditableOwner, openWorkspace, activateWorkspaceImmediately,
        closeWorkspaceImmediately, discardActiveWorkspace, requestWorkspaceTransition,
        pendingWorkspaceTransition, setPendingWorkspaceTransition, setWorkspaceTransitionError,
    } = tabs;

    const loadLibrary = useCallback(async () => {
        const controller = libraryControllerRef.current;
        const token = controller.begin();
        setLibrary({ scope: libraryScope, items: [] });
        setLibraryLoading(true);
        try {
            if (hasExactPinnedFourTuple && workspaceId && globalExperimentId && domainExperimentId && stateRevisionId) {
                const model = await queryClient.fetchQuery({
                    queryKey: ['molbio-project-hub', workspaceId, globalExperimentId, domainExperimentId, stateRevisionId],
                    queryFn: ({ signal }) => fetchProjectHub(workspaceId, globalExperimentId, domainExperimentId, stateRevisionId, signal),
                    staleTime: 30_000,
                });
                if (controller.isCurrent(token)) setLibrary({ scope: libraryScope, items: projectHubDNASequencesToConstructShelf(model) });
                return;
            }
            if (activeShelfProjectId) {
                const payload = await queryClient.fetchQuery({
                    queryKey: ['molbio-project-sequences', activeShelfProjectId],
                    queryFn: ({ signal }) => getProjectSequences(activeShelfProjectId, { signal }),
                    staleTime: 15_000,
                });
                if (controller.isCurrent(token)) setLibrary({ scope: libraryScope, items: projectSequencesToConstructShelf(payload.items) });
                return;
            }
            if (shelfSourceValue === 'all') {
                const response = await queryClient.fetchQuery({
                    queryKey: ['molbio-recent-sequence-shelf', 'all'],
                    queryFn: () => fetchNucleotideSequences({ limit: 100, sort_by: 'updated_at', sort_desc: true }),
                    staleTime: 0,
                });
                if (controller.isCurrent(token)) setLibrary({ scope: libraryScope, items: response.data });
                return;
            }
            const openIds = JSON.parse(openShelfIdsKey) as string[];
            const [response, openResponses] = await Promise.all([
                queryClient.fetchQuery({
                    queryKey: ['molbio-recent-sequence-shelf', 'unassigned'],
                    queryFn: () => fetchNucleotideSequences({ project_membership: 'unassigned', limit: 24, sort_by: 'updated_at', sort_desc: true }),
                    staleTime: 0,
                }),
                Promise.all(Array.from({ length: Math.ceil(openIds.length / 256) }, (_, index) => {
                    const ids = openIds.slice(index * 256, (index + 1) * 256).join(',');
                    return queryClient.fetchQuery({
                        queryKey: ['molbio-recent-sequence-shelf', 'unassigned', ids],
                        queryFn: () => fetchNucleotideSequences({ project_membership: 'unassigned', sequence_ids: ids, limit: 256 }),
                        staleTime: 0,
                    });
                })),
            ]);
            const items = [...new Map([...openResponses.flatMap((page) => page.data), ...response.data].map((item) => [item.id, item])).values()];
            if (controller.isCurrent(token)) setLibrary({ scope: libraryScope, items });
        } catch (err) {
            if (controller.isCurrent(token)) {
                setLibrary({ scope: libraryScope, items: [] });
                setWorkspaceRestoreNotice(err instanceof Error ? err.message : 'Construct shelf unavailable.');
            }
        } finally {
            if (controller.isCurrent(token)) setLibraryLoading(false);
        }
    }, [activeShelfProjectId, domainExperimentId, globalExperimentId, hasExactPinnedFourTuple, libraryScope, openShelfIdsKey, queryClient, setWorkspaceRestoreNotice, shelfSourceValue, stateRevisionId, workspaceId]);

    const handleShelfSourceChange = useCallback((nextValue: string) => {
        const project = nextValue.startsWith('project:') ? nextValue.slice('project:'.length) : null;
        updateQueryParams(designerProjectSelection(project, nextValue === 'all', false));
    }, [updateQueryParams]);

    useEffect(() => { void loadLibrary(); }, [loadLibrary]);

    const [demoPlasmids, setDemoPlasmids] = useState<SequenceData[]>([]);
    const [demoLoading, setDemoLoading] = useState(true);
    const [demoRequested, setDemoRequested] = useState(false);
    const requestDemos = useCallback(() => setDemoRequested(true), []);

    useEffect(() => {
        if (!demoRequested) return;
        setDemoLoading(true);
        let cancelled = false;
        void loadDemoPlasmids()
            .then((demos) => { if (!cancelled) setDemoPlasmids(demos); })
            .catch((err) => {
                console.error('Failed to load demo plasmids:', err);
                if (!cancelled) {
                    setWorkspaceRestoreNotice('Demo dataset unavailable. Close and reopen Demo Plasmids to retry.');
                    setDemoRequested(false);
                }
            })
            .finally(() => { if (!cancelled) setDemoLoading(false); });
        return () => { cancelled = true; };
    }, [demoRequested, setWorkspaceRestoreNotice]);

    const loadSequence = useCallback(async (id: string, options?: { forceReload?: boolean }): Promise<boolean> => {
        const loadToken = beginSequenceLoad();
        invalidateGetSequence();
        const existing = workspaceTabs.find((tab) => tab.sequenceId === id && !tab.exactMolecularRevision);
        if (existing && !options?.forceReload) {
            if (!isSequenceLoadCurrent(loadToken)) return false;
            activateWorkspaceImmediately(existing.id);
            return true;
        }
        const seq = await getSequence(id);
        if (!isSequenceLoadCurrent(loadToken) || !seq) return false;
        const converted = sequenceDataFromApiRecord(seq);
        if (requestedMolecularRevisionId || requestedMolecularSequenceId !== id) {
            markLocalMolecularNavigation(JSON.stringify({ kind: 'current', sequenceId: id }));
            approveMolecularOpenRequest({ kind: 'current', sequenceId: id });
            updateQueryParams({ molbio_sequence_id: id, molbio_revision_id: null });
        }
        openWorkspace(converted, { sequenceId: id, dirty: false, label: `Open ${seq.name}` });
        return true;
    }, [
        activateWorkspaceImmediately, approveMolecularOpenRequest, beginSequenceLoad, getSequence,
        invalidateGetSequence, isSequenceLoadCurrent, markLocalMolecularNavigation, openWorkspace,
        requestedMolecularRevisionId, requestedMolecularSequenceId, updateQueryParams, workspaceTabs,
    ]);

    const openCurrentEditableProjection = useCallback(() => {
        const sequenceId = requestedMolecularSequenceId ?? activeExactMolecularRevision?.sequence_id ?? null;
        if (sequenceId) void loadSequence(sequenceId);
    }, [activeExactMolecularRevision?.sequence_id, loadSequence, requestedMolecularSequenceId]);

    const loadDemo = useCallback((demo: SequenceData) => {
        openWorkspace({
            ...demo,
            features: normalizeFeatureList(demo.features || []),
            analysisTracks: demo.analysisTracks || [],
        }, { sequenceId: null, dirty: false, label: `Open demo ${demo.name}` });
    }, [openWorkspace]);

    const handlePasteSequence = useCallback((data: {
        name: string;
        sequence: string;
        sequenceType: 'dna' | 'rna';
        circular: boolean;
        moleculeStrandedness?: 'single' | 'double' | 'unknown';
        description?: string;
    }) => {
        if (isExactAuthorityNow()) return;
        const moleculeStrandedness = data.moleculeStrandedness ?? (data.sequenceType === 'rna' ? 'single' : 'double');
        const moleculeOrientation = moleculeStrandedness === 'double' ? 'not_applicable' : 'unknown';
        openWorkspace({
            name: data.name,
            description: data.description,
            sequence: data.sequence,
            circular: data.circular,
            sequenceType: data.sequenceType,
            moleculeStrandedness,
            moleculeOrientation,
            moleculeLabel: moleculeLabelForNucleotide(data.sequenceType, moleculeStrandedness, moleculeOrientation),
            features: [],
            primers: [],
            translations: [],
            analysisTracks: [],
        }, { sequenceId: null, dirty: true, label: `Create ${data.name}` });
    }, [isExactAuthorityNow, openWorkspace]);

    const handleOpenPrimerAsConstruct = useCallback((data: {
        name: string; sequence: string; sequenceType?: 'dna' | 'rna'; description?: string;
    }) => {
        handlePasteSequence({
            name: data.name,
            description: data.description,
            sequence: data.sequence.toUpperCase(),
            sequenceType: data.sequenceType || inferSequenceTypeFromSequence(data.sequence),
            circular: false,
            moleculeStrandedness: 'single',
        });
    }, [handlePasteSequence]);

    const handleImport = useCallback(async (file: File, topology: ImportTopology = 'preserve') => {
        const ownsCompletion = captureEditableOwner();
        if (isExactAuthorityNow()) return;
        try {
            const fileText = typeof file.text === 'function' ? await file.text() : await new Response(file).text();
            if (/\.json$/i.test(file.name)) {
                const saved = JSON.parse(fileText);
                if (isBranchBundle(saved)) {
                    const result = await importMolBioBranch(saved);
                    setWorkspaceRestoreNotice(branchImportMessage(result));
                    await loadLibrary();
                    const opened = firstImportedRevision(saved, result);
                    if (opened) {
                        approveMolecularOpenRequest({ kind: 'exact', sequenceId: opened.sequenceId, revisionId: opened.revisionId });
                        updateQueryParams({ molbio_sequence_id: opened.sequenceId, molbio_revision_id: opened.revisionId });
                    }
                    return;
                }
                const fragment = typeof saved?.sequence === 'string' ? digestFragmentFromImport(saved, saved.sequence) : undefined;
                if (fragment) {
                    openWorkspace({ ...saved, circular: false, features: saved.features || [], primers: saved.primers || [], translations: [], analysisTracks: [], digestFragment: fragment }, {
                        sequenceId: null, dirty: false, label: `Import ${saved.name}`,
                    });
                    return;
                }
            }
            const served = await importViaServer(file, fileText, topology).catch(() => null);
            if (served) {
                if (!ownsCompletion()) return;
                openWorkspace(served.data, { sequenceId: served.sequenceId, dirty: served.needsSave, label: `Import and save ${served.data.name}` });
                await loadLibrary();
                return;
            }
            const parsed = await parseBrowserSequenceFile(file, topology);
            if (!ownsCompletion()) return;
            if (parsed.status === 'error') { alert(parsed.message); return; }
            if (isExactAuthorityNow()) return;
            const savedImport = await createSequence(sequencePayloadFromData(parsed.data));
            if (!ownsCompletion()) return;
            if (savedImport && !isExactAuthorityNow()) {
                openWorkspace(sequenceDataFromApiRecord(savedImport), {
                    sequenceId: savedImport.id, dirty: false, label: `Import and save ${savedImport.name}`,
                });
                await loadLibrary();
                return;
            }
            openWorkspace(parsed.data, { sequenceId: null, dirty: true, label: `Import ${parsed.data.name}` });
            alert('Imported into the editor, but saving to the construct library failed. Use Save after checking the API status.');
        } catch (err) {
            console.error('Import error:', err);
            alert(`Failed to parse file: ${err instanceof Error ? err.message : 'Unknown error'}`);
        }
    }, [approveMolecularOpenRequest, captureEditableOwner, createSequence, isExactAuthorityNow, loadLibrary, openWorkspace, setWorkspaceRestoreNotice, updateQueryParams]);

    const saveWorkspace = useCallback(async (targetWorkspaceId: string): Promise<boolean> => {
        const target = workspaceTabs.find((tab) => tab.id === targetWorkspaceId);
        if (!target || target.exactMolecularRevision) return false;
        const targetIsActive = targetWorkspaceId === activeWorkspaceId;
        const targetHistory = targetIsActive ? historyState : target.historyState;
        const targetData = targetIsActive ? sequenceData : targetHistory.present;
        if (!targetData.sequence.trim()) return false;
        if (targetData.digestFragment) { alert(DUPLEX_EDIT_REASON); return false; }
        const payload = sequencePayloadFromData(targetData);
        const savedRecord = target.sequenceId ? await updateSequence(target.sequenceId, payload) : await createSequence(payload);
        if (!savedRecord) return false;
        const latest = getLatestWorkspaceState();
        const latestTab = latest.workspaceTabs.find((tab) => tab.id === targetWorkspaceId);
        if (!latestTab || latestTab.exactMolecularRevision) return false;
        const stillActive = latest.activeWorkspaceId === targetWorkspaceId;
        const latestHistory = stillActive ? latest.historyState : latestTab.historyState;
        const unchanged = latestHistory === targetHistory;
        const savedHistory = reconcileSavedHistory(targetHistory, latestHistory, sequenceDataFromApiRecord(savedRecord));
        const stableWorkspaceId = molecularWorkspaceId(savedRecord.id);
        setWorkspaceTabs((current) => current.map((tab) => tab.id === targetWorkspaceId
            ? { ...tab, id: stableWorkspaceId, sequenceId: savedRecord.id, title: savedHistory.present.name || tab.title, dirty: !unchanged, historyState: savedHistory, sequenceType: savedHistory.present.sequenceType }
            : tab));
        if (stillActive) {
            setActiveWorkspaceId(stableWorkspaceId);
            setSelectedSequenceId(savedRecord.id);
            hydrate(savedHistory);
            if (unchanged) setIsDirty(false);
        }
        void loadLibrary();
        return unchanged;
    }, [activeWorkspaceId, createSequence, getLatestWorkspaceState, historyState, hydrate, loadLibrary, sequenceData, setActiveWorkspaceId, setIsDirty, setSelectedSequenceId, setWorkspaceTabs, updateSequence, workspaceTabs]);

    const saveSequence = useCallback((): Promise<boolean> => saveWorkspace(activeWorkspaceId), [activeWorkspaceId, saveWorkspace]);

    const completeWorkspaceTransition = useCallback(async (choice: DirtyWorkspaceChoice) => {
        if (!pendingWorkspaceTransition) return;
        if (choice === 'stay') { setPendingWorkspaceTransition(null); setWorkspaceTransitionError(null); return; }
        const shouldContinue = await runDirtyWorkspaceTransition(true, choice, () => saveWorkspace(pendingWorkspaceTransition.workspaceId));
        if (!shouldContinue) {
            if (choice === 'save') setWorkspaceTransitionError('Save failed. The workspace remains open with unsaved changes.');
            return;
        }
        const transition = pendingWorkspaceTransition;
        setPendingWorkspaceTransition(null);
        setWorkspaceTransitionError(null);
        if (choice === 'discard') transition.discard?.();
        transition.execute();
    }, [pendingWorkspaceTransition, saveWorkspace, setPendingWorkspaceTransition, setWorkspaceTransitionError]);

    const activateWorkspace = useCallback((targetId: string) => {
        const target = workspaceTabs.find((tab) => tab.id === targetId);
        if (!target || targetId === activeWorkspaceId) return;
        const current = workspaceTabs.find((tab) => tab.id === activeWorkspaceId);
        requestWorkspaceTransition(`switch to ${target.title}`, () => activateWorkspaceImmediately(targetId), {
            dirty: Boolean(current?.dirty || isDirty), workspaceId: activeWorkspaceId, discard: discardActiveWorkspace,
        });
    }, [activeWorkspaceId, activateWorkspaceImmediately, discardActiveWorkspace, isDirty, requestWorkspaceTransition, workspaceTabs]);

    const closeWorkspace = useCallback((targetId: string) => {
        const target = workspaceTabs.find((tab) => tab.id === targetId);
        if (!target) return;
        requestWorkspaceTransition(`close ${target.title}`, () => closeWorkspaceImmediately(targetId), {
            dirty: target.dirty || (targetId === activeWorkspaceId && isDirty), workspaceId: targetId,
        });
    }, [activeWorkspaceId, closeWorkspaceImmediately, isDirty, requestWorkspaceTransition, workspaceTabs]);

    const guardedLoadSequence = useCallback((id: string) => {
        if (!isDirty) { void loadSequence(id); return; }
        requestWorkspaceTransition('open another construct', () => { void loadSequence(id, { forceReload: true }); }, {
            dirty: true, workspaceId: activeWorkspaceId, discard: discardActiveWorkspace,
        });
    }, [activeWorkspaceId, discardActiveWorkspace, isDirty, loadSequence, requestWorkspaceTransition]);

    const guardedLoadDemo = useCallback((demo: SequenceData) => {
        requestWorkspaceTransition('open another construct', () => loadDemo(demo), {
            dirty: isDirty, workspaceId: activeWorkspaceId, discard: discardActiveWorkspace,
        });
    }, [activeWorkspaceId, discardActiveWorkspace, isDirty, loadDemo, requestWorkspaceTransition]);

    const handleLoadAssemblyProduct = useCallback((product: SequenceData, savedSequenceId?: string | null) => {
        if (isExactAuthorityNow()) return;
        openWorkspace(product, { sequenceId: savedSequenceId || null, dirty: !savedSequenceId, label: `Open ${product.name}` });
        if (savedSequenceId) void loadLibrary();
    }, [isExactAuthorityNow, loadLibrary, openWorkspace]);

    const handleDeleteFromShelf = useCallback((id: string) => {
        invalidateGetSequence();
        if (selectedSequenceId === id && !activeWorkspace?.exactMolecularRevision) closeWorkspaceImmediately(activeWorkspaceId);
        setWorkspaceTabs(previous => previous.filter(tab => tab.sequenceId !== id || Boolean(tab.exactMolecularRevision)));
        void loadLibrary();
    }, [activeWorkspace?.exactMolecularRevision, activeWorkspaceId, closeWorkspaceImmediately, invalidateGetSequence, loadLibrary, selectedSequenceId, setWorkspaceTabs]);

    return {
        loading, error, getSequence, invalidateGetSequence,
        sequences, libraryLoading, loadLibrary, handleShelfSourceChange,
        demoPlasmids, demoLoading, requestDemos,
        loadSequence, openCurrentEditableProjection, loadDemo,
        handlePasteSequence, handleOpenPrimerAsConstruct, handleImport,
        saveWorkspace, saveSequence, completeWorkspaceTransition,
        activateWorkspace, closeWorkspace, guardedLoadSequence, guardedLoadDemo,
        handleLoadAssemblyProduct, handleDeleteFromShelf,
    };
}
