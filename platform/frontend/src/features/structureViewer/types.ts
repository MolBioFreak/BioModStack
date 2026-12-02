import type { ReactNode } from 'react';
import type {
    ChainMetric,
    ChainPairIptmData,
    ContactMapData,
    Design,
    FampnnPsceProfile,
    IpsaeInterfaceAnalysis,
    Job,
    PersistedAnalysisRun,
    RfScreeningScope,
    StructureAnalysis,
} from '../../lib/api';
import type { AtomRef } from '../../structureViewer/contracts/structureIdentity';
import type { MetricSelection } from '../../structureViewer/metrics/metricContracts';
import type { StructureViewerOverlayView } from '../../components/structureViewerSemantics.js';

export interface StructureSelection {
    chain_id?: string;
    start_residue_number?: number;
    end_residue_number?: number;
    color?: { r: number; g: number; b: number };
    focus?: boolean;
}

export interface ViewerAnalysisBundle {
    structureAnalysisRun?: PersistedAnalysisRun<StructureAnalysis> | null;
    structureAnalysis?: StructureAnalysis | null;
    onRunStructureAnalysis?: () => void;
    structureAnalysisBusy?: boolean;
    chainMetricsRun?: PersistedAnalysisRun<Record<string, ChainMetric>> | null;
    chainMetrics?: Record<string, ChainMetric> | null;
    onRunChainMetrics?: () => void;
    chainMetricsBusy?: boolean;
    fampnnPsceProfileRun?: PersistedAnalysisRun<FampnnPsceProfile> | null;
    fampnnPsceProfile?: FampnnPsceProfile | null;
    onRunFampnnPsceProfile?: (params?: { chain_id: string; ignore_cbeta: boolean } | Record<string, never>) => void;
    fampnnPsceBusy?: boolean;
    paeMatrixRun?: PersistedAnalysisRun<unknown> | null;
    paeMatrixData?: unknown;
    onRunPaeMatrix?: () => void;
    paeMatrixBusy?: boolean;
    ipsaeInterfaceRun?: PersistedAnalysisRun<IpsaeInterfaceAnalysis> | null;
    ipsaeInterface?: IpsaeInterfaceAnalysis | null;
    onRunIpsaeInterface?: () => void;
    ipsaeInterfaceBusy?: boolean;
    contactMapRun?: PersistedAnalysisRun<ContactMapData> | null;
    contactMap?: ContactMapData | null;
    onRunContactMap?: () => void;
    contactMapBusy?: boolean;
    chainPairIptm?: ChainPairIptmData | null;
    chainPairIptmLoading?: boolean;
}

export interface StructureViewerPaneProps {
    confidenceCompanion?: boolean;
    confidenceCharts?: ReactNode;
    confidenceSelection?: readonly AtomRef[];
    onConfidenceSelection?: (selection: MetricSelection) => void;
    selectedDesignId: string | null;
    setSelectedDesignId: (id: string) => void;
    designs: Design[];
    selectedDesign: Design | null | undefined;
    colorMode: 'default' | 'plddt' | 'cdr' | 'frustration' | 'fampnn_psce';
    setColorMode: (mode: 'default' | 'plddt' | 'cdr' | 'frustration' | 'fampnn_psce') => void;
    structureFormat: 'pdb' | 'cif';
    antibodySelections?: StructureSelection[];
    antibodyStructureUrl?: string;
    viewerAnalyses?: ViewerAnalysisBundle;
    activeJob: Job | null | undefined;
    getMetricColor: (field: string, value: number | null) => string;
    rfMetricScope?: RfScreeningScope;
    setRfMetricScope?: (scope: RfScreeningScope) => void;
}

export type OverlayView = StructureViewerOverlayView;
export type ReferenceDockMode = 'selector' | 'viewer';

export interface ReferenceWindowState {
    x: number;
    y: number;
    width: number;
    height: number;
}

export interface StructureMetricCard {
    label: string;
    value: string;
    accentClass: string;
}

export interface ChainBoundary {
    id: string;
    start: number;
    end: number;
}
