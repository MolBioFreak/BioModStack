/**
 * Human-readable display names for modes, models, and pipeline stages.
 * Used throughout the UI to replace raw snake_case identifiers.
 */

// Mode display names (job.mode -> human readable)
export const MODE_DISPLAY_NAMES: Record<string, string> = {
    // Binder / antibody workflows
    'antibody_denovo_pipeline': 'De Novo Binder Design',
    'antibody_refinement_pipeline': 'Antibody Refinement',
    'validation_batch': 'Batch Validation',
    'antibody_child': 'Antibody Validation',
    'antibody_design': 'Antibody Design',

    // Structure prediction
    'structure_prediction': 'Structure Prediction',
    'structure_validation': 'Structure Validation',
    'predict': 'Structure Prediction',
    'complex': 'Complex Prediction',

    // Design modes
    'inverse_folding': 'Inverse Folding',
    'de_novo': 'De Novo Design',
    'stability_prediction': 'Stability Prediction',

    // Binder design
    'binder_denovo': 'Binder Design',
    'binder_foldconditioning': 'Fold-Conditioned Binder',
    'binder_motifscaffolding': 'Motif Scaffolding',
    'binder_partialdiffusion': 'Partial Diffusion',

    // Monomer design
    'monomer_denovo': 'Monomer De Novo',
    'monomer_foldcond': 'Fold-Conditioned Monomer',
    'monomer_motifscaff': 'Motif Scaffold Monomer',
    'monomer_partialdiff': 'Partial Diffusion Monomer',

    // DNA Polymerase
    'dna_polymerase': 'DNA Polymerase Design',

    'protein_local_redesign': 'Protein Local Redesign',
    'local_redesign': 'Protein Local Redesign',
    'methylation_analysis': 'Nanopore Methylation',
    'nanopore_methylation': 'Nanopore Methylation',
    'frustratometer_analysis': 'Frustration Analysis',
    'wf_bacterial_genomes': 'EPI2ME Bacterial Genomes',
    'wf_amplicon': 'EPI2ME Amplicon',
    'wf_aav_qc': 'EPI2ME AAV QC',
    'wf_metagenomics': 'EPI2ME Metagenomics',
    'wf_16s': 'EPI2ME 16S',
    'wf_transcriptomes': 'EPI2ME Transcriptomes',
    'wf_single_cell': 'EPI2ME Single Cell',
    'wf_human_variation': 'EPI2ME Human Variation',
    'wf_somatic_variation': 'EPI2ME Somatic Variation',
};

// Model display names (job.model_id -> human readable)
export const MODEL_DISPLAY_NAMES: Record<string, string> = {
    'boltz2': 'Boltz-2',
    'protenix': 'Protenix',
    'opendde': 'OpenDDE v2',
    'af2': 'AlphaFold2',
    'fampnn': 'FAMPNN',
    'proteinmpnn': 'ProteinMPNN',
    'rfantibody': 'RFantibody',
    'boltzgen': 'BoltzGen',
    'antiberty': 'AntiBERTy',
    'thermompnn': 'ThermoMPNN',
    'antifold': 'AntiFold',
    'iggm': 'IgGM',
    'binder_design': 'De Novo Binder Design',
    'antibody_denovo': 'De Novo Binder Design',
    'template_antibody_denovo': 'De Novo Binder Design',

    'antibody_child': 'Antibody Validation',
    'protein_local_redesign': 'Protein Local Redesign',
    'nanopore': 'Nanopore Sequencing',
    'ppiflow': 'PPIFlow',
    'bindcraft2': 'BindCraft2',
    'esmfold2': 'ESMFold2',
    'molecular_dynamics': 'Molecular Dynamics',
    'md': 'Molecular Dynamics',
    'caliby_experimental': 'Caliby Experimental',
    'caliby': 'Caliby',
    'pytorch_frustratometer': 'PyTorch Frustratometer',
    'wf_bacterial_genomes': 'EPI2ME Bacterial Genomes',
    'wf_amplicon': 'EPI2ME Amplicon',
    'wf_aav_qc': 'EPI2ME AAV QC',
    'wf_metagenomics': 'EPI2ME Metagenomics',
    'wf_16s': 'EPI2ME 16S',
    'wf_transcriptomes': 'EPI2ME Transcriptomes',
    'wf_single_cell': 'EPI2ME Single Cell',
    'wf_human_variation': 'EPI2ME Human Variation',
    'wf_somatic_variation': 'EPI2ME Somatic Variation',
};

