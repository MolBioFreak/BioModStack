import {
    MolstarDirectAdapter,
    MolstarDirectAdapterCancelledError,
    type MolstarDirectPresentation,
    type MolstarDirectQuery,
} from '../adapters/MolstarDirectAdapter';
import type { StructureComponentType, StructurePresentationQuery, StructureScenePresentation } from '../contracts/scenePresentation.js';
import type { StructureSceneState } from '../contracts/sceneState.js';
import type { MDPlaybackState, MDSourceFrameRef } from '../contracts/mdTrajectory.js';
import type { SpatialVolumeDescriptorV1, VolumePresentationStateV1, VolumeRegistrationV1, VolumeSegmentationV1 } from '../contracts/spatialVolumes.js';
import type { AtomRef, ResidueRef } from '../contracts/structureIdentity.js';
import {
    viewerCancelled,
    viewerError,
    viewerOk,
    type ViewerResult,
} from '../contracts/viewerResults.js';
import type { EngineResidueClick, MolstarEngineAdapter, MolstarEngineDiagnostics } from './MolstarEngineAdapter.js';
import { reconcileSceneState } from './sceneReconciler.js';
import { documentsForDirectMolstar } from './directSceneDocuments.js';

const toDirectQuery = (query: StructurePresentationQuery): MolstarDirectQuery => ({
    document_id: query.documentId,
    entity_id: query.entityId,
    struct_asym_id: query.labelAsymId,
    auth_asym_id: query.authAsymId,
    start_residue_number: query.startLabelSeqId,
    end_residue_number: query.endLabelSeqId,
    start_auth_residue_number: query.startAuthSeqId,
    end_auth_residue_number: query.endAuthSeqId,
    auth_ins_code_id: query.insertionCode ?? undefined,
    atoms: query.labelAtomIds,
    auth_atoms: query.authAtomIds,
    alt_loc_id: query.altLoc,
    component_types: query.componentTypes,
    color: query.color ?? undefined,
    focus: query.focus,
    tooltip: query.tooltip,
    opacity: query.opacity,
});

const STRUCTURE_COMPONENT_TYPES: readonly StructureComponentType[] = ['protein', 'dna', 'rna', 'ligand', 'glycan', 'ion', 'water', 'unknown'];

export const toDirectPresentation = (state: StructureSceneState): MolstarDirectPresentation => {
    const visibleTypes = state.presentation?.filters?.entityTypes;
    const visible = new Set(visibleTypes ?? STRUCTURE_COMPONENT_TYPES);
    const hiddenTypes = visibleTypes === undefined
        ? []
        : STRUCTURE_COMPONENT_TYPES.filter((componentType) => !visible.has(componentType));
    const activeLayer = [...(state.presentation?.layers ?? [])].sort((left, right) => right.order - left.order)[0];
    const colorQueries = activeLayer && !activeLayer.visible ? [] : (state.presentation?.colorQueries ?? []);
    const chainLabels = (state.presentation as (StructureScenePresentation & { chainLabels?: Readonly<Record<string, string>> }) | undefined)?.chainLabels;
    return {
        selectionSelections: state.presentation?.selection?.flatMap(set => set.residues.map(residue => toDirectQuery({
            documentId: residue.documentId, entityId: residue.entityId,
            labelAsymId: residue.labelAsymId, authAsymId: residue.authAsymId,
            startLabelSeqId: residue.labelSeqId, endLabelSeqId: residue.labelSeqId,
            startAuthSeqId: residue.authSeqId, endAuthSeqId: residue.authSeqId,
            insertionCode: residue.insertionCode,
            labelAtomIds: (residue as AtomRef).labelAtomId ? [(residue as AtomRef).labelAtomId!] : undefined,
            authAtomIds: (residue as AtomRef).authAtomId ? [(residue as AtomRef).authAtomId!] : undefined,
            altLoc: residue.altLoc,
        }))),
        colorSelections: colorQueries.map((query) => toDirectQuery({
            ...query,
            ...(activeLayer?.visible ? { opacity: activeLayer.opacity } : {}),
        })),
        tooltipSelections: state.presentation?.tooltipQueries?.map(toDirectQuery) ?? [],
        hiddenSelections: [
            ...(state.presentation?.hiddenQueries?.map(toDirectQuery) ?? []),
            ...(hiddenTypes.length > 0 ? [{ component_types: hiddenTypes }] : []),
        ],
        representations: state.presentation?.representations,
        nonSelectedColor: state.presentation?.nonSelectedColor,
        hiddenDocumentIds: state.presentation?.hiddenDocumentIds,
        showMolecularSurface: state.presentation?.showMolecularSurface,
        surfaceOpacity: state.presentation?.surfaceOpacity,
        residueColorTrack: state.presentation?.residueColorTrack,
        documentUniformColors: state.presentation?.documentUniformColors,
        ...(chainLabels !== undefined ? { chainLabels } : {}),
    };
};

