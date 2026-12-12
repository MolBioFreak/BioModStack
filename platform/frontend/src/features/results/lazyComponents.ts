import { lazy } from 'react';

export const BinderResultComparison = lazy(() => import('../../components/BinderResultComparison').then(module => ({ default: module.BinderResultComparison })));
// Load useful visualization and operation owners only when their view is demanded.
export const MolstarViewer = lazy(() => import('../../components/MolstarViewer'));
export const StabilityHeatmap = lazy(() => import('../../components/MetricCharts').then(module => ({ default: module.StabilityHeatmap })));
export const BatchComparePane = lazy(() => import('../../components/BatchComparePane').then(module => ({ default: module.BatchComparePane })));
export const DesignComparePane = lazy(() => import('../../components/DesignComparePane').then(module => ({ default: module.DesignComparePane })));
export const DataViewerLanding = lazy(() => import('../../components/DataViewerLanding').then(module => ({ default: module.DataViewerLanding })));
export const AnalyticsDashboard = lazy(() => import('../../components/AnalyticsDashboard').then(module => ({ default: module.AnalyticsDashboard })));
export const StructureViewerPane = lazy(() => import('../../components/StructureViewerPane'));
export const StructurePredictionWorkspace = lazy(() => import('../../components/StructurePredictionWorkspace').then(module => ({ default: module.StructurePredictionWorkspace })));
export const StructurePredictionResults = lazy(() => import('../../components/StructurePredictionResults').then(module => ({ default: module.StructurePredictionResults })));
export const MDResultsPane = lazy(() => import('../../components/MDResultsPane'));
export const BindCraft2JobResults = lazy(() => import('../../components/BindCraft2JobResults').then(module => ({ default: module.BindCraft2JobResults })));
export const NativeBinderGenerationResults = lazy(() => import('../../components/NativeBinderGenerationResults').then(module => ({ default: module.NativeBinderGenerationResults })));
export const ConformationalMappingViewer = lazy(() => import('../../components/conformationalMapping/ConformationalMappingViewer').then(module => ({ default: module.ConformationalMappingViewer })));
export const BlindPoseSelectedControls = lazy(() => import('../../components/BlindPoseSelectedControls'));
export const BinderSelectedControls = lazy(() => import('../../components/BinderSelectedControls'));
export const FrustratometerResultsViewer = lazy(() => import('../../components/frustratometer/FrustratometerResultsViewer'));
export const FrustratometerSettingsPanel = lazy(() => import('../../components/frustratometer/FrustratometerSettingsPanel'));
