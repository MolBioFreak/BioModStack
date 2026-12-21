import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent as ReactKeyboardEvent, type MouseEvent as ReactMouseEvent } from 'react';
import {
    calculatePrimerTm,
    fetchMolecularRevision,
    type AssemblyFragmentInput,
    type ChooserItem,
    type PrimerTmSettings,
    type RelativeEdge,
} from '../../../lib/api';
import type { AutoAnnotateSettings } from '../AutoAnnotatePanel';
import { fragmentFromRevision, loadChooserFragment } from '../FragmentChooser';
import type { SelectionActionKind, SelectionFeatureInput, SelectionPrimerInput } from '../SelectionActionDialog';
import type { AnalysisTrack, Feature, Primer, SelectionInfo, VisibilityState } from '../types';
import { clearFeatureAnnotations } from '../utils/annotations';
import {
    fetchAnnotationSourceStatus,
    retrieveAddgeneAnnotationSource,
    retrieveNcbiAnnotationSource,
    type AnnotationSourceProvenance,
    type AnnotationSourceStatus,
} from '../utils/annotationSources';
import { moveMenuFocus, type MenuNavigationKey } from '../utils/focusManagement';
import { isSequenceAnnotation } from '../featureCatalog';
import { calculateGcPercent } from '../utils/nucleotides';
import {
    buildPrimerTmRequest,
    buildSelectionPrimer,
    createSelectionSnapshot,
    getPrimerHighlightRegions,
    prepareSelectionPrimer,
} from '../utils/selectionActions';
import { normalizeFeatureList, normalizeFeatureRecord } from '../utils/sequenceRecord';
import { buildQuickAddFeature, fetchAutoAnnotatedFeatures, prepareImportedAnnotations } from './annotationWorkflow';
import type { useMolecularQuery } from './useMolecularQuery';
import type { useWorkspaceTabs } from './useWorkspaceTabs';
import {
    EXACT_REVISION_ALLOWED_PANELS,
    type QuickAddMenuState,
    type SelectionActionState,
} from './workspaceHelpers';

interface UseWorkspaceEditingAndAnnotationsArgs {
    query: ReturnType<typeof useMolecularQuery>;
    tabs: ReturnType<typeof useWorkspaceTabs>;
    saveSequence: () => Promise<boolean>;
    primerTmSettings: PrimerTmSettings;
    onNotice?: (notice: { tone: 'info' | 'warning' | 'error'; message: string }) => void;
}

