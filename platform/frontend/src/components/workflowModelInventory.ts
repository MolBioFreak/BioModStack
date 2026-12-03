import { getModelDocumentationLinks, getModelLicenseLinks, type DocumentationLink, type ModelDocumentationTopic } from './modelDocumentationRegistry.js';

export interface WorkflowModelInventoryEntry {
    workflowId: string;
    label: string;
    modelTopics: ModelDocumentationTopic[];
    sourceFiles: string[];
}

export interface UniqueWorkflowModelEntry {
    topic: ModelDocumentationTopic;
    links: DocumentationLink[];
    licenseLinks: DocumentationLink[];
}

export const WORKFLOW_MODEL_INVENTORY: WorkflowModelInventoryEntry[] = [
    {
        workflowId: 'structure_prediction',
        label: 'Structure Prediction',
        modelTopics: ['boltz2', 'fold_cp', 'protenix', 'opendde', 'esmfold2', 'pytorch_frustratometer', 'colabfold', 'neurosnap'],
        sourceFiles: [
            'platform/api/config/templates/structure_prediction.yaml',
            'platform/api/config/models/boltz_cp_experimental.yaml',
            'platform/api/config/models/opendde.yaml',
            'platform/frontend/src/components/JobSubmission.tsx',
            'platform/frontend/src/components/StructurePredictionTemplate.tsx',
            'platform/frontend/src/components/OpenDDEChemistryControls.tsx',
            'workflows/boltz_cp_experimental.nf',
            'main.nf',
            'nextflow.config',
        ],
    },
    {
        workflowId: 'binder_design',
        label: 'De Novo Binder Design',
        modelTopics: [
            'boltzgen', 'ppiflow', 'bindcraft2', 'opendde', 'fampnn', 'caliby', 'proteinmpnn',
            'protonpottsmpnn', 'antifold', 'anarcii', 'pyrosetta', 'protenix', 'boltz2',
            'esmfold2', 'pytorch_frustratometer',
        ],
        sourceFiles: [
            'platform/api/config/models/antibody_denovo.yaml',
            'platform/frontend/src/components/AntibodyDenovoTemplate.tsx',
            'platform/frontend/src/components/BinderWorkflowWorkspace.tsx',
            'platform/frontend/src/components/BinderGeneratorChooser.tsx',
            'platform/frontend/src/components/BindCraft2Campaign.tsx',
            'workflows/antibody_denovo.nf',
            'nextflow.config',
        ],
    },
    {
        workflowId: 'binder_refinement',
        label: 'Selected Binder Refinement',
        modelTopics: ['pyrosetta', 'ppiflow', 'fampnn', 'antifold', 'anarcii'],
        sourceFiles: [
            'platform/api/config/models/binder_refinement.yaml',
            'platform/frontend/src/features/antibodyDenovo/RefinementOrchestrationPanel.tsx',
        ],
    },
    {
        workflowId: 'protein_modification_experimental',
        label: 'De Novo Design',
        modelTopics: [
            'rfd4_proteina', 'openfold3', 'alphafold2', 'disco', 'laproteina', 'complexa', 'opendde',
            'proteinmpnn', 'fampnn', 'ligandmpnn', 'foundry', 'caliby', 'protonpottsmpnn',
            'protenix', 'boltz2', 'esmfold2',
        ],
        sourceFiles: [
            'platform/api/config/models/protein_modification_experimental.yaml',
            'platform/frontend/src/components/ProteinModificationTemplate.tsx',
            'platform/frontend/src/components/DeNovoNativeGenerationSettings.tsx',
            'platform/frontend/src/components/ResequencePanel.tsx',
            'workflows/denovo_generation.nf',
            'workflows/region_redesign.nf',
            'nextflow.config',
        ],
    },
    {
        workflowId: 'conformational_mapping',
        label: 'Conformational Mapping',
        modelTopics: ['protenix', 'opendde', 'bioemu2', 'confornets', 'pytorch_frustratometer'],
        sourceFiles: [
            'platform/api/config/models/conformational_mapping.yaml',
            'platform/api/config/templates/conformational_mapping.yaml',
            'workflows/conformational_mapping.nf',
            'platform/frontend/src/components/conformationalMapping/launcher/ConformationalMappingLauncher.tsx',
            'platform/frontend/src/components/conformationalMapping/ConformationalMappingViewer.tsx',
            'platform/frontend/src/components/ResultsViewer.tsx',
        ],
    },
    {
        workflowId: 'molecular_dynamics',
        label: 'Molecular Dynamics',
        modelTopics: ['gromacs', 'ambertools', 'parmed', 'mdanalysis'],
        sourceFiles: [
            'platform/api/config/models/molecular_dynamics.yaml',
            'platform/api/config/templates/molecular_dynamics.yaml',
            'platform/frontend/src/components/MolecularDynamicsTemplate.tsx',
        ],
    },
    {
        workflowId: 'family_msa_protein',
        label: 'Protein Family Alignment',
        modelTopics: ['mafft', 'muscle', 'famsa'],
        sourceFiles: [
            'platform/api/config/models/family_msa_protein.yaml',
            'platform/frontend/src/components/alignments/AlignmentEditor.tsx',
        ],
    },
    {
        workflowId: 'family_msa_nucleic',
        label: 'Nucleic Family Alignment',
        modelTopics: ['mafft', 'muscle', 'twilight'],
        sourceFiles: [
            'platform/api/config/models/family_msa_nucleic.yaml',
            'platform/frontend/src/components/alignments/AlignmentEditor.tsx',
        ],
    },
    {
        workflowId: 'nanopore',
        label: 'Nanopore Sequencing (NGS Toolkit)',
        modelTopics: ['dorado', 'modkit', 'wf_clone_validation', 'medaka', 'minimap2', 'samtools', 'plannotate', 'ont_signal_tools'],
        sourceFiles: [
            'platform/api/config/models/nanopore.yaml',
            'platform/frontend/src/features/ngs/toolkit/NGSToolkit.tsx',
            'platform/frontend/src/features/ngs/toolkit/types.ts',
        ],
    },
    {
        workflowId: 'dna_polymerase',
        label: 'DNA Polymerase Engineering',
        modelTopics: ['fampnn', 'ligandmpnn', 'boltz2'],
        sourceFiles: [
            'platform/api/config/templates/dna_polymerase.yaml',
            'main.nf',
            'nextflow.config',
        ],
    },
    {
        workflowId: 'structure_validation',
        label: 'Structure Validation',
        modelTopics: ['alphafold2', 'boltz2'],
        sourceFiles: [
            'platform/api/config/templates/structure_validation.yaml',
            'main.nf',
            'nextflow.config',
        ],
    },
];