export class MolstarDirectSceneEngineAdapter implements MolstarEngineAdapter {
    private readonly adapter: MolstarDirectAdapter;

    constructor(adapter: MolstarDirectAdapter) {
        this.adapter = adapter;
    }

    getMeasurementResults() { return this.adapter.getMeasurementResults(); }
    subscribeMeasurementResults(handler: () => void) { return this.adapter.subscribeMeasurementResults(handler); }
    getExactAtomSelections() { return this.adapter.getExactAtomSelections(); }
    getEntityType(residue: ResidueRef) { return this.adapter.getEntityType(residue); }
    setChainLabels(chainLabels?: Readonly<Record<string, string>> | null) { this.adapter.setChainLabels(chainLabels); }
    getInterfaceResidues(cutoffAngstrom = 4.5) { return this.adapter.getInterfaceResidues(cutoffAngstrom); }

    subscribeResidueClicks(handler: (click: EngineResidueClick) => void): () => void {
        let active = true;
        this.adapter.setResidueClickHandler((click) => {
            if (!active) return;
            handler({
                engineGeneration: click.sceneGeneration,
                residue: {
                    documentId: click.documentId,
                    labelAsymId: click.labelAsymId,
                    authAsymId: click.authAsymId,
                    labelSeqId: click.labelSeqId,
                    authSeqId: click.authSeqId,
                    insertionCode: click.insertionCode,
                },
            });
        });
        return () => {
            active = false;
            this.adapter.setResidueClickHandler(undefined);
        };
    }

    diagnostics(): MolstarEngineDiagnostics {
        const value = this.adapter.diagnostics;
        return {
            engineName: 'molstar', engineVersion: '4.5.0', wrapper: 'bms-direct',
            disposed: value.disposed, structureCount: value.structureCount,
            completedSceneGeneration: value.completedSceneGeneration,
            measurementCount: value.measurementCount, hasCanvas3d: value.hasCanvas3d,
        };
    }

    async loadScene(state: StructureSceneState, signal: AbortSignal): Promise<ViewerResult<void>> {
        if (signal.aborted) return viewerCancelled('Scene load was cancelled before translation');
        const documents = state.molecularDynamics?.playbackCapability.supported
            ? viewerOk([])
            : documentsForDirectMolstar(state);
        if (documents.status !== 'ok') return documents;
        try {
            await this.adapter.loadScene(documents.value, state);
            if (state.molecularDynamics?.playbackCapability.supported) {
                const loaded = await this.adapter.loadMolecularDynamics(state.molecularDynamics);
                if (loaded.status !== 'ok') return loaded;
                const selectedFrame = state.molecularDynamics.playback.selectedFrame;
                if (selectedFrame) {
                    const selected = await this.adapter.selectMolecularDynamicsDisplayFrame(selectedFrame.displayFrame);
                    if (selected.status !== 'ok') return selected;
                }
            }
            if (signal.aborted) return viewerCancelled('Scene load was cancelled after engine reconciliation');
            return viewerOk(undefined);
        } catch (error) {
            if (signal.aborted || error instanceof MolstarDirectAdapterCancelledError) {
                return viewerCancelled('Scene load was superseded or cancelled');
            }
            return viewerError(error);
        }
    }

