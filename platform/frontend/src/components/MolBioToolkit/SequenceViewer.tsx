/* eslint-disable react-refresh/only-export-components */
// Thin compatibility barrel preserving SequenceViewer component, geometry helpers, and types.
export { SequenceViewer } from './sequenceViewer/SequenceViewerCanvas';
export {
    CIRCULAR_CAPTION_MAX,
    circularCaptionName,
    getLinearBreakGeometry,
    buildNickingMapAnnotations,
    buildRestrictionMapAnnotations,
    getNickingMarkerGeometry,
    rectanglesOverlap,
    resolveNickingLabelCollisionOffset,
} from './sequenceViewer/geometry';
export type {
    ColorPaletteName,
    BpColors,
    LabelRectangle,
    Feature,
    Primer,
    Translation,
    AnalysisTrack,
    SequenceData,
    VisibilityState,
    SelectionInfo,
} from './sequenceViewer/types';
