import type { submitJob, UserTemplate } from '../../lib/api';
import type { ExistingDeNovoGenerator } from '../../components/deNovoGeneratorSelection';
import type { BinderNativeRoute } from '../../components/BinderGeneratorChooser';

export interface AntibodyDenovoTemplateProps {
    onBack: () => void;
    /** Presentation only: explicitly returning from a native engine opens the chooser. */
    initialEngineChooserOpen?: boolean;
    initialValues?: Record<string, UntypedApiValue>;
    onOpenNativeRoute?: (route: BinderNativeRoute) => void;
    onLoadTemplate?: (template: UserTemplate) => void;
    initialDraft?: Record<string, UntypedApiValue>;
    onDraftChange?: (draft: Record<string, UntypedApiValue>) => void;
    onSubmitRequest?: (request: UntypedApiValue, draft: Record<string, UntypedApiValue>) => ReturnType<typeof submitJob>;
}

export type DesignMode = 'cdr_only' | 'cdr_selective' | 'framework_allowed' | 'full_design';
export type LoopLengthMode = 'defaults' | 'custom_ranges';
export type LoopLengthRange = { min: number; max: number };
export type InteractiveGateStage =
    | 'post_rfantibody'
    | 'post_boltzgen'
    | 'post_ppiflow_generator'
    | 'post_fampnn'
    | 'post_caliby'
    | 'post_structure_validation';
export type SeqDesigner = 'none' | 'fampnn' | 'caliby' | 'antifold' | 'proteinmpnn';
export type RefinementPreset =
    | 'full_loop'
    | 'fampnn_only'
    | 'validation_only'
    | 'ppiflow_only'
    | 'manual_mutagenesis'
    | 'custom';
export type MutagenesisMethod = 'explicit_substitutions' | 'cdr_indels';
export type MutagenesisLaunchMode = 'seeded_refinement' | 'exact_evaluation';
export type DeNovoGenerator = ExistingDeNovoGenerator;
export type DeNovoOrchestrationStage = 'sequence_design' | 'ppiflow' | 'validation' | 'qc';
export type BoltzgenScaffoldSource = 'default_ensemble' | 'selected_scaffold' | 'sequence_template';
export type BoltzgenCheckpointMode = 'both' | 'diverse' | 'adherence';
export type FrameworkType = 'standard-fv' | 'nanobody' | 'custom' | 'sabdab';
export type ViewerMode = 'target' | 'framework';
export type StructureValidator = 'boltz2' | 'protenix' | 'esmfold2' | 'opendde';
export type ParallelMode = 'standard' | 'full_orchestrator';
export type MsaProviderOption = 'local' | 'colabfold_api' | 'neurosnap_api';
export type MutagenesisPredictor = 'protenix' | 'opendde' | 'boltz2' | 'esmfold2';

export interface ManualMutagenesisConfig {
    chain_id: string;
    mutation_sets_text: string;
    predictor: MutagenesisPredictor;
    msa_provider: MsaProviderOption;
}

export interface CdrIndelConfig {
    loop_ids: string[];
    variants_per_design: number;
    allow_insertions: boolean;
    allow_deletions: boolean;
    indel_sizes: number[];
    indel_probability: number;
    allowed_aas: string[];
    blocked_aas: string[];
    predictor: MutagenesisPredictor;
    msa_provider: MsaProviderOption;
}

export interface RestoringSelection {
    chain: string | null;
    chainDeclared?: boolean;
    residues: string[];
    modelNumber: number | null;
}

export interface LaunchReason {
    missing: boolean;
    label: string;
    section: string;
}
