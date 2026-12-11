import type { ProtenixComponent } from '../../components/protenixChemistry';
import type { MsaImportA3mResponse, MsaPrefetchInspectResponse, MsaPrefetchOperation } from '../../lib/msaPrefetchApi';
import type { Residue } from '../../utils/pdbUtils';

export interface StructurePredictionTemplateProps {
    onBack: () => void;
    initialValues?: Record<string, UntypedApiValue>;
    onDraftChange?: (draft: Record<string, UntypedApiValue>) => void;
    onOpenTemplateManager?: (context: {
        currentParams?: Record<string, UntypedApiValue>;
        currentModelId?: string;
        currentMode?: string;
        baseTemplateId?: string;
    }) => void;
    sourceSequenceId?: string | null;
    mdDraftId?: string | null;
    returnTemplate?: 'molecular_dynamics' | null;
}

export type TargetGeometryMode = 'flexible' | 'conditioned' | 'frozen';

export interface ContinuationChainItem {
    model_number: number;
    id: string;
    auth_asym_id?: string;
    sequence: string;
    component?: ProtenixComponent;
}

export interface FocusedResidueState {
    seqIndex: number;
    aa: string;
    residue?: Residue;
}

export interface MsaCacheResult {
    key: string;
    state: string;
    error: string | null;
}

export interface ProteinBatchTarget {
    id: string;
    name: string;
    role: string;
}

export interface ChainDisplayNameItem {
    chainId: string;
    role: string;
    type: string;
    value: string;
    placeholder: string;
}

export interface MsaPrefetchControlState {
    uniqueSequenceCount: number;
    inspect: MsaPrefetchInspectResponse | null;
    inspectLoading: boolean;
    inspectError: string | null;
    operation: MsaPrefetchOperation | null;
    starting: boolean;
    cancelling: boolean;
    error: string | null;
    importingA3m: boolean;
    importA3mResult: MsaImportA3mResponse | null;
    importA3mError: string | null;
    onStartPrefetch: () => void;
    onCancelPrefetch: () => void;
    onImportA3mFiles: (files: FileList | File[]) => void;
}
