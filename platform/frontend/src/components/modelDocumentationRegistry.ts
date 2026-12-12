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
        { label: 'ESMFold2.1 HF', href: 'https://huggingface.co/biohub/ESMFold2.1' },
        { label: 'ESMFold2.1-Fast HF', href: 'https://huggingface.co/biohub/ESMFold2.1-Fast' },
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

export const MODEL_LICENSE_LINKS: Record<ModelDocumentationTopic, readonly DocumentationLink[]> = {
    alphafold2: [
        { label: 'AlphaFold2 Apache-2.0', href: 'https://github.com/google-deepmind/alphafold/blob/main/LICENSE' },
        { label: 'AlphaFold2 Weights CC-BY-4.0', href: 'https://github.com/google-deepmind/alphafold#model-parameters-license' },
    ],
    ambertools: [
        { label: 'AmberTools GPL / LGPL', href: 'https://ambermd.org/AmberTools.php' },
    ],
    anarcii: [
        { label: 'ANARCII BSD-3-Clause', href: 'https://github.com/oxpig/ANARCII/blob/main/LICENCE' },
    ],
    antifold: [
        { label: 'AntiFold BSD-3-Clause', href: 'https://github.com/oxpig/AntiFold/blob/master/LICENSE' },
    ],
    bindcraft2: [
        { label: 'BindCraft2 Source-Available', href: 'https://github.com/PacesaLab/BindCraft2/blob/main/LICENSE' },
    ],
    bioemu2: [
        { label: 'BioEmu2 MIT', href: 'https://github.com/microsoft/bioemu2/blob/main/LICENSE' },
    ],
    boltz2: [
        { label: 'Boltz MIT', href: 'https://github.com/jwohlwend/boltz/blob/main/LICENSE' },
    ],
    boltzgen: [
        { label: 'BoltzGen MIT', href: 'https://github.com/HannesStark/boltzgen/blob/main/LICENSE' },
    ],
    caliby: [
        { label: 'Caliby Apache-2.0', href: 'https://github.com/ProteinDesignLab/caliby/blob/main/LICENSE' },
    ],
    chai1: [
        { label: 'Chai-1 Apache-2.0', href: 'https://github.com/chaidiscovery/chai-lab/blob/main/LICENSE' },
    ],
    colabfold: [
        { label: 'ColabFold MIT', href: 'https://github.com/sokrypton/ColabFold/blob/main/LICENSE' },
    ],
    complexa: [
        { label: 'Complexa Code Apache-2.0', href: 'https://github.com/NVIDIA-BioNeMo/Proteina-Complexa/blob/dev/licenses/license_code.txt' },
        { label: 'Complexa NVIDIA Open Model', href: 'https://github.com/NVIDIA-BioNeMo/Proteina-Complexa/blob/dev/licenses/license_weights.txt' },
    ],
    confornets: [
        { label: 'ConforNets Apache-2.0', href: 'https://github.com/aqlaboratory/confornets/blob/main/LICENSE' },
    ],
    disco: [
        { label: 'DISCO Apache-2.0', href: 'https://github.com/DISCO-design/DISCO/blob/main/LICENSE' },
    ],
    dorado: [
        { label: 'Dorado ONT-PL-2.0', href: 'https://github.com/nanoporetech/dorado/blob/master/LICENCE.txt' },
    ],
    esmfold2: [
        { label: 'ESMFold2 MIT', href: 'https://github.com/Biohub/esm/blob/main/LICENSE.md' },
    ],
    fampnn: [
        { label: 'FAMPNN MIT', href: 'https://github.com/richardshuai/fampnn/blob/main/LICENSE' },
    ],
    famsa: [
        { label: 'FAMSA GPL-3.0', href: 'https://github.com/refresh-bio/FAMSA/blob/master/LICENSE' },
    ],
    fold_cp: [
        { label: 'Fold-CP MIT', href: 'https://github.com/NVIDIA-BioNeMo/boltz-cp/blob/main/licenses/LICENSE' },
        { label: 'PyTorch BSD-3-Clause', href: 'https://github.com/pytorch/pytorch/blob/main/LICENSE' },
    ],
    foundry: [
        { label: 'Foundry BSD-3-Clause', href: 'https://github.com/RosettaCommons/foundry/blob/production/LICENSE.md' },
    ],
    gromacs: [
        { label: 'GROMACS LGPL-2.1+', href: 'https://manual.gromacs.org/2026.2/index.html#license' },
    ],
    laproteina: [
        { label: 'La-Proteina Code Apache-2.0', href: 'https://github.com/NVIDIA-BioNeMo/la-proteina/blob/main/LICENSE/license_code.txt' },
        { label: 'La-Proteina NVIDIA Open Model', href: 'https://github.com/NVIDIA-BioNeMo/la-proteina/blob/main/LICENSE/license_weights.txt' },
    ],
    ligandmpnn: [
        { label: 'LigandMPNN MIT', href: 'https://github.com/dauparas/LigandMPNN/blob/main/LICENSE' },
    ],
    mafft: [
        { label: 'MAFFT BSD', href: 'https://mafft.cbrc.jp/alignment/software/license.txt' },
    ],
    mdanalysis: [
        { label: 'MDAnalysis LGPL-3.0+', href: 'https://github.com/MDAnalysis/mdanalysis/blob/develop/LICENSE' },
    ],
    medaka: [
        { label: 'medaka ONT-PL-2.0', href: 'https://github.com/nanoporetech/medaka/blob/master/LICENSE' },
    ],
    minimap2: [
        { label: 'minimap2 MIT', href: 'https://github.com/lh3/minimap2/blob/master/LICENSE.txt' },
    ],
    modkit: [
        { label: 'modkit ONT-PL-1.0', href: 'https://github.com/nanoporetech/modkit/blob/master/LICENCE.txt' },
    ],
    muscle: [
        { label: 'MUSCLE GPL-3.0', href: 'https://github.com/rcedgar/muscle/blob/main/LICENSE' },
    ],
    neurosnap: [
        { label: 'Neurosnap Terms', href: 'https://neurosnap.ai/terms' },
    ],
    ont_signal_tools: [
        { label: 'slow5tools MIT', href: 'https://github.com/hasindu2008/slow5tools/blob/master/LICENSE' },
        { label: 'blue-crab MIT', href: 'https://github.com/Psy-Fer/blue-crab/blob/master/LICENSE' },
        { label: 'Squigualiser MIT', href: 'https://github.com/hiruna72/squigualiser/blob/master/LICENSE' },
        { label: 'Squigulator MIT', href: 'https://github.com/hasindu2008/squigulator/blob/master/LICENSE' },
    ],
    opendde: [
        { label: 'OpenDDE Code Apache-2.0', href: 'https://github.com/aurekaresearch/OpenDDE/blob/main/LICENSE' },
        { label: 'OpenDDE v2 Community License', href: 'https://github.com/aurekaresearch/OpenDDE/blob/main/LICENSE-OpenDDE-v2.md' },
    ],
    openfold3: [
        { label: 'OpenFold3 Apache-2.0', href: 'https://github.com/aqlaboratory/openfold-3/blob/main/LICENSE' },
    ],
    parmed: [
        { label: 'ParmEd LGPL', href: 'https://github.com/ParmEd/ParmEd/blob/master/README.md#license' },
    ],
    plannotate: [
        { label: 'pLannotate GPL-3.0', href: 'https://github.com/mmcguffi/pLannotate/blob/master/LICENSE' },
    ],
    ppiflow: [
        { label: 'PPIFlow CC BY-NC-SA 4.0', href: 'https://github.com/Mingchenchen/PPIFlow/blob/main/LICENSE.txt' },
    ],
    proteinmpnn: [
        { label: 'ProteinMPNN MIT', href: 'https://github.com/dauparas/ProteinMPNN/blob/main/LICENSE' },
    ],
    protenix: [
        { label: 'Protenix Code Apache-2.0', href: 'https://github.com/bytedance/Protenix/blob/main/LICENSE' },
        { label: 'Protenix-v2 Weights (Proprietary)', href: 'https://github.com/bytedance/Protenix#-latest-updates' },
    ],
    protonpottsmpnn: [
        { label: 'ProtonPottsMPNN MIT', href: 'https://github.com/christian-creator/ProtonPottsMPNN/blob/main/LICENSE' },
    ],
    pyrosetta: [
        { label: 'PyRosetta License', href: 'https://www.pyrosetta.org/home/licensing-pyrosetta' },
    ],
    pytorch_frustratometer: [
        { label: 'PyTorch Frustratometer CC-BY-4.0', href: 'https://github.com/ParraLab-ESBG/pytorch-frustratometer/blob/main/pyproject.toml' },
    ],
    rfantibody: [
        { label: 'RFantibody MIT', href: 'https://github.com/RosettaCommons/RFantibody/blob/main/LICENSE' },
    ],
    rfd4_proteina: [
        { label: 'RFD4-Proteina BSD-3-Clause', href: 'https://github.com/RosettaCommons/RFD4-Proteina/blob/main/LICENSE' },
    ],
    samtools: [
        { label: 'samtools MIT', href: 'https://github.com/samtools/samtools/blob/develop/LICENSE' },
    ],
    twilight: [
        { label: 'TWILIGHT MIT', href: 'https://github.com/TurakhiaLab/TWILIGHT/blob/main/LICENSE' },
    ],
    wf_clone_validation: [
        { label: 'wf-clone-validation ONT-PL-1.0', href: 'https://github.com/epi2me-labs/wf-clone-validation/blob/master/LICENSE' },
    ],
};

export const isModelDocumentationTopic = (value: string | null | undefined): value is ModelDocumentationTopic =>
    Boolean(value && Object.prototype.hasOwnProperty.call(MODEL_DOCUMENTATION_LINKS, value));

const collectUniqueLinks = (
    topics: readonly ModelDocumentationTopic[],
    registry: Record<ModelDocumentationTopic, readonly DocumentationLink[]>,
): DocumentationLink[] => {
    const seen = new Set<string>();
    const links: DocumentationLink[] = [];
    topics.forEach((topic) => {
        registry[topic].forEach((link) => {
            if (seen.has(link.href)) return;
            seen.add(link.href);
            links.push(link);
        });
    });
    return links;
};

export const getModelDocumentationLinks = (topics: readonly ModelDocumentationTopic[]): DocumentationLink[] =>
    collectUniqueLinks(topics, MODEL_DOCUMENTATION_LINKS);

export const getModelLicenseLinks = (topics: readonly ModelDocumentationTopic[]): DocumentationLink[] =>
    collectUniqueLinks(topics, MODEL_LICENSE_LINKS);