    async reconcileScene(
        previous: StructureSceneState | undefined,
        next: StructureSceneState,
        signal: AbortSignal,
    ): Promise<ViewerResult<void>> {
        const reconciliation = reconcileSceneState(previous, next);
        const documentsReloaded = reconciliation.documentsChanged || reconciliation.activeDocumentChanged || reconciliation.collectionChanged;
        if (documentsReloaded) {
            const loaded = await this.loadScene(next, signal);
            if (loaded.status !== 'ok') return loaded;
        }
        if (signal.aborted) return viewerCancelled('Scene reconciliation was cancelled');
        const previousPlayback = previous?.molecularDynamics;
        const needsMolecularDynamicsLoad = !documentsReloaded
            && reconciliation.molecularDynamicsChanged
            && next.molecularDynamics?.playbackCapability.supported === true
            && (previousPlayback?.playbackCapability.supported !== true
                || previousPlayback.activeReplica !== next.molecularDynamics.activeReplica);
        if (needsMolecularDynamicsLoad) {
            const loaded = await this.adapter.loadMolecularDynamics(next.molecularDynamics);
            if (loaded.status !== 'ok') return loaded;
        }
        if (!documentsReloaded && reconciliation.molecularDynamicsChanged
            && next.molecularDynamics?.playbackCapability.supported) {
            const selectedFrame = next.molecularDynamics.playback.selectedFrame;
            if (selectedFrame) {
                const selected = await this.adapter.selectMolecularDynamicsDisplayFrame(
                    selectedFrame.displayFrame,
                );
                if (selected.status !== 'ok') return selected;
            }
        }
        const prevChainLabels = (previous?.presentation as (StructureScenePresentation & { chainLabels?: Readonly<Record<string, string>> }) | undefined)?.chainLabels;
        const nextChainLabels = (next.presentation as (StructureScenePresentation & { chainLabels?: Readonly<Record<string, string>> }) | undefined)?.chainLabels;
        const chainLabelsChanged = JSON.stringify(prevChainLabels ?? null) !== JSON.stringify(nextChainLabels ?? null);
        if (documentsReloaded || reconciliation.representationChanged || reconciliation.presentationChanged || reconciliation.layerChanged
            || reconciliation.selectionChanged || reconciliation.filterChanged || chainLabelsChanged) {
            try {
                const presentation = toDirectPresentation(next);
                await this.adapter.applyPresentation({
                    ...presentation,
                    // Captured styles are not the owner of later native edits.
                    representations: documentsReloaded || reconciliation.representationChanged
                        ? presentation.representations : undefined,
                });
            } catch (error) {
                if (signal.aborted || error instanceof MolstarDirectAdapterCancelledError) {
                    return viewerCancelled('Presentation reconciliation was superseded or cancelled');
                }
                return viewerError(error);
            }
        }
        if (signal.aborted) return viewerCancelled('Scene reconciliation was cancelled after presentation');
        if (reconciliation.cameraChanged && next.presentation?.camera) {
            const camera = this.adapter.applyCamera(next.presentation.camera);
            if (camera.status !== 'ok') return camera;
        }
        if (documentsReloaded || reconciliation.measurementChanged) {
            const measurements = await this.adapter.setMeasurements(next.presentation?.measurements ?? []);
            if (measurements.status !== 'ok') return measurements;
        }
        return viewerOk(undefined);
    }

    async dispose(): Promise<void> {
        this.adapter.dispose();
    }

    async loadVolume(descriptor: SpatialVolumeDescriptorV1, signal: AbortSignal): Promise<ViewerResult<void>> {
        return this.adapter.loadVolume(descriptor, signal);
    }

    async setVolumePresentation(state: VolumePresentationStateV1, signal: AbortSignal): Promise<ViewerResult<void>> {
        return this.adapter.setVolumePresentation(state, signal);
    }

    async removeVolume(volumeId: string, signal: AbortSignal): Promise<ViewerResult<void>> {
        return this.adapter.removeVolume(volumeId, signal);
    }

    async applyVolumeRegistration(registration: VolumeRegistrationV1, signal: AbortSignal): Promise<ViewerResult<void>> {
        return this.adapter.applyVolumeRegistration(registration, signal);
    }

    async applyVolumeSegmentation(segmentation: VolumeSegmentationV1, signal: AbortSignal): Promise<ViewerResult<void>> {
        return this.adapter.applyVolumeSegmentation(segmentation, signal);
    }

    capturePresentation(): ViewerResult<StructureScenePresentation> {
        return this.adapter.capturePresentation();
    }

    async capturePng(signal: AbortSignal): Promise<ViewerResult<Blob>> {
        return this.adapter.capturePng(signal);
    }

    async exportSelectionMmcif(signal: AbortSignal): Promise<ViewerResult<Blob>> {
        return this.adapter.exportSelectionMmcif(signal);
    }

    getCanvasElement(): ViewerResult<HTMLCanvasElement> {
        return this.adapter.getCanvasElement();
    }

    async selectMDSourceFrame(frame: MDSourceFrameRef, signal: AbortSignal): Promise<ViewerResult<void>> {
        if (signal.aborted) return viewerCancelled('MD frame selection was cancelled');
        return this.adapter.selectMolecularDynamicsDisplayFrame(frame.displayFrame);
    }

    async setMDPlayback(playback: MDPlaybackState, signal: AbortSignal): Promise<ViewerResult<void>> {
        if (signal.aborted) return viewerCancelled('MD playback update was cancelled');
        return this.adapter.setMolecularDynamicsPlayback(playback);
    }
}
