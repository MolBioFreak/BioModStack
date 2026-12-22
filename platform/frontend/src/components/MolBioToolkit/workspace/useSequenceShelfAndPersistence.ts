import { useCallback, useEffect, useRef, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { createLatestAsyncResourceController } from '../../../lib/latestAsyncResource';
import { DUPLEX_EDIT_REASON, digestFragmentFromImport } from '../../../lib/retainedDigestFragment';
import { fetchNucleotideSequences, fetchProjectHub, importMolBioBranch } from '../../../lib/api';
import { getProjectSequences } from '../../../lib/projectManager';
import { designerProjectSelection } from '../../molbio-ngs/designerProjectSelection';
import { loadDemoPlasmids } from '../demoConstructs';
import { reconcileSavedHistory } from '../hooks/useSequenceHistory';
import { useSequenceOperations, type StaleSequenceConflict } from '../hooks/useSequenceOperations';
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
import { canImportViaServer, importViaServer } from '../utils/serverImport';
import type { ImportTopology } from '../utils/topology';
import type { useMolecularQuery } from './useMolecularQuery';
import type { useWorkspaceTabs } from './useWorkspaceTabs';
import { sequencePayloadFromData } from './workspaceHelpers';
import { parseBrowserSequenceFile } from './workspaceImportExport';

function normalizeImportDescription(value: string | null | undefined): string {
    return (value ?? '').trim().replace(/\s+/g, ' ').replace(/\.$/, '');
}

function importIntentKeyParts(fileName: string, fileText: string, topology: ImportTopology): {
    signature: string;
    hashTag: string;
} {
    let h1 = 0x811c9dc5;
    let h2 = 0x01000193;
    for (let i = 0; i < fileText.length; i += 1) {
        const ch = fileText.charCodeAt(i);
        h1 = Math.imul(h1 ^ ch, 0x01000193);
        h2 = Math.imul(h2 ^ ((ch + i) & 0xffff), 0x85ebca6b);
    }
    const hashTag = `${(h1 >>> 0).toString(36)}-${(h2 >>> 0).toString(36)}`;
    const prefix = fileText.slice(0, 64);
    const suffix = fileText.slice(-64);
    return {
        signature: `${fileName}|${topology}|${fileText.length}|${hashTag}|${prefix}|${suffix}`,
        hashTag,
    };
}

function extractImportedMetadataForReuseCheck(
    fileName: string,
    fileText: string,
    topology: ImportTopology,
): {
    format: 'genbank' | 'fasta';
    name: string;
    description: string | null;
    fullHeader?: string;
    isCircular: boolean;
} {
    const isGenBank = /\.(gb|gbk|gbff|genbank)$/i.test(fileName);
    if (isGenBank) {
        const locusMatch = fileText.match(/^LOCUS\s+(\S+)(.*)$/im);
        const name = locusMatch?.[1]?.trim() || fileName.replace(/\.[^.]+$/, '');
        const locusCircular = Boolean(locusMatch && /\bcircular\b/i.test(locusMatch[0]));
        const isCircular = topology === 'circular' ? true : topology === 'linear' ? false : locusCircular;
        const defMatch = fileText.match(/^DEFINITION\s+([^\r\n]+(?:\r?\n[ \t]+[^\r\n]+)*)/im);
        const description = defMatch ? defMatch[1].replace(/\r?\n[ \t]+/g, ' ').trim() : null;
        return { format: 'genbank', name, description, isCircular };
    }
    const fastaMatch = fileText.match(/^>\s*([^\r\n]*)/m);
    const fullHeader = fastaMatch?.[1]?.trim() ?? '';
    const firstSpace = fullHeader.search(/\s/);
    const name = (firstSpace === -1 ? fullHeader : fullHeader.slice(0, firstSpace)).trim() || fileName.replace(/\.[^.]+$/, '');
    const descriptionRest = firstSpace === -1 ? '' : fullHeader.slice(firstSpace).trim();
    const isCircular = topology === 'circular';
    return {
        format: 'fasta',
        name,
        description: descriptionRest || null,
        fullHeader,
        isCircular,
    };
}

function reusedRecordMetadataDiffs(
    fileName: string,
    fileText: string,
    topology: ImportTopology,
    reused: SequenceData,
): string[] {
    const imported = extractImportedMetadataForReuseCheck(fileName, fileText, topology);
    const diffs: string[] = [];
    if (imported.name && reused.name && imported.name !== reused.name) {
        diffs.push('name');
    }
    const reusedDesc = normalizeImportDescription(reused.description);
    if (imported.format === 'genbank') {
        const importedDesc = normalizeImportDescription(imported.description);
        if (imported.description !== null && importedDesc !== reusedDesc) {
            diffs.push('description');
        }
    } else if (imported.description !== null) {
        const importedRest = normalizeImportDescription(imported.description);
        const importedFull = normalizeImportDescription(imported.fullHeader);
        if (reusedDesc !== importedFull && reusedDesc !== importedRest) {
            diffs.push('description');
        }
    } else if (reusedDesc && reusedDesc !== normalizeImportDescription(imported.name)) {
        diffs.push('description');
    }
    if (imported.isCircular !== Boolean(reused.circular)) {
        diffs.push('topology');
    }
    return diffs;
}

export function useSequenceShelfAndPersistence(
    query: ReturnType<typeof useMolecularQuery>,
    tabs: ReturnType<typeof useWorkspaceTabs>,
) {
    const queryClient = useQueryClient();
    const {
        loading,
        error,
        getSequence,
        invalidateGetSequence,
        createSequence,
        updateSequenceChecked,
    } = useSequenceOperations();

    const [staleConflict, setStaleConflict] = useState<StaleSequenceConflict | null>(null);
    const [workspaceNotice, setWorkspaceNotice] = useState<{ tone: 'info' | 'warning' | 'error'; message: string } | null>(null);
    const dismissStaleConflict = useCallback(() => setStaleConflict(null), []);
    const dismissWorkspaceNotice = useCallback(() => setWorkspaceNotice(null), []);
    const savingWorkspacesRef = useRef<Set<string>>(new Set());
    const pendingImportKeysRef = useRef<Map<string, string>>(new Map());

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
        setLibrary((previous) => (previous.scope === libraryScope ? previous : { scope: libraryScope, items: [] }));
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
                    queryFn: ({ signal }) => fetchNucleotideSequences({ limit: 100, sort_by: 'updated_at', sort_desc: true }, signal),
                    staleTime: 0,
                });
                if (controller.isCurrent(token)) setLibrary({ scope: libraryScope, items: response.data });
                return;
            }
            const openIds = JSON.parse(openShelfIdsKey) as string[];
            const [response, openResponses] = await Promise.all([
                queryClient.fetchQuery({
                    queryKey: ['molbio-recent-sequence-shelf', 'unassigned'],
                    queryFn: ({ signal }) => fetchNucleotideSequences({ project_membership: 'unassigned', limit: 24, sort_by: 'updated_at', sort_desc: true }, signal),
                    staleTime: 0,
                }),
                Promise.all(Array.from({ length: Math.ceil(openIds.length / 256) }, (_, index) => {
                    const ids = openIds.slice(index * 256, (index + 1) * 256).join(',');
                    return queryClient.fetchQuery({
                        queryKey: ['molbio-recent-sequence-shelf', 'unassigned', ids],
                        queryFn: ({ signal }) => fetchNucleotideSequences({ project_membership: 'unassigned', sequence_ids: ids, limit: 256 }, signal),
                        staleTime: 0,
                    });
                })),
            ]);
            const items = [...new Map([...openResponses.flatMap((page) => page.data), ...response.data].map((item) => [item.id, item])).values()];
            if (controller.isCurrent(token)) setLibrary({ scope: libraryScope, items });
        } catch (err) {
            if (controller.isCurrent(token)) {
                setLibrary((previous) => (previous.scope === libraryScope ? previous : { scope: libraryScope, items: [] }));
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

    const openWorkspaceWithBase = useCallback((nextSequence: SequenceData, options?: {
        sequenceId?: string | null;
        dirty?: boolean;
        label?: string;
    }) => {
        openWorkspace(nextSequence, options);
        const sequenceId = options?.sequenceId || null;
        if (!sequenceId) return;
        const tabId = molecularWorkspaceId(sequenceId);
        const baseVersion = nextSequence.version ?? null;
        const baseRevisionId = nextSequence.currentRevisionId ?? null;
        setWorkspaceTabs((current) => current.map((tab) => (
            tab.id === tabId && !tab.exactMolecularRevision
                ? { ...tab, baseVersion, baseRevisionId }
                : tab
        )));
    }, [openWorkspace, setWorkspaceTabs]);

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
        openWorkspaceWithBase(converted, { sequenceId: id, dirty: false, label: `Open ${seq.name}` });
        return true;
    }, [
        activateWorkspaceImmediately, approveMolecularOpenRequest, beginSequenceLoad, getSequence,
        invalidateGetSequence, isSequenceLoadCurrent, markLocalMolecularNavigation, openWorkspaceWithBase,
        requestedMolecularRevisionId, requestedMolecularSequenceId, updateQueryParams, workspaceTabs,
    ]);

    const openCurrentEditableProjection = useCallback(() => {
        const sequenceId = requestedMolecularSequenceId ?? activeExactMolecularRevision?.sequence_id ?? null;
        if (sequenceId) void loadSequence(sequenceId);
    }, [activeExactMolecularRevision?.sequence_id, loadSequence, requestedMolecularSequenceId]);

    const loadDemo = useCallback((demo: SequenceData) => {
        openWorkspaceWithBase({
            ...demo,
            features: normalizeFeatureList(demo.features || []),
            analysisTracks: demo.analysisTracks || [],
        }, { sequenceId: null, dirty: false, label: `Open demo ${demo.name}` });
    }, [openWorkspaceWithBase]);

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
        openWorkspaceWithBase({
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
    }, [isExactAuthorityNow, openWorkspaceWithBase]);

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
                    openWorkspaceWithBase({ ...saved, circular: false, features: saved.features || [], primers: saved.primers || [], translations: [], analysisTracks: [], digestFragment: fragment }, {
                        sequenceId: null, dirty: false, label: `Import ${saved.name}`,
                    });
                    return;
                }
            }
            if (canImportViaServer(file.name, fileText)) {
                const { signature, hashTag } = importIntentKeyParts(file.name, fileText, topology);
                let idempotencyKey = pendingImportKeysRef.current.get(signature);
                if (!idempotencyKey) {
                    idempotencyKey = `molbio-import-${hashTag}-${Date.now().toString(36)}`;
                    pendingImportKeysRef.current.set(signature, idempotencyKey);
                    if (pendingImportKeysRef.current.size > 32) {
                        const oldest = pendingImportKeysRef.current.keys().next().value;
                        if (oldest !== undefined) pendingImportKeysRef.current.delete(oldest);
                    }
                }
                try {
                    const served = await importViaServer(file, fileText, topology, { idempotencyKey });
                    if (!ownsCompletion()) return;
                    if (!served) {
                        setWorkspaceNotice({
                            tone: 'error',
                            message: `Server import returned no sequence records for "${file.name}". Please check the file and retry.`,
                        });
                        return;
                    }
                    pendingImportKeysRef.current.delete(signature);
                    openWorkspaceWithBase(served.data, { sequenceId: served.sequenceId, dirty: served.needsSave, label: `Import and save ${served.data.name}` });
                    if (served.reusedExistingRevision) {
                        const metadataDiffs = reusedRecordMetadataDiffs(file.name, fileText, topology, served.data);
                        if (metadataDiffs.length > 0) {
                            setWorkspaceNotice({
                                tone: 'warning',
                                message: `Reused existing identical construct "${served.data.name}" without overwriting its metadata (${metadataDiffs.join(', ')} differed from the imported file).`,
                            });
                        } else {
                            setWorkspaceNotice({
                                tone: 'info',
                                message: `Opened existing matching construct "${served.data.name}" instead of creating a duplicate.`,
                            });
                        }
                    } else {
                        setWorkspaceNotice(null);
                    }
                    await loadLibrary();
                    return;
                } catch (serverErr) {
                    console.error('Server import error:', serverErr);
                    setWorkspaceNotice({
                        tone: 'error',
                        message: `Server import failed (${serverErr instanceof Error ? serverErr.message : 'network error'}). No duplicate construct was created—check API connectivity and retry.`,
                    });
                    return;
                }
            }
            const parsed = await parseBrowserSequenceFile(file, topology);
            if (!ownsCompletion()) return;
            if (parsed.status === 'error') {
                setWorkspaceNotice({ tone: 'error', message: parsed.message });
                return;
            }
            if (isExactAuthorityNow()) return;
            const savedImport = await createSequence(sequencePayloadFromData(parsed.data));
            if (!ownsCompletion()) return;
            if (savedImport && !isExactAuthorityNow()) {
                openWorkspaceWithBase(sequenceDataFromApiRecord(savedImport), {
                    sequenceId: savedImport.id, dirty: false, label: `Import and save ${savedImport.name}`,
                });
                setWorkspaceNotice(null);
                await loadLibrary();
                return;
            }
            openWorkspaceWithBase(parsed.data, { sequenceId: null, dirty: true, label: `Import ${parsed.data.name}` });
            setWorkspaceNotice({
                tone: 'warning',
                message: 'Imported into the editor, but saving to the construct library failed. Use Save after checking the API status.',
            });
        } catch (err) {
            console.error('Import error:', err);
            setWorkspaceNotice({
                tone: 'error',
                message: `Failed to parse file: ${err instanceof Error ? err.message : 'Unknown error'}`,
            });
        }
    }, [approveMolecularOpenRequest, captureEditableOwner, createSequence, isExactAuthorityNow, loadLibrary, openWorkspaceWithBase, setWorkspaceRestoreNotice, updateQueryParams]);

    const saveWorkspace = useCallback(async (
        targetWorkspaceId: string,
        overrideExpected?: { expectedVersion?: number | null; expectedRevisionId?: string | null },
    ): Promise<boolean> => {
        if (savingWorkspacesRef.current.has(targetWorkspaceId)) return false;
        const target = workspaceTabs.find((tab) => tab.id === targetWorkspaceId);
        if (!target || target.exactMolecularRevision) return false;
        const targetIsActive = targetWorkspaceId === activeWorkspaceId;
        const targetHistory = targetIsActive ? historyState : target.historyState;
        const targetData = targetIsActive ? sequenceData : targetHistory.present;
        if (!targetData.sequence.trim()) return false;
        if (targetData.digestFragment) {
            setWorkspaceNotice({ tone: 'warning', message: DUPLEX_EDIT_REASON });
            return false;
        }
        savingWorkspacesRef.current.add(targetWorkspaceId);
        try {
            const payload = sequencePayloadFromData(targetData);
            let savedRecord;
            if (target.sequenceId) {
                const expectedVersion = overrideExpected
                    ? (overrideExpected.expectedVersion ?? undefined)
                    : (target.baseVersion ?? targetData.version ?? undefined);
                const expectedRevisionId = overrideExpected
                    ? (overrideExpected.expectedRevisionId ?? undefined)
                    : (target.baseRevisionId ?? targetData.currentRevisionId ?? undefined);
                const checked = await updateSequenceChecked(
                    target.sequenceId,
                    {
                        ...payload,
                        expected_version: expectedVersion,
                        expected_revision_id: expectedRevisionId,
                    },
                    targetWorkspaceId,
                );
                if (!checked.ok) {
                    if (checked.conflict) {
                        setStaleConflict(checked.conflict);
                    } else {
                        setWorkspaceNotice({ tone: 'error', message: checked.error || 'Failed to save construct.' });
                    }
                    return false;
                }
                savedRecord = checked.record;
            } else {
                savedRecord = await createSequence(payload);
                if (!savedRecord) {
                    setWorkspaceNotice({ tone: 'error', message: 'Failed to save new construct.' });
                    return false;
                }
            }
            const latest = getLatestWorkspaceState();
            const latestTab = latest.workspaceTabs.find((tab) => tab.id === targetWorkspaceId);
            if (!latestTab || latestTab.exactMolecularRevision) return false;
            const stillActive = latest.activeWorkspaceId === targetWorkspaceId;
            const latestHistory = stillActive ? latest.historyState : latestTab.historyState;
            const unchanged = latestHistory === targetHistory;
            const savedData = sequenceDataFromApiRecord(savedRecord);
            const savedHistory = reconcileSavedHistory(targetHistory, latestHistory, savedData);
            const stableWorkspaceId = molecularWorkspaceId(savedRecord.id);
            setStaleConflict((current) => (current?.workspaceId === targetWorkspaceId ? null : current));
            setWorkspaceTabs((current) => current.map((tab) => tab.id === targetWorkspaceId
                ? {
                    ...tab,
                    id: stableWorkspaceId,
                    sequenceId: savedRecord.id,
                    title: savedHistory.present.name || tab.title,
                    dirty: !unchanged,
                    historyState: savedHistory,
                    sequenceType: savedHistory.present.sequenceType,
                    savedPresent: savedData,
                    baseVersion: savedData.version ?? null,
                    baseRevisionId: savedData.currentRevisionId ?? null,
                }
                : tab));
            if (stillActive) {
                setActiveWorkspaceId(stableWorkspaceId);
                setSelectedSequenceId(savedRecord.id);
                hydrate(savedHistory);
                if (unchanged) setIsDirty(false);
            }
            void loadLibrary();
            return unchanged;
        } finally {
            savingWorkspacesRef.current.delete(targetWorkspaceId);
        }
    }, [activeWorkspaceId, createSequence, getLatestWorkspaceState, historyState, hydrate, loadLibrary, sequenceData, setActiveWorkspaceId, setIsDirty, setSelectedSequenceId, setWorkspaceTabs, updateSequenceChecked, workspaceTabs]);

    const saveSequence = useCallback((): Promise<boolean> => saveWorkspace(activeWorkspaceId), [activeWorkspaceId, saveWorkspace]);

    const resolveStaleConflictSaveCopy = useCallback(async (): Promise<boolean> => {
        if (!staleConflict) return false;
        const latest = getLatestWorkspaceState();
        const targetTab = latest.workspaceTabs.find((tab) => tab.id === staleConflict.workspaceId);
        const targetData = latest.activeWorkspaceId === staleConflict.workspaceId
            ? latest.historyState.present
            : targetTab?.historyState.present;
        if (!targetData || !targetData.sequence.trim()) return false;
        const baseName = (targetData.name || 'Untitled sequence').trim();
        const copyName = baseName.endsWith(' (copy)') ? baseName : `${baseName} (copy)`;
        const created = await createSequence(sequencePayloadFromData({ ...targetData, name: copyName }));
        if (!created) {
            setWorkspaceNotice({ tone: 'error', message: 'Failed to save a copy of this construct.' });
            return false;
        }
        setStaleConflict(null);
        openWorkspaceWithBase(sequenceDataFromApiRecord(created), {
            sequenceId: created.id,
            dirty: false,
            label: `Save copy ${created.name}`,
        });
        setWorkspaceNotice({ tone: 'info', message: `Saved your edits as a new construct "${created.name}".` });
        void loadLibrary();
        return true;
    }, [createSequence, getLatestWorkspaceState, loadLibrary, openWorkspaceWithBase, staleConflict]);

    const resolveStaleConflictReloadLatest = useCallback(async (): Promise<void> => {
        if (!staleConflict) return;
        const seq = await getSequence(staleConflict.sequenceId);
        if (!seq) {
            setWorkspaceNotice({ tone: 'error', message: 'Failed to reload the latest construct from the server.' });
            return;
        }
        setStaleConflict(null);
        openWorkspaceWithBase(sequenceDataFromApiRecord(seq), {
            sequenceId: seq.id,
            dirty: false,
            label: `Reload latest ${seq.name}`,
        });
        setWorkspaceNotice({ tone: 'info', message: `Reloaded latest version of "${seq.name}".` });
    }, [getSequence, openWorkspaceWithBase, staleConflict]);

    const resolveStaleConflictOverwrite = useCallback(async (): Promise<boolean> => {
        if (!staleConflict) return false;
        return saveWorkspace(staleConflict.workspaceId, {
            expectedVersion: staleConflict.currentVersion,
            expectedRevisionId: staleConflict.currentRevisionId,
        });
    }, [saveWorkspace, staleConflict]);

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
        openWorkspaceWithBase(product, { sequenceId: savedSequenceId || null, dirty: !savedSequenceId, label: `Open ${product.name}` });
        if (savedSequenceId) void loadLibrary();
    }, [isExactAuthorityNow, loadLibrary, openWorkspaceWithBase]);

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
        staleConflict, dismissStaleConflict,
        resolveStaleConflictSaveCopy, resolveStaleConflictReloadLatest, resolveStaleConflictOverwrite,
        workspaceNotice, setWorkspaceNotice, dismissWorkspaceNotice,
        activateWorkspace, closeWorkspace, guardedLoadSequence, guardedLoadDemo,
        handleLoadAssemblyProduct, handleDeleteFromShelf,
    };
}
