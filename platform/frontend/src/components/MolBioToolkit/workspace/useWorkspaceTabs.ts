import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createLatestAsyncResourceController } from '../../../lib/latestAsyncResource';
import type { MolecularRevision, RnaStructureResult } from '../../../lib/api';
import type { ColorPaletteName } from '../SequenceViewer';
import { DEFAULT_VISIBILITY } from '../sequenceViewerConstants';
import type { RnaStructureDisplayMode } from '../RnaStructureViewer';
import { createHistoryState, useSequenceHistory } from '../hooks/useSequenceHistory';
import {
    EMPTY_SEQUENCE,
    type ActivePanel,
    type HighlightedRegion,
    type SelectionInfo,
    type SequenceData,
    type VisibilityState,
} from '../types';
import type { NucleotideDisplayStrand } from '../utils/nucleotides';
import { findOpenReadingFrames } from '../utils/orfs';
import {
    molecularWorkspaceId,
    resolveExactMolecularAuthority,
    upsertStableMolecularWorkspace,
} from '../utils/molecularWorkspaceState';
import {
    EXACT_REVISION_ALLOWED_PANELS,
    createInitialWorkspaceTab,
    isEmptyWorkspace,
    nextWorkspaceId,
    sourceDisplayStrandForSequenceData,
    type PendingWorkspaceTransition,
    type ViewMode,
    type WorkspaceTab,
} from './workspaceHelpers';

interface UseWorkspaceTabsArgs {
    exactMolecularRevision: MolecularRevision | null;
    requestedMolecularSequenceId: string | null;
    requestedMolecularRevisionId: string | null;
    hasExactMolecularPair: boolean;
    molecularOpenRequestApproved: boolean;
    setMolecularQueryForWorkspace: (workspace: WorkspaceTab | null) => void;
}