export function useWorkspaceEditingAndAnnotations({
    query,
    tabs,
    saveSequence,
    primerTmSettings,
    onNotice,
}: UseWorkspaceEditingAndAnnotationsArgs) {
    const [quickAddMenu, setQuickAddMenu] = useState<QuickAddMenuState | null>(null);
    const [quickAddInvokerEl, setQuickAddInvokerEl] = useState<HTMLDivElement | null>(null);
    const [selectionAction, setSelectionAction] = useState<SelectionActionState | null>(null);
    const [quickAddBusy, setQuickAddBusy] = useState<SelectionActionKind | null>(null);
    const [selectionActionError, setSelectionActionError] = useState<string | null>(null);
    const [isAnnotating, setIsAnnotating] = useState(false);
    const [showAnnotatePanel, setShowAnnotatePanel] = useState(false);
    const [annotationSourceStatus, setAnnotationSourceStatus] = useState<AnnotationSourceStatus | null>(null);
    const [digestAssemblyFragments, setDigestAssemblyFragments] = useState<AssemblyFragmentInput[] | null>(null);
    const exactAssemblySeedRef = useRef<string | null>(null);
    const chooserAbortRef = useRef<AbortController | null>(null);
    const relativeAbortRef = useRef<AbortController | null>(null);
    useEffect(() => () => {
        chooserAbortRef.current?.abort();
        relativeAbortRef.current?.abort();
    }, []);

    const { hasPcrRevisionQuery, setShowInputModal, approveMolecularOpenRequest, updateQueryParams } = query;
    const {
        sequenceData, setSequenceData, undo, redo, activePanel, setActivePanel,
        selection, setSelection, setVisibility, setHighlightedRegions, setIsDirty,
        selectedExactMolecularRevision, isExactMolecularAuthority, isExactAuthorityNow,
        captureEditableOwner, requestWorkspaceTransition,
    } = tabs;

    const handleVisibilityChange = useCallback((key: keyof VisibilityState) => {
        setVisibility(prev => ({ ...prev, [key]: !prev[key] }));
    }, [setVisibility]);

    const ensureCutSitesVisible = useCallback(() => {
        setVisibility((previous) => (previous.cutsites ? previous : { ...previous, cutsites: true }));
    }, [setVisibility]);

    const handleSelection = useCallback((sel: SelectionInfo) => {
        setSelection(sel);
    }, [setSelection]);

    const closeQuickAddMenu = useCallback(() => setQuickAddMenu(null), []);
    const closeQuickAddMenuAndRestoreFocus = useCallback(() => {
        setQuickAddMenu(null);
        window.requestAnimationFrame(() => quickAddInvokerEl?.focus({ preventScroll: true }));
    }, [quickAddInvokerEl]);

    const handleQuickAddMenuKeyDown = useCallback((event: ReactKeyboardEvent<HTMLDivElement>) => {
        if (event.key === 'Escape') { event.preventDefault(); closeQuickAddMenuAndRestoreFocus(); return; }
        if (!['ArrowDown', 'ArrowUp', 'Home', 'End', 'Tab'].includes(event.key)) return;
        const items = Array.from(event.currentTarget.querySelectorAll<HTMLButtonElement>('[role="menuitem"]:not(:disabled)'));
        if (items.length && moveMenuFocus(items, document.activeElement as HTMLButtonElement, event.key as MenuNavigationKey, event.shiftKey)) {
            event.preventDefault();
        }
    }, [closeQuickAddMenuAndRestoreFocus]);

    const closeSelectionAction = useCallback(() => {
        if (quickAddBusy) return;
        setSelectionAction(null);
        setSelectionActionError(null);
    }, [quickAddBusy]);

    const handleViewerContextMenu = useCallback((event: ReactMouseEvent<HTMLDivElement> | ReactKeyboardEvent<HTMLDivElement>) => {
        if (isExactAuthorityNow()) return;
        event.preventDefault();
        event.stopPropagation();
        const bounds = event.currentTarget.getBoundingClientRect();
        const isPointerPosition = 'clientX' in event && event.clientX > 0 && event.clientY > 0;
        setQuickAddInvokerEl(event.currentTarget);
        setQuickAddMenu({
            x: isPointerPosition ? event.clientX : bounds.left + Math.min(bounds.width / 2, 320),
            y: isPointerPosition ? event.clientY : bounds.top + Math.min(bounds.height / 2, 240),
            snapshot: createSelectionSnapshot(selection, sequenceData.sequence, sequenceData.circular),
        });
    }, [isExactAuthorityNow, selection, sequenceData.circular, sequenceData.sequence]);

    const openSelectionAction = useCallback((action: SelectionActionKind) => {
        if (isExactAuthorityNow() || !quickAddMenu?.snapshot) return;
        setSelectionAction({ action, snapshot: quickAddMenu.snapshot });
        setSelectionActionError(null);
        setQuickAddMenu(null);
    }, [isExactAuthorityNow, quickAddMenu]);

    const handleAddFeature = useCallback((feature: Feature) => {
        if (isExactAuthorityNow()) return;
        setSequenceData((current) => ({
            ...current,
            features: normalizeFeatureList([...current.features, normalizeFeatureRecord(feature, feature.id)]),
        }));
        setIsDirty(true);
    }, [isExactAuthorityNow, setIsDirty, setSequenceData]);

    const handleRemoveFeature = useCallback((featureId: string) => {
        if (isExactAuthorityNow()) return;
        setSequenceData((current) => ({ ...current, features: current.features.filter(f => f.id !== featureId) }));
        setIsDirty(true);
    }, [isExactAuthorityNow, setIsDirty, setSequenceData]);

    const handleUpdateFeature = useCallback((updatedFeature: Feature) => {
        if (isExactAuthorityNow()) return;
        setSequenceData((current) => ({
            ...current,
            features: normalizeFeatureList(current.features.map(f =>
                f.id === updatedFeature.id ? normalizeFeatureRecord(updatedFeature, updatedFeature.id) : f,
            )),
        }));
        setIsDirty(true);
    }, [isExactAuthorityNow, setIsDirty, setSequenceData]);

    const handleAddFeatures = useCallback((newFeatures: Feature[]) => {
        if (isExactAuthorityNow() || newFeatures.length === 0) return;
        setSequenceData((current) => ({ ...current, features: normalizeFeatureList([...current.features, ...newFeatures]) }));
        setIsDirty(true);
    }, [isExactAuthorityNow, setIsDirty, setSequenceData]);

    const handleRemoveFeatures = useCallback((ids: string[]) => {
        if (isExactAuthorityNow() || !ids.length) return;
        const removed = new Set(ids);
        setSequenceData((current) => ({ ...current, features: current.features.filter((feature) => !removed.has(feature.id)) }), 'Remove selected features');
        setIsDirty(true);
    }, [isExactAuthorityNow, setIsDirty, setSequenceData]);

    const handleAddPrimer = useCallback((primer: Primer) => {
        if (isExactAuthorityNow()) return;
        setSequenceData((current) => ({ ...current, primers: [...(current.primers || []), primer] }));
        setIsDirty(true);
    }, [isExactAuthorityNow, setIsDirty, setSequenceData]);

    const handleAddPrimers = useCallback((primers: Primer[]) => {
        if (isExactAuthorityNow() || !primers.length) return;
        setSequenceData((current) => ({ ...current, primers: [...(current.primers || []), ...primers] }), 'Add primer pair');
        setIsDirty(true);
    }, [isExactAuthorityNow, setIsDirty, setSequenceData]);

    const handleRemovePrimer = useCallback((primerId: string) => {
        if (isExactAuthorityNow()) return;
        setSequenceData((current) => ({ ...current, primers: (current.primers || []).filter(p => p.id !== primerId) }));
        setIsDirty(true);
    }, [isExactAuthorityNow, setIsDirty, setSequenceData]);

    const handleAnalysisTracksChange = useCallback((tracks: AnalysisTrack[]) => {
        if (isExactAuthorityNow()) return;
        setSequenceData((current) => ({ ...current, analysisTracks: tracks }));
        setIsDirty(true);
    }, [isExactAuthorityNow, setIsDirty, setSequenceData]);

    useEffect(() => {
        if (!isExactMolecularAuthority) return;
        setActivePanel((current) => EXACT_REVISION_ALLOWED_PANELS.has(current) ? current : 'view');
        setShowAnnotatePanel(false);
        setShowInputModal(false);
        setQuickAddMenu(null);
        setSelectionAction(null);
        setSelectionActionError(null);
        setIsDirty(false);
    }, [isExactMolecularAuthority, setActivePanel, setIsDirty, setShowInputModal]);

    useEffect(() => {
        if (hasPcrRevisionQuery && !isExactMolecularAuthority) setActivePanel('pcr');
    }, [hasPcrRevisionQuery, isExactMolecularAuthority, setActivePanel]);

    useEffect(() => {
        if (!showAnnotatePanel) return;
        let cancelled = false;
        setAnnotationSourceStatus(null);
        void fetchAnnotationSourceStatus()
            .then((status) => { if (!cancelled) setAnnotationSourceStatus(status); })
            .catch(() => { if (!cancelled) setAnnotationSourceStatus({ ncbi: { available: true }, addgene: { available: false } }); });
        return () => { cancelled = true; };
    }, [showAnnotatePanel]);

    useEffect(() => {
        if (activePanel !== 'assembly' || !selectedExactMolecularRevision) { exactAssemblySeedRef.current = null; return; }
        if (exactAssemblySeedRef.current === selectedExactMolecularRevision.revision_id) return;
        exactAssemblySeedRef.current = selectedExactMolecularRevision.revision_id;
        setDigestAssemblyFragments([fragmentFromRevision(selectedExactMolecularRevision)]);
    }, [activePanel, selectedExactMolecularRevision]);

    const notify = useCallback((tone: 'info' | 'warning' | 'error', message: string) => {
        if (onNotice) {
            onNotice({ tone, message });
        } else {
            tabs.setWorkspaceRestoreNotice(message);
        }
    }, [onNotice, tabs]);

    const addChooserFragment = useCallback((fragment: AssemblyFragmentInput) => {
        setDigestAssemblyFragments((current) => [...(current ?? []), fragment]);
        setActivePanel('assembly');
    }, [setActivePanel]);
    const onAddChooserFragment = useCallback(async (item: ChooserItem) => {
        chooserAbortRef.current?.abort();
        const controller = new AbortController();
        chooserAbortRef.current = controller;
        const fragment = await loadChooserFragment(item);
        if (controller.signal.aborted) return;
        addChooserFragment(fragment);
    }, [addChooserFragment]);
    const useRelativeInAssembly = useCallback(async (edge: RelativeEdge) => {
        relativeAbortRef.current?.abort();
        const controller = new AbortController();
        relativeAbortRef.current = controller;
        const revision = await fetchMolecularRevision(edge.document_id, edge.revision_id);
        if (controller.signal.aborted) return;
        addChooserFragment(fragmentFromRevision(revision));
    }, [addChooserFragment]);
    const openRelativeForPanel = useCallback((edge: RelativeEdge, panel: 'digest' | 'pcr' | 'edit') => {
        requestWorkspaceTransition('open a related molecule', () => {
            setActivePanel(panel);
            approveMolecularOpenRequest({ kind: 'exact', sequenceId: edge.document_id, revisionId: edge.revision_id });
            updateQueryParams({ molbio_sequence_id: edge.document_id, molbio_revision_id: edge.revision_id });
        });
    }, [approveMolecularOpenRequest, requestWorkspaceTransition, setActivePanel, updateQueryParams]);

    const handleAutoAnnotate = useCallback(() => { if (!isExactAuthorityNow()) setShowAnnotatePanel(true); }, [isExactAuthorityNow]);
    const clearAnnotations = useCallback(() => {
        if (isExactAuthorityNow()) return;
        const featureCount = sequenceData.features.filter(isSequenceAnnotation).length;
        if (featureCount === 0) return;
        setSequenceData(clearFeatureAnnotations(sequenceData), `Clear ${featureCount} feature annotations`);
        setIsDirty(true);
    }, [isExactAuthorityNow, sequenceData, setIsDirty, setSequenceData]);

    const importAnnotationsFromFile = useCallback(async (file: File, publishedSource?: AnnotationSourceProvenance): Promise<string> => {
        const ownsCompletion = captureEditableOwner();
        if (isExactAuthorityNow()) throw new Error('Exact immutable molecular revisions are read-only. Open the current editable projection before importing annotations.');
        if (!sequenceData.sequence) throw new Error('Open a construct before importing annotations.');
        if (sequenceData.features.some(isSequenceAnnotation)) {
            throw new Error('This construct already has existing feature annotations. Use Clear all feature annotations before importing a published annotation set; source sets are never silently merged.');
        }
        const { features, summary } = await prepareImportedAnnotations(file, sequenceData, publishedSource);
        if (isExactAuthorityNow()) throw new Error('Exact immutable molecular revision authority opened before annotation import completed; no local annotations were changed.');
        if (!ownsCompletion()) throw new Error('Workspace changed during annotation import; no annotations applied.');
        setSequenceData({ ...sequenceData, features }, `Import ${features.length} annotations from ${file.name}`);
        setIsDirty(true);
        return summary;
    }, [captureEditableOwner, isExactAuthorityNow, sequenceData, setIsDirty, setSequenceData]);

    const retrieveNcbiAnnotations = useCallback(async (accession: string): Promise<string> => {
        const ownsCompletion = captureEditableOwner();
        const retrieved = await retrieveNcbiAnnotationSource(accession);
        if (!ownsCompletion()) throw new Error('Workspace changed during annotation retrieval; no annotations applied.');
        return importAnnotationsFromFile(retrieved.file, retrieved.source);
    }, [captureEditableOwner, importAnnotationsFromFile]);

    const retrieveAddgeneAnnotations = useCallback(async (plasmidId: string): Promise<string> => {
        const ownsCompletion = captureEditableOwner();
        const retrieved = await retrieveAddgeneAnnotationSource(plasmidId);
        if (!ownsCompletion()) throw new Error('Workspace changed during annotation retrieval; no annotations applied.');
        return importAnnotationsFromFile(retrieved.file, retrieved.source);
    }, [captureEditableOwner, importAnnotationsFromFile]);

    const runAutoAnnotate = useCallback(async (settings: AutoAnnotateSettings) => {
        const ownsCompletion = captureEditableOwner();
        if (isExactAuthorityNow() || !sequenceData.sequence) return;
        if (sequenceData.sequenceType === 'rna') {
            notify('warning', 'Auto-annotation currently targets plasmid-centric DNA constructs. RNA feature annotation needs a separate database pass.');
            return;
        }
        setShowAnnotatePanel(false);
        setIsAnnotating(true);
        try {
            const result = await fetchAutoAnnotatedFeatures(sequenceData, settings);
            if (!result) {
                notify('info', 'No features detected matching your criteria.');
                return;
            }
            if (isExactAuthorityNow()) throw new Error('Exact immutable molecular revision authority opened before auto-annotation completed; no local features were changed.');
            if (!ownsCompletion()) throw new Error('Workspace changed during auto-annotation; no annotations applied.');
            setSequenceData({ ...sequenceData, features: result.mergedFeatures });
            setIsDirty(true);
            const skippedMsg = result.skippedCount > 0 ? ` (${result.skippedCount} duplicates skipped)` : '';
            notify('info', `Added ${result.addedCount} new features!${skippedMsg} ${result.message}`);
        } catch (err) {
            console.error('Auto-annotation failed:', err);
            notify('error', `Auto-annotation failed: ${err instanceof Error ? err.message : 'Unknown error'}`);
        } finally {
            setIsAnnotating(false);
        }
    }, [captureEditableOwner, isExactAuthorityNow, notify, sequenceData, setIsDirty, setSequenceData]);

    useEffect(() => {
        const handleKeyDown = (e: KeyboardEvent) => {
            if (isExactMolecularAuthority) {
                if ((e.metaKey || e.ctrlKey) && (e.key === 'z' || e.key === 's')) e.preventDefault();
                return;
            }
            if ((e.metaKey || e.ctrlKey) && e.key === 'z') {
                e.preventDefault();
                if (e.shiftKey) redo();
                else undo();
            }
            if ((e.metaKey || e.ctrlKey) && e.key === 's') {
                e.preventDefault();
                void saveSequence();
            }
        };
        window.addEventListener('keydown', handleKeyDown);
        return () => window.removeEventListener('keydown', handleKeyDown);
    }, [isExactMolecularAuthority, redo, saveSequence, undo]);

    useEffect(() => {
        if (!quickAddMenu) return;
        const handleKeyDown = (event: KeyboardEvent) => { if (event.key === 'Escape') closeQuickAddMenu(); };
        window.addEventListener('keydown', handleKeyDown);
        return () => window.removeEventListener('keydown', handleKeyDown);
    }, [closeQuickAddMenu, quickAddMenu]);

    const selectionSnapshot = useMemo(
        () => createSelectionSnapshot(selection, sequenceData.sequence, sequenceData.circular),
        [selection, sequenceData.circular, sequenceData.sequence],
    );
    const selectionLength = selectionSnapshot?.length ?? 0;
    const hasRangeSelection = Boolean(selectionSnapshot);
    const selectionCoordinateLabel = selectionSnapshot?.coordinateLabel ?? 'No selection';

    const handleQuickAddPrimer = useCallback(async (input: SelectionPrimerInput) => {
        const ownsCompletion = captureEditableOwner();
        if (isExactAuthorityNow() || !selectionAction || selectionAction.action === 'feature') return;
        const { action: operation, snapshot } = selectionAction;
        setQuickAddBusy(operation);
        setSelectionActionError(null);
        try {
            const preparedPrimer = prepareSelectionPrimer(snapshot, operation === 'reverse_primer' ? 'reverse' : 'forward', sequenceData.sequenceType);
            const tmResult = (await calculatePrimerTm(buildPrimerTmRequest(preparedPrimer, primerTmSettings))).data[0] ?? null;
            const primer = buildSelectionPrimer({
                id: `primer_${Date.now().toString(36)}_${preparedPrimer.strand === 1 ? 'f' : 'r'}`,
                name: input.name, notes: input.notes, snapshot, prepared: preparedPrimer,
                tm: tmResult?.tm ?? undefined, gcPercent: tmResult?.gc_percent ?? calculateGcPercent(preparedPrimer.sequence),
                tmAlgorithm: tmResult?.algorithm, tmSaltCorrection: tmResult?.salt_correction, tmSettings: primerTmSettings,
            });
            if (isExactAuthorityNow() || !ownsCompletion()) { setQuickAddBusy(null); return; }
            handleAddPrimer(primer);
            setHighlightedRegions(getPrimerHighlightRegions(
                primer, preparedPrimer.strand === 1 ? '#22c55e' : '#ef4444', primer.name,
                sequenceData.sequence.length, sequenceData.circular,
            ));
            setSelectionAction(null);
            setQuickAddBusy(null);
        } catch (err) {
            console.error('Failed to add primer from selection:', err);
            setSelectionActionError(`Failed to add primer: ${err instanceof Error ? err.message : 'Unknown error'}`);
            setQuickAddBusy(null);
        }
    }, [captureEditableOwner, handleAddPrimer, isExactAuthorityNow, primerTmSettings, selectionAction, sequenceData.circular, sequenceData.sequence.length, sequenceData.sequenceType, setHighlightedRegions]);

    const handleQuickAddFeature = useCallback((input: SelectionFeatureInput) => {
        if (isExactAuthorityNow() || !selectionAction || selectionAction.action !== 'feature') return;
        setQuickAddBusy('feature');
        setSelectionActionError(null);
        const feature = buildQuickAddFeature(selectionAction.snapshot, input);
        handleAddFeature(feature);
        setHighlightedRegions((feature.segments?.length ? feature.segments : [{ start: feature.start, end: feature.end }]).map((segment) => ({
            start: segment.start, end: segment.end, color: feature.color || '#6b7280', label: feature.name,
        })));
        setSelectionAction(null);
        setQuickAddBusy(null);
    }, [handleAddFeature, isExactAuthorityNow, selectionAction, setHighlightedRegions]);

    return {
        quickAddMenu, quickAddInvokerEl,
        selectionAction, quickAddBusy, selectionActionError,
        closeQuickAddMenuAndRestoreFocus, handleQuickAddMenuKeyDown, closeSelectionAction,
        handleViewerContextMenu, openSelectionAction,
        handleVisibilityChange, ensureCutSitesVisible, handleSelection,
        handleAddFeature, handleRemoveFeature, handleUpdateFeature, handleAddFeatures, handleRemoveFeatures,
        handleAddPrimer, handleAddPrimers, handleRemovePrimer, handleAnalysisTracksChange,
        isAnnotating, showAnnotatePanel, setShowAnnotatePanel, annotationSourceStatus,
        handleAutoAnnotate, clearAnnotations, importAnnotationsFromFile, retrieveNcbiAnnotations,
        retrieveAddgeneAnnotations, runAutoAnnotate,
        digestAssemblyFragments, setDigestAssemblyFragments,
        onAddChooserFragment, useRelativeInAssembly, openRelativeForPanel,
        selectionLength, hasRangeSelection, selectionCoordinateLabel,
        handleQuickAddPrimer, handleQuickAddFeature,
    };
}
