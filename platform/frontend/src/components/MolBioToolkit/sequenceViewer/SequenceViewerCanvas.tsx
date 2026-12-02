import { useRef } from 'react';
import { SeqViz } from 'seqviz';
import '../SequenceViewer.css';
import { CIRCULAR_CAPTION_MAX, circularCaptionName, isSeqVizRenderTarget } from './geometry';
import {
    LinearProjectionViews,
    NickingMapOverlay,
    RestrictionGroupDetailsDialog,
    TouchRotationControls,
} from './SequenceViewerOverlays';
import type { SequenceViewerProps } from './types';
import { useSequenceViewerController } from './useSequenceViewerController';

export function SequenceViewer(props: SequenceViewerProps) {
    const { sequenceData, visibility, searchQuery, onSearch, onContextMenu, className } = props;
    const viewerRef = useRef<HTMLDivElement | null>(null);
    const nickingOverlayRef = useRef<SVGSVGElement | null>(null);
    const ctrl = useSequenceViewerController(props, viewerRef, nickingOverlayRef);
    const projectionMode = ctrl.resolvedViewerMode === 'linear' ? null : ctrl.resolvedViewerMode;

    return (
        <div
            ref={viewerRef}
            className={`sequence-viewer ${className || ''}`}
            data-ring-bases={ctrl.mapSettings.showRingBases ? 'true' : undefined}
            data-hide-linear-break={ctrl.mapSettings.showLinearBreak ? undefined : 'true'}
            style={{
                height: '100%',
                width: '100%',
                position: 'relative',
                overflowY: ctrl.resolvedViewerMode === 'both' ? 'auto' : 'hidden',
            }}
            tabIndex={0}
            aria-label="Molecular sequence viewer. Use Shift+F10 or the Menu key for selection actions."
            onContextMenu={onContextMenu}
            onWheelCapture={(event) => {
                const target = event.target;
                if (target instanceof Element && target.closest('.la-vz-viewer-circular')) {
                    ctrl.trackCircularRotation(event.deltaY);
                }
            }}
            onKeyDown={(event) => {
                if ((event.shiftKey && event.key === 'F10') || event.key === 'ContextMenu') {
                    onContextMenu?.(event);
                }
            }}
            onPointerDownCapture={ctrl.handlePointerDownCapture}
            onMouseDownCapture={ctrl.handleMouseDownCapture}
            onDragStartCapture={event => {
                if (isSeqVizRenderTarget(event.target)) event.preventDefault();
            }}
            onMouseMoveCapture={ctrl.handleMouseMoveCapture}
            onPointerUpCapture={ctrl.finishPointerSelection}
            onPointerCancelCapture={ctrl.cancelPointerSelection}
        >
            {ctrl.showTouchRotationControls && (
                <TouchRotationControls onRotate={ctrl.handleRotatePlasmid} />
            )}
            <SeqViz
                key={`${ctrl.viewerSequenceKey}:selection-reset-${ctrl.selectionResetVersion}`}
                children={!sequenceData.circular && projectionMode
                    ? (native) => <LinearProjectionViews native={native} mode={projectionMode} />
                    : undefined}
                name={circularCaptionName(
                    sequenceData.name,
                    ctrl.viewerSize.width > 0
                        ? Math.floor(((ctrl.resolvedViewerMode === 'both' ? ctrl.viewerSize.width / 2 : ctrl.viewerSize.width) - 24) / 7.8)
                        : CIRCULAR_CAPTION_MAX,
                )}
                seq={ctrl.displaySequence}
                seqType={ctrl.seqVizSeqType}
                annotations={ctrl.annotations}
                translations={ctrl.translations}
                enzymes={[]}
                viewer={ctrl.resolvedViewerMode}
                showComplement={visibility.reverseComplement}
                rotateOnScroll
                disableExternalFonts
                zoom={{ linear: ctrl.mapSettings.linearZoom }}
                bpColors={ctrl.activePaletteColors}
                onSelection={ctrl.handleSeqVizSelection}
                search={searchQuery ? { query: searchQuery, mismatch: 0 } : undefined}
                onSearch={onSearch}
                highlights={ctrl.mergedHighlightedRegions}
                style={{ height: '100%', width: '100%' }}
            />
            {ctrl.openRestrictionGroup && (
                <RestrictionGroupDetailsDialog
                    group={ctrl.openRestrictionGroup}
                    onClose={ctrl.handleCloseRestrictionDetails}
                />
            )}
            {ctrl.nickingMapMarkers.length > 0
                && ctrl.resolvedViewerMode !== 'linear'
                && ctrl.viewerSize.width > 0
                && ctrl.viewerSize.height > 0 && (
                <NickingMapOverlay
                    overlayRef={nickingOverlayRef}
                    markers={ctrl.nickingMapMarkers}
                    sequenceLength={ctrl.sequenceLength}
                    circularCentralIndex={ctrl.circularCentralIndex}
                    viewerSize={ctrl.viewerSize}
                    resolvedViewerMode={ctrl.resolvedViewerMode}
                    nickingLabelOffsets={ctrl.nickingLabelOffsets}
                />
            )}
        </div>
    );
}