export function useWorkspaceTabs({
    exactMolecularRevision,
    requestedMolecularSequenceId,
    requestedMolecularRevisionId,
    hasExactMolecularPair,
    molecularOpenRequestApproved,
    setMolecularQueryForWorkspace,
}: UseWorkspaceTabsArgs) {
    const [selectedSequenceId, setSelectedSequenceId] = useState<string | null>(null);
    const [visibility, setVisibility] = useState<VisibilityState>(DEFAULT_VISIBILITY);
    const [activePanel, setActivePanel] = useState<ActivePanel>('view');
    const [selection, setSelection] = useState<SelectionInfo | null>(null);
    const [highlightedRegions, setHighlightedRegions] = useState<HighlightedRegion[]>([]);
    const [isDirty, setIsDirty] = useState(false);
    const [pendingWorkspaceTransition, setPendingWorkspaceTransition] = useState<PendingWorkspaceTransition | null>(null);
    const [workspaceTransitionError, setWorkspaceTransitionError] = useState<string | null>(null);
    const [workspaceRestoreNotice, setWorkspaceRestoreNotice] = useState<string | null>(null);
    const [workspaceRestoreComplete, setWorkspaceRestoreComplete] = useState(false);
    const [colorPalette, setColorPalette] = useState<ColorPaletteName>('classic');
    const [visibleFrames, setVisibleFrames] = useState<Set<1 | 2 | 3 | -1 | -2 | -3>>(new Set([1]));
    const [derivedTranslations, setDerivedTranslations] = useState<SequenceData['translations']>([]);
    const [rnaStructureResult, setRnaStructureResult] = useState<RnaStructureResult | null>(null);
    const [rnaDisplayMode, setRnaDisplayMode] = useState<RnaStructureDisplayMode>('probability');
    const [selectedRnaTrackId, setSelectedRnaTrackId] = useState<string | null>(null);

    const {
        sequenceData,
        set: setSequenceData,
        undo,
        redo,
        hydrate,
        historyState,
        historyJournal,
        canUndo,
        canRedo,
    } = useSequenceHistory(EMPTY_SEQUENCE);

    const [workspaceTabs, setWorkspaceTabs] = useState<WorkspaceTab[]>(() => [createInitialWorkspaceTab()]);
    const [activeWorkspaceId, setActiveWorkspaceId] = useState('workspace_initial');
    const activeWorkspace = useMemo(
        () => workspaceTabs.find((tab) => tab.id === activeWorkspaceId) ?? null,
        [activeWorkspaceId, workspaceTabs],
    );

    const workspaceStateRef = useRef({ activeWorkspaceId, historyState, workspaceTabs });
    useLayoutEffect(() => {
        workspaceStateRef.current = { activeWorkspaceId, historyState, workspaceTabs };
    }, [activeWorkspaceId, historyState, workspaceTabs]);

    const activeExactMolecularRevision = activeWorkspace?.exactMolecularRevision ?? null;
    const activeExactMatchesRequest = activeExactMolecularRevision !== null
        && activeExactMolecularRevision.sequence_id === requestedMolecularSequenceId
        && activeExactMolecularRevision.revision_id === requestedMolecularRevisionId;
    const selectedExactMolecularRevision = exactMolecularRevision
        ?? (hasExactMolecularPair
            ? (activeExactMatchesRequest ? activeExactMolecularRevision : null)
            : activeExactMolecularRevision);
    const isExactMolecularAuthority = resolveExactMolecularAuthority(
        molecularOpenRequestApproved,
        hasExactMolecularPair,
        activeExactMolecularRevision !== null,
    );
    const exactMolecularAuthorityRef = useRef(isExactMolecularAuthority);
    useLayoutEffect(() => {
        exactMolecularAuthorityRef.current = isExactMolecularAuthority;
    }, [isExactMolecularAuthority]);

    const isExactAuthorityNow = useCallback(() => exactMolecularAuthorityRef.current, []);
    const getLatestWorkspaceState = useCallback(() => workspaceStateRef.current, []);

    const captureEditableOwner = useCallback(() => {
        const owner = workspaceStateRef.current;
        return () => !exactMolecularAuthorityRef.current
            && workspaceStateRef.current.activeWorkspaceId === owner.activeWorkspaceId
            && workspaceStateRef.current.historyState === owner.historyState;
    }, []);

    const sequenceLoadControllerRef = useRef(createLatestAsyncResourceController());
    useEffect(() => () => sequenceLoadControllerRef.current.dispose(), []);
    const beginSequenceLoad = useCallback(() => sequenceLoadControllerRef.current.begin(), []);
    const isSequenceLoadCurrent = useCallback((token: number) => sequenceLoadControllerRef.current.isCurrent(token), []);

    const [activeDisplayStrand, setActiveDisplayStrand] = useState<NucleotideDisplayStrand>(() => sourceDisplayStrandForSequenceData(EMPTY_SEQUENCE));
    const sourceDisplayStrand = useMemo(
        () => sourceDisplayStrandForSequenceData(sequenceData),
        [sequenceData],
    );
    const handleDisplayStrandChange = useCallback((strand: NucleotideDisplayStrand) => {
        setActiveDisplayStrand(strand);
    }, []);

    const [workspaceViewModes, setWorkspaceViewModes] = useState<Record<string, ViewMode>>({});
    const viewMode: ViewMode = workspaceViewModes[activeWorkspaceId] ?? 'both';
    const setViewMode = useCallback((mode: ViewMode) => {
        setWorkspaceViewModes((current) => ({ ...current, [activeWorkspaceId]: mode }));
    }, [activeWorkspaceId]);

    useEffect(() => {
        setWorkspaceTabs((current) => current.map((tab) => (
            tab.id === activeWorkspaceId
                ? {
                    ...tab,
                    title: tab.exactMolecularRevision ? tab.title : (sequenceData.name || tab.title),
                    sequenceId: selectedSequenceId,
                    dirty: tab.exactMolecularRevision ? false : isDirty,
                    historyState,
                    sequenceType: sequenceData.sequenceType,
                }
                : tab
        )));
    }, [activeWorkspaceId, historyState, isDirty, selectedSequenceId, sequenceData.name, sequenceData.sequenceType]);

    useEffect(() => {
        if (visibility.translations && sequenceData.sequence && sequenceData.sequence.length > 100) {
            setDerivedTranslations(findOpenReadingFrames(sequenceData.sequence, 100, sequenceData.circular));
        } else {
            setDerivedTranslations([]);
        }
    }, [visibility.translations, sequenceData.circular, sequenceData.sequence]);

    const viewerSequenceData = useMemo(() => ({
        ...sequenceData,
        translations: derivedTranslations,
    }), [sequenceData, derivedTranslations]);

    useEffect(() => {
        if (sequenceData.sequenceType !== 'rna') {
            if (activePanel === 'rna') setActivePanel('view');
            setRnaStructureResult(null);
            setSelectedRnaTrackId(null);
            return;
        }
        if (rnaStructureResult && (rnaStructureResult.sequence !== sequenceData.sequence || rnaStructureResult.circular !== sequenceData.circular)) {
            setRnaStructureResult(null);
        }
    }, [activePanel, rnaStructureResult, sequenceData.circular, sequenceData.sequence, sequenceData.sequenceType]);

    const activeSavedPresent = activeWorkspace?.savedPresent;
    useEffect(() => {
        if (isExactMolecularAuthority) {
            setIsDirty(false);
            return;
        }
        if (activeSavedPresent) {
            setIsDirty(historyState.present !== activeSavedPresent);
        }
    }, [activeSavedPresent, historyState.present, isExactMolecularAuthority]);

    const activateWorkspaceImmediately = useCallback((workspaceId: string) => {
        const workspace = workspaceTabs.find((tab) => tab.id === workspaceId);
        if (!workspace) return;
        sequenceLoadControllerRef.current.begin();
        setMolecularQueryForWorkspace(workspace);
        setActiveWorkspaceId(workspaceId);
        setActiveDisplayStrand(sourceDisplayStrandForSequenceData(workspace.historyState.present));
        hydrate(workspace.historyState);
        setSelectedSequenceId(workspace.sequenceId);
        setIsDirty(workspace.exactMolecularRevision ? false : workspace.dirty);
        setSelection(null);
        setHighlightedRegions([]);
        setRnaStructureResult(null);
        setSelectedRnaTrackId(workspace.historyState.present.analysisTracks?.[0]?.id || null);
        if (workspace.exactMolecularRevision && !EXACT_REVISION_ALLOWED_PANELS.has(activePanel)) {
            setActivePanel('view');
        }
    }, [activePanel, hydrate, setMolecularQueryForWorkspace, workspaceTabs]);

    const openWorkspace = useCallback((nextSequence: SequenceData, options?: {
        sequenceId?: string | null;
        dirty?: boolean;
        label?: string;
    }) => {
        const sequenceId = options?.sequenceId || null;
        const tabId = sequenceId ? molecularWorkspaceId(sequenceId) : nextWorkspaceId();
        const nextHistory = createHistoryState(nextSequence, options?.label || 'Open workspace');
        const nextTab: WorkspaceTab = {
            id: tabId,
            title: nextSequence.name || 'Untitled',
            sequenceId,
            dirty: options?.dirty ?? false,
            historyState: nextHistory,
            sequenceType: nextSequence.sequenceType,
            exactMolecularRevision: null,
            savedPresent: (options?.dirty ?? false) ? null : nextHistory.present,
        };
        sequenceLoadControllerRef.current.begin();
        setMolecularQueryForWorkspace(nextTab);
        setWorkspaceTabs((current) => {
            const visible = current.filter((tab) => !isEmptyWorkspace(tab));
            return sequenceId ? upsertStableMolecularWorkspace(visible, nextTab) : [...visible, nextTab];
        });
        setActiveWorkspaceId(tabId);
        setActiveDisplayStrand(sourceDisplayStrandForSequenceData(nextSequence));
        hydrate(nextHistory);
        setSelectedSequenceId(sequenceId);
        setIsDirty(options?.dirty ?? false);
        setSelection(null);
        setHighlightedRegions([]);
        setRnaStructureResult(null);
        setSelectedRnaTrackId(nextSequence.analysisTracks?.[0]?.id || null);
    }, [hydrate, setMolecularQueryForWorkspace]);

    const openExactMolecularWorkspace = useCallback((revision: MolecularRevision, nextSequence: SequenceData) => {
        const tabId = molecularWorkspaceId(revision.sequence_id);
        const nextHistory = createHistoryState(nextSequence, `Open immutable revision ${revision.revision_number}`);
        setWorkspaceTabs((current) => upsertStableMolecularWorkspace(current.filter((tab) => !isEmptyWorkspace(tab)), {
            id: tabId,
            title: `${nextSequence.name} · r${revision.revision_number} (read-only)`,
            sequenceId: revision.sequence_id,
            dirty: false,
            historyState: nextHistory,
            sequenceType: nextSequence.sequenceType,
            exactMolecularRevision: revision,
            savedPresent: nextHistory.present,
        }));
        setActiveWorkspaceId(tabId);
        setActiveDisplayStrand(sourceDisplayStrandForSequenceData(nextSequence));
        hydrate(nextHistory);
        setSelectedSequenceId(revision.sequence_id);
        setIsDirty(false);
        setSelection(null);
        setHighlightedRegions([]);
        setRnaStructureResult(null);
        setSelectedRnaTrackId(nextSequence.analysisTracks?.[0]?.id || null);
        setActivePanel((current) => EXACT_REVISION_ALLOWED_PANELS.has(current) ? current : 'view');
    }, [hydrate]);

    const closeWorkspaceImmediately = useCallback((workspaceId: string) => {
        sequenceLoadControllerRef.current.begin();
        if (workspaceTabs.length === 1) {
            const emptyHistory = createHistoryState(EMPTY_SEQUENCE, 'Reset workspace');
            const emptyWorkspaceId = nextWorkspaceId();
            setWorkspaceTabs([{
                id: emptyWorkspaceId,
                title: EMPTY_SEQUENCE.name,
                sequenceId: null,
                dirty: false,
                historyState: emptyHistory,
                sequenceType: EMPTY_SEQUENCE.sequenceType,
                exactMolecularRevision: null,
                savedPresent: emptyHistory.present,
            }]);
            setActiveWorkspaceId(emptyWorkspaceId);
            setActiveDisplayStrand(sourceDisplayStrandForSequenceData(EMPTY_SEQUENCE));
            hydrate(emptyHistory);
            setSelectedSequenceId(null);
            setIsDirty(false);
            setSelection(null);
            setHighlightedRegions([]);
            setRnaStructureResult(null);
            setSelectedRnaTrackId(null);
            setMolecularQueryForWorkspace(null);
            return;
        }
        const currentIndex = workspaceTabs.findIndex((tab) => tab.id === workspaceId);
        const remaining = workspaceTabs.filter((tab) => tab.id !== workspaceId);
        setWorkspaceTabs(remaining);
        if (workspaceId === activeWorkspaceId) {
            const nextWorkspace = remaining[Math.max(0, currentIndex - 1)] || remaining[0];
            if (nextWorkspace) {
                setActiveWorkspaceId(nextWorkspace.id);
                setActiveDisplayStrand(sourceDisplayStrandForSequenceData(nextWorkspace.historyState.present));
                hydrate(nextWorkspace.historyState);
                setSelectedSequenceId(nextWorkspace.sequenceId);
                setIsDirty(nextWorkspace.exactMolecularRevision ? false : nextWorkspace.dirty);
                setSelection(null);
                setHighlightedRegions([]);
                setRnaStructureResult(null);
                setSelectedRnaTrackId(nextWorkspace.historyState.present.analysisTracks?.[0]?.id || null);
                setMolecularQueryForWorkspace(nextWorkspace);
            }
        }
    }, [activeWorkspaceId, hydrate, setMolecularQueryForWorkspace, workspaceTabs]);

    const discardActiveWorkspace = useCallback(() => {
        setWorkspaceTabs((current) => current.filter((tab) => tab.id !== activeWorkspaceId));
    }, [activeWorkspaceId]);

    const requestWorkspaceTransition = useCallback((
        description: string,
        execute: () => void,
        options?: { dirty?: boolean; workspaceId?: string; discard?: () => void },
    ) => {
        const dirty = options?.dirty ?? isDirty;
        if (!dirty) { execute(); return; }
        setWorkspaceTransitionError(null);
        setPendingWorkspaceTransition({
            description,
            workspaceId: options?.workspaceId ?? activeWorkspaceId,
            execute,
            discard: options?.discard,
        });
    }, [activeWorkspaceId, isDirty]);

    const selectedRnaEvidenceTrack = useMemo(
        () => viewerSequenceData.analysisTracks?.find((track) => track.id === selectedRnaTrackId) || null,
        [selectedRnaTrackId, viewerSequenceData.analysisTracks],
    );
    const alignmentTargets = useMemo(
        () => workspaceTabs
            .filter((tab) => tab.id !== activeWorkspaceId)
            .map((tab) => ({
                id: tab.id,
                label: tab.title,
                sequence: tab.historyState.present.sequence,
                circular: tab.historyState.present.circular,
                sequenceType: tab.historyState.present.sequenceType,
                sequenceId: tab.sequenceId,
                revisionId: tab.exactMolecularRevision?.revision_id ?? tab.historyState.present.currentRevisionId ?? null,
                isDirty: tab.dirty,
            }))
            .filter((target) => Boolean(target.sequence)),
        [activeWorkspaceId, workspaceTabs],
    );
    const workspaceSummaries = useMemo(
        () => workspaceTabs.map((tab) => ({
            id: tab.id,
            title: tab.title,
            sequenceId: tab.sequenceId,
            dirty: tab.dirty,
            sequenceType: tab.sequenceType,
            sequenceLength: tab.historyState.present.sequence.length,
        })),
        [workspaceTabs],
    );
    const showRnaStructureViewer = Boolean(sequenceData.sequenceType === 'rna' && activePanel === 'rna' && rnaStructureResult);

    return {
        selectedSequenceId, setSelectedSequenceId, visibility, setVisibility, activePanel, setActivePanel,
        selection, setSelection, highlightedRegions, setHighlightedRegions, isDirty, setIsDirty,
        pendingWorkspaceTransition, setPendingWorkspaceTransition, workspaceTransitionError, setWorkspaceTransitionError,
        workspaceRestoreNotice, setWorkspaceRestoreNotice, workspaceRestoreComplete, setWorkspaceRestoreComplete,
        colorPalette, setColorPalette, visibleFrames, setVisibleFrames,
        derivedTranslations, setDerivedTranslations, viewerSequenceData,
        rnaStructureResult, setRnaStructureResult, rnaDisplayMode, setRnaDisplayMode,
        selectedRnaTrackId, setSelectedRnaTrackId, selectedRnaEvidenceTrack, showRnaStructureViewer,
        sequenceData, setSequenceData, undo, redo, hydrate, historyState, historyJournal, canUndo, canRedo,
        workspaceTabs, setWorkspaceTabs, activeWorkspaceId, setActiveWorkspaceId, activeWorkspace,
        activeExactMolecularRevision, selectedExactMolecularRevision, isExactMolecularAuthority,
        isExactAuthorityNow, getLatestWorkspaceState, captureEditableOwner,
        beginSequenceLoad, isSequenceLoadCurrent,
        activeDisplayStrand, setActiveDisplayStrand, sourceDisplayStrand, handleDisplayStrandChange,
        workspaceViewModes, setWorkspaceViewModes, viewMode, setViewMode,
        activateWorkspaceImmediately, openWorkspace, openExactMolecularWorkspace,
        closeWorkspaceImmediately, discardActiveWorkspace, requestWorkspaceTransition,
        alignmentTargets, workspaceSummaries,
    };
}