export const UNIQUE_WORKFLOW_MODEL_TOPICS = Array.from(
    new Set(WORKFLOW_MODEL_INVENTORY.flatMap((workflow) => workflow.modelTopics)),
).sort((left, right) => left.localeCompare(right)) as ModelDocumentationTopic[];

export const getWorkflowModelTopics = (workflowId: string | null | undefined): ModelDocumentationTopic[] => {
    if (!workflowId) return [];
    const canonicalWorkflowId = workflowId === 'esmfold2' || workflowId === 'opendde' || workflowId === 'mutagenesis'
        ? 'structure_prediction'
        : workflowId === 'antibody_denovo'
            ? 'binder_design'
            : workflowId === 'protein_cad_experimental'
                ? 'protein_modification_experimental'
                : workflowId === 'protein_local_redesign'
                    ? 'protein_modification_experimental'
                    : workflowId;
    return WORKFLOW_MODEL_INVENTORY.find((workflow) => workflow.workflowId === canonicalWorkflowId)?.modelTopics ?? [];
};

export const getUniqueWorkflowModelInventory = (): UniqueWorkflowModelEntry[] =>
    UNIQUE_WORKFLOW_MODEL_TOPICS.map((topic) => ({
        topic,
        links: getModelDocumentationLinks([topic]),
        licenseLinks: getModelLicenseLinks([topic]),
    }));