// Pipeline stage display names
export const STAGE_DISPLAY_NAMES: Record<string, string> = {
    'runppiflowgeneration': 'PPIFlow Generation',
    'runboltzgen': 'BoltzGen',
    'rfantibody': 'RFantibody',
    'post_rfantibody': 'RFantibody Review',
    'boltzgen': 'BoltzGen',
    'post_boltzgen': 'BoltzGen Review',
    'ppiflow': 'PPIFlow',
    'post_ppiflow_generator': 'PPIFlow Review',
    'fampnn': 'FAMPNN',
    'antifold': 'AntiFold',
    'proteinmpnn': 'ProteinMPNN',
    'maturation': 'PPIFlow',
    'maturation_post_validation': 'PPIFlow Repair',
    'maturation_post_boltz': 'PPIFlow Repair',
    'post_fampnn': 'FAMPNN Review',
    'post_caliby': 'Caliby Review',
    'post_structure_validation': 'Structure Review',
    'structure_validation': 'Structure Validation',
    'boltz2': 'Boltz-2',
    'boltz': 'Boltz-2',
    'protenix': 'Protenix',
    'opendde': 'OpenDDE v2',
    'openddepredict': 'OpenDDE v2',
    'openddefromcomplex': 'OpenDDE v2',
    'antiberty': 'AntiBERTy',
    'thermompnn': 'ThermoMPNN',
    'iggm': 'IgGM',
    'protein_local_redesign': 'Protein Local Redesign',
    'msa': 'MSA Generation',
    'doradobasecall': 'Dorado Basecall',
    'doradoalign': 'Dorado Align',
    'modkitpileup': 'modkit Pileup',
    'modkitsummary': 'modkit Summary',
    'dimer_analysis': 'Dimer Analysis',
    'dimeranalysis': 'Dimer Analysis',
    'fastqdimeranalysis': 'Dimer Analysis',
    'fastqalign': 'FASTQ Align',
    'runclonevalidation': 'wf-clone-validation',
    'af2': 'AlphaFold2',
    'esmfold2': 'ESMFold2',
    'ppiflow_backbone': 'PPIFlow Backbone',
    'ppiflow_maturation': 'PPIFlow Maturation',
    'ppiflow_post_validation': 'PPIFlow Repair',
    'dorado': 'Dorado Basecall',
    'dorado_basecall': 'Dorado Basecall',
    'dorado_align': 'Dorado Align',
    'bam_prepare': 'BAM Prepare',
    'preparebamforanalysis': 'BAM Prepare',
    'fastq_align': 'FASTQ Align',
    'fastq_qc': 'FASTQ Plasmid QC',
    'fastqplasmidqc': 'FASTQ Plasmid QC',
    'modkit': 'modkit',
    'multimer_qc': 'Multimer QC',
    'fastqmultimerqc': 'Multimer QC',
    'wf_clone_validation': 'wf-clone-validation',
    'wf-clone-validation': 'wf-clone-validation',
    'runbacterialgenomes': 'EPI2ME Bacterial Genomes',
    'wf_bacterial_genomes': 'EPI2ME Bacterial Genomes',
    'wf-bacterial-genomes': 'EPI2ME Bacterial Genomes',
    'runamplicon': 'EPI2ME Amplicon',
    'wf_amplicon': 'EPI2ME Amplicon',
    'wf-amplicon': 'EPI2ME Amplicon',
    'runaavqc': 'EPI2ME AAV QC',
    'wf_aav_qc': 'EPI2ME AAV QC',
    'wf-aav-qc': 'EPI2ME AAV QC',
    'runmetagenomics': 'EPI2ME Metagenomics',
    'wf_metagenomics': 'EPI2ME Metagenomics',
    'wf-metagenomics': 'EPI2ME Metagenomics',
    'run16s': 'EPI2ME 16S',
    'wf_16s': 'EPI2ME 16S',
    'wf-16s': 'EPI2ME 16S',
    'runtranscriptomes': 'EPI2ME Transcriptomes',
    'wf_transcriptomes': 'EPI2ME Transcriptomes',
    'wf-transcriptomes': 'EPI2ME Transcriptomes',
    'runsinglecell': 'EPI2ME Single Cell',
    'wf_single_cell': 'EPI2ME Single Cell',
    'wf-single-cell': 'EPI2ME Single Cell',
    'runhumanvariation': 'EPI2ME Human Variation',
    'wf_human_variation': 'EPI2ME Human Variation',
    'wf-human-variation': 'EPI2ME Human Variation',
    'runsomaticvariation': 'EPI2ME Somatic Variation',
    'wf_somatic_variation': 'EPI2ME Somatic Variation',
    'wf-somatic-variation': 'EPI2ME Somatic Variation',
};

/**
 * Get human-readable display name for a mode.
 * Falls back to title-casing the mode if not found.
 */
export function getModeDisplayName(mode: string): string {
    if (!mode) return 'Unknown';
    return MODE_DISPLAY_NAMES[mode] ||
        mode.replace(/_/g, ' ').replace(/\b\w/g, c => c.toUpperCase());
}

/**
 * Get human-readable display name for a model.
 * Falls back to the model_id if not found.
 */
export function getModelDisplayName(modelId: string): string {
    if (!modelId) return 'Unknown';
    return MODEL_DISPLAY_NAMES[modelId] || modelId;
}

/**
 * Get human-readable display name for a pipeline stage.
 */
export function getStageDisplayName(stage: string): string {
    if (!stage) return 'Unknown';
    return STAGE_DISPLAY_NAMES[stage.toLowerCase()] || MODEL_DISPLAY_NAMES[stage.toLowerCase()] ||
        stage.replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/_/g, ' ');
}
