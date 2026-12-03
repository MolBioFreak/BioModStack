export interface DocumentationLink {
    label: string;
    href: string;
}

export const MODEL_DOCUMENTATION_LINKS = {
    alphafold2: [
        { label: 'AlphaFold GitHub', href: 'https://github.com/google-deepmind/alphafold' },
        { label: 'AlphaFold2 Nature DOI', href: 'https://doi.org/10.1038/s41586-021-03819-2' },
    ],
    ambertools: [
        { label: 'AmberTools', href: 'https://ambermd.org/AmberTools.php' },
    ],
    anarcii: [
        { label: 'ANARCII GitHub', href: 'https://github.com/oxpig/ANARCII' },
    ],
    antifold: [
        { label: 'AntiFold GitHub', href: 'https://github.com/oxpig/AntiFold' },
    ],
    bindcraft2: [
        { label: 'BindCraft2 GitHub', href: 'https://github.com/PacesaLab/BindCraft2' },
    ],
    bioemu2: [
        { label: 'BioEmu2 GitHub', href: 'https://github.com/microsoft/bioemu2' },
        { label: 'BioEmu2 HF weights', href: 'https://huggingface.co/microsoft/bioemu2' },
    ],
    boltz2: [
        { label: 'Boltz docs', href: 'https://docs.boltz.bio/' },
        { label: 'Boltz GitHub', href: 'https://github.com/jwohlwend/boltz' },
        { label: 'Boltz-2 preprint DOI', href: 'https://doi.org/10.1101/2025.06.14.659707' },
    ],
    boltzgen: [
        { label: 'BoltzGen GitHub', href: 'https://github.com/HannesStark/boltzgen' },
        { label: 'BoltzGen preprint DOI', href: 'https://doi.org/10.1101/2025.11.20.689494' },
    ],
    caliby: [
        { label: 'Caliby GitHub', href: 'https://github.com/ProteinDesignLab/caliby' },
        { label: 'Caliby preprint DOI', href: 'https://doi.org/10.1101/2025.09.30.679633' },
    ],
    chai1: [
        { label: 'Chai-1 GitHub', href: 'https://github.com/chaidiscovery/chai-lab' },
        { label: 'Chai-1 preprint DOI', href: 'https://doi.org/10.1101/2024.10.10.615955' },
    ],
    colabfold: [
        { label: 'ColabFold GitHub', href: 'https://github.com/sokrypton/ColabFold' },
    ],
    complexa: [
        { label: 'Proteina-Complexa GitHub', href: 'https://github.com/NVIDIA-BioNeMo/Proteina-Complexa' },
        { label: 'Proteina-Complexa arXiv', href: 'https://arxiv.org/abs/2603.27950' },
    ],
    confornets: [
        { label: 'ConforNets GitHub', href: 'https://github.com/aqlaboratory/confornets' },
        { label: 'ConforNets arXiv', href: 'https://arxiv.org/abs/2604.18559' },
    ],
    disco: [
        { label: 'DISCO GitHub', href: 'https://github.com/DISCO-design/DISCO' },
        { label: 'DISCO arXiv', href: 'https://arxiv.org/abs/2604.05181' },
    ],
    dorado: [
        { label: 'Dorado docs', href: 'https://software-docs.nanoporetech.com/dorado/latest/' },
        { label: 'Dorado GitHub', href: 'https://github.com/nanoporetech/dorado' },
    ],
    esmfold2: [
        { label: 'Biohub ESM GitHub', href: 'https://github.com/Biohub/esm' },
        { label: 'ESMFold2-Fast HF', href: 'https://huggingface.co/biohub/ESMFold2-Fast' },
        { label: 'ESM protein paper', href: 'https://biohub.ai/papers/esm_protein.pdf' },
    ],
    fampnn: [
        { label: 'FAMPNN GitHub', href: 'https://github.com/richardshuai/fampnn' },
        { label: 'FAMPNN runtime fork', href: 'https://github.com/PapenfussLab/fampnn' },
        { label: 'FAMPNN preprint DOI', href: 'https://doi.org/10.1101/2025.02.13.637498' },
    ],
    famsa: [
        { label: 'FAMSA GitHub', href: 'https://github.com/refresh-bio/FAMSA' },
    ],
    fold_cp: [
        { label: 'NVIDIA Fold-CP GitHub', href: 'https://github.com/NVIDIA-BioNeMo/boltz-cp' },
        { label: 'PyTorch DTensor', href: 'https://docs.pytorch.org/docs/stable/distributed.tensor.html' },
    ],
    foundry: [
        { label: 'Foundry GitHub', href: 'https://github.com/RosettaCommons/foundry' },
    ],
    gromacs: [
        { label: 'GROMACS 2026.2 manual', href: 'https://manual.gromacs.org/2026.2/' },
        { label: 'GROMACS homepage', href: 'https://www.gromacs.org/' },
    ],
    laproteina: [
        { label: 'La-Proteina GitHub', href: 'https://github.com/NVIDIA-BioNeMo/la-proteina' },
        { label: 'La-Proteina arXiv', href: 'https://arxiv.org/abs/2507.09466' },
    ],
    ligandmpnn: [
        { label: 'LigandMPNN GitHub', href: 'https://github.com/dauparas/LigandMPNN' },
        { label: 'LigandMPNN DOI', href: 'https://doi.org/10.1038/s41592-025-02626-1' },
    ],
    mafft: [
        { label: 'MAFFT docs', href: 'https://mafft.cbrc.jp/alignment/software/' },
    ],
    mdanalysis: [
        { label: 'MDAnalysis', href: 'https://www.mdanalysis.org/' },
        { label: 'MDAnalysis docs', href: 'https://docs.mdanalysis.org/stable/' },
    ],
    medaka: [
        { label: 'medaka GitHub', href: 'https://github.com/nanoporetech/medaka' },
    ],
    minimap2: [
        { label: 'minimap2 GitHub', href: 'https://github.com/lh3/minimap2' },
    ],
    modkit: [
        { label: 'modkit GitHub', href: 'https://github.com/nanoporetech/modkit' },
    ],
    muscle: [
        { label: 'MUSCLE GitHub', href: 'https://github.com/rcedgar/muscle' },
        { label: 'MUSCLE5 docs', href: 'https://drive5.com/muscle5/' },
    ],
    neurosnap: [
        { label: 'Neurosnap docs', href: 'https://neurosnap.ai/docs/' },
    ],
    ont_signal_tools: [
        { label: 'slow5tools GitHub', href: 'https://github.com/hasindu2008/slow5tools' },
        { label: 'blue-crab GitHub', href: 'https://github.com/Psy-Fer/blue-crab' },
        { label: 'Squigualiser GitHub', href: 'https://github.com/hiruna72/squigualiser' },
        { label: 'Squigulator GitHub', href: 'https://github.com/hasindu2008/squigulator' },
    ],
    opendde: [
        { label: 'OpenDDE GitHub', href: 'https://github.com/aurekaresearch/OpenDDE' },
        { label: 'OpenDDE-Kernel GitHub', href: 'https://github.com/aurekaresearch/OpenDDE-Kernel' },
        { label: 'OpenDDE v2 Weights (OpenDDE-v2 Community License)', href: 'https://huggingface.co/aurekaresearch/OpenDDE' },
    ],
    openfold3: [
        { label: 'OpenFold3 GitHub', href: 'https://github.com/aqlaboratory/openfold-3' },
    ],
    parmed: [
        { label: 'ParmEd GitHub', href: 'https://github.com/ParmEd/ParmEd' },
        { label: 'ParmEd docs', href: 'https://parmed.github.io/ParmEd/' },
    ],
    plannotate: [
        { label: 'pLannotate GitHub', href: 'https://github.com/mmcguffi/pLannotate' },
        { label: 'pLannotate NAR DOI', href: 'https://doi.org/10.1093/nar/gkab374' },
    ],
    ppiflow: [
        { label: 'PPIFlow GitHub', href: 'https://github.com/Mingchenchen/PPIFlow' },
        { label: 'PPIFlow preprint DOI', href: 'https://doi.org/10.1101/2025.11.28.691195' },
    ],
    proteinmpnn: [
        { label: 'ProteinMPNN GitHub', href: 'https://github.com/dauparas/ProteinMPNN' },
        { label: 'ProteinMPNN Science DOI', href: 'https://doi.org/10.1126/science.add2187' },
    ],
    protenix: [
        { label: 'Protenix GitHub', href: 'https://github.com/bytedance/Protenix' },
        { label: 'Protenix preprint DOI', href: 'https://doi.org/10.1101/2025.01.08.631967' },
    ],
    protonpottsmpnn: [
        { label: 'ProtonPottsMPNN GitHub', href: 'https://github.com/christian-creator/ProtonPottsMPNN' },
    ],
    pyrosetta: [
        { label: 'PyRosetta', href: 'https://www.pyrosetta.org/' },
    ],
    pytorch_frustratometer: [
        { label: 'PyTorch Frustratometer GitHub', href: 'https://github.com/ParraLab-ESBG/pytorch-frustratometer' },
        { label: 'Smooth frustration PNAS DOI', href: 'https://doi.org/10.1073/pnas.2410662121' },
    ],
    rfantibody: [
        { label: 'RFantibody GitHub', href: 'https://github.com/RosettaCommons/RFantibody' },
        { label: 'RFantibody preprint DOI', href: 'https://doi.org/10.1101/2024.03.14.585103' },
    ],
    rfd4_proteina: [
        { label: 'RFD4-Proteina GitHub', href: 'https://github.com/RosettaCommons/RFD4-Proteina' },
        { label: 'RFD4-Proteina docs', href: 'https://rfd4-proteina.org/latest/' },
        { label: 'RFD4-Proteina paper', href: 'https://rfd4-proteina.org/assets/paper/RFD4-Proteina.pdf' },
    ],
    samtools: [
        { label: 'samtools GitHub', href: 'https://github.com/samtools/samtools' },
    ],
    twilight: [
        { label: 'TWILIGHT GitHub', href: 'https://github.com/TurakhiaLab/TWILIGHT' },
    ],
    wf_clone_validation: [
        { label: 'wf-clone-validation GitHub', href: 'https://github.com/epi2me-labs/wf-clone-validation' },
    ],
} as const;

export type ModelDocumentationTopic = keyof typeof MODEL_DOCUMENTATION_LINKS;

export const isModelDocumentationTopic = (value: string | null | undefined): value is ModelDocumentationTopic =>
    Boolean(value && Object.prototype.hasOwnProperty.call(MODEL_DOCUMENTATION_LINKS, value));

export const getModelDocumentationLinks = (topics: readonly ModelDocumentationTopic[]): DocumentationLink[] => {
    const seen = new Set<string>();
    const links: DocumentationLink[] = [];
    topics.forEach((topic) => {
        MODEL_DOCUMENTATION_LINKS[topic].forEach((link) => {
            if (seen.has(link.href)) return;
            seen.add(link.href);
            links.push(link);
        });
    });
    return links;
};
