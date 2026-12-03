import React from 'react';
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';

import {
    MODEL_DOCUMENTATION_LINKS,
    MODEL_LICENSE_LINKS,
    getModelDocumentationLinks,
    getModelLicenseLinks,
    isModelDocumentationTopic,
    type ModelDocumentationTopic,
} from '../../src/components/modelDocumentationRegistry';
import {
    WORKFLOW_MODEL_INVENTORY,
    getUniqueWorkflowModelInventory,
    getWorkflowModelTopics,
} from '../../src/components/workflowModelInventory';
import {
    getModelDocumentationTopics,
    getTemplateDocumentationTopics,
} from '../../src/features/jobSubmission/jobSubmissionHelpers';
import { ProtenixSettingsPanel } from '../../src/features/structurePrediction/ProtenixAndEsmSettingsPanel';
import { BoltzApiPanel } from '../../src/features/structurePrediction/BoltzSettingsPanel';
import { MsaOptionsPanel } from '../../src/features/structurePrediction/MsaOptionsPanel';
import { MsaHubView } from '../../src/components/MsaHubView';
import { ModelIntegrationControl } from '../../src/components/ModelIntegrationControl';
import { FrustratometerUploadPanel } from '../../src/components/frustratometer/FrustratometerUploadPanel';
import { FrustratometerCandidateHandoffPanel } from '../../src/components/frustratometer/FrustratometerCandidateHandoffPanel';
import { BindCraft2Campaign } from '../../src/components/BindCraft2Campaign';
import { ResequencePanel } from '../../src/components/ResequencePanel';
import { AutoAnnotatePanel } from '../../src/components/MolBioToolkit/AutoAnnotatePanel';
import AlignmentEditor from '../../src/components/alignments/AlignmentEditor';
import { ConformationalMappingLauncher } from '../../src/components/conformationalMapping/launcher/ConformationalMappingLauncher';
import { MolecularDynamicsTemplate } from '../../src/components/MolecularDynamicsTemplate';
import { ModelReferenceCard } from '../../src/components/ModelReferenceCard';
import { NANOPORE_DOC_LINKS, NANOPORE_LICENSE_LINKS } from '../../src/features/ngs/toolkit/types';
import { hydrateColabfoldMsaSettings, hydrateNeurosnapMsaSettings } from '../../src/lib/msaPolicy';
import * as apiModule from '../../src/lib/api';

let activeRoot: Root | null = null;
let activeHost: HTMLDivElement | null = null;

function mount(element: React.ReactElement): HTMLDivElement {
    activeHost = document.createElement('div');
    document.body.appendChild(activeHost);
    activeRoot = createRoot(activeHost);
    const queryClient = new QueryClient({
        defaultOptions: { queries: { retry: false } },
    });
    act(() => {
        activeRoot!.render(
            <QueryClientProvider client={queryClient}>
                <MemoryRouter>{element}</MemoryRouter>
            </QueryClientProvider>,
        );
    });
    return activeHost;
}

afterEach(() => {
    if (activeRoot) {
        act(() => {
            activeRoot!.unmount();
        });
        activeRoot = null;
    }
    if (activeHost) {
        activeHost.remove();
        activeHost = null;
    }
    vi.restoreAllMocks();
});

describe('Model documentation registry and workflow inventory coverage', () => {
    it('validates every registry entry has https URLs and fixes broken or outdated upstream links', () => {
        const topics = Object.keys(MODEL_DOCUMENTATION_LINKS) as ModelDocumentationTopic[];
        expect(topics.length).toBeGreaterThanOrEqual(40);
        for (const topic of topics) {
            expect(isModelDocumentationTopic(topic)).toBe(true);
            const links = getModelDocumentationLinks([topic]);
            expect(links.length).toBeGreaterThan(0);
            for (const link of links) {
                expect(link.label.trim().length).toBeGreaterThan(0);
                expect(link.href.startsWith('https://')).toBe(true);
                expect(link.href).not.toContain('engelberger/pytorch_frustratometer');
                expect(link.href).not.toContain('manual.gromacs.org/2025.3');
                expect(link.href).not.toContain('NVIDIA-Digital-Bio/la-proteina');
            }
        }
        expect(MODEL_DOCUMENTATION_LINKS.pytorch_frustratometer.some((l) => l.href === 'https://github.com/ParraLab-ESBG/pytorch-frustratometer')).toBe(true);
        expect(MODEL_DOCUMENTATION_LINKS.fampnn.some((l) => l.href === 'https://github.com/richardshuai/fampnn')).toBe(true);
        expect(MODEL_DOCUMENTATION_LINKS.fampnn.some((l) => l.href === 'https://github.com/PapenfussLab/fampnn')).toBe(true);
        expect(MODEL_DOCUMENTATION_LINKS.caliby.some((l) => l.href === 'https://github.com/ProteinDesignLab/caliby')).toBe(true);
        expect(MODEL_DOCUMENTATION_LINKS.ppiflow.some((l) => l.href === 'https://github.com/Mingchenchen/PPIFlow')).toBe(true);
        expect(MODEL_DOCUMENTATION_LINKS.fold_cp.some((l) => l.href === 'https://github.com/NVIDIA-BioNeMo/boltz-cp')).toBe(true);
        expect(MODEL_DOCUMENTATION_LINKS.bioemu2.some((l) => l.href === 'https://github.com/microsoft/bioemu2')).toBe(true);
        expect(MODEL_DOCUMENTATION_LINKS.gromacs.some((l) => l.href === 'https://manual.gromacs.org/2026.2/')).toBe(true);
    });

    it('provides verified https license linkouts for every model topic and workflow inventory entry', () => {
        const docTopics = Object.keys(MODEL_DOCUMENTATION_LINKS) as ModelDocumentationTopic[];
        const licTopics = Object.keys(MODEL_LICENSE_LINKS) as ModelDocumentationTopic[];
        expect(licTopics.sort()).toEqual([...docTopics].sort());
        for (const topic of docTopics) {
            const links = getModelLicenseLinks([topic]);
            expect(links.length, `expected license links for ${topic}`).toBeGreaterThan(0);
            for (const link of links) {
                expect(link.label.trim().length).toBeGreaterThan(0);
                expect(link.href.startsWith('https://')).toBe(true);
            }
        }
        expect(MODEL_LICENSE_LINKS.opendde.map((l) => l.href)).toEqual([
            'https://github.com/aurekaresearch/OpenDDE/blob/main/LICENSE',
            'https://github.com/aurekaresearch/OpenDDE/blob/main/LICENSE-OpenDDE-v2.md',
        ]);
        expect(MODEL_LICENSE_LINKS.ppiflow[0].label).toContain('CC BY-NC-SA 4.0');
        expect(MODEL_LICENSE_LINKS.bindcraft2[0].label).toContain('Source-Available');
        expect(MODEL_LICENSE_LINKS.protenix.map((l) => l.href)).toEqual([
            'https://github.com/bytedance/Protenix/blob/main/LICENSE',
            'https://github.com/bytedance/Protenix#-latest-updates',
        ]);
        expect(MODEL_LICENSE_LINKS.protenix[1].label).toContain('Proprietary');
        expect(MODEL_LICENSE_LINKS.alphafold2.map((l) => l.href)).toContain('https://github.com/google-deepmind/alphafold#model-parameters-license');
        expect(MODEL_LICENSE_LINKS.complexa.map((l) => l.href)).toContain('https://github.com/NVIDIA-BioNeMo/Proteina-Complexa/blob/dev/licenses/license_weights.txt');
        expect(MODEL_LICENSE_LINKS.laproteina.map((l) => l.href)).toContain('https://github.com/NVIDIA-BioNeMo/la-proteina/blob/main/LICENSE/license_weights.txt');
        for (const entry of getUniqueWorkflowModelInventory()) {
            expect(entry.licenseLinks.length, `expected inventory licenseLinks for ${entry.topic}`).toBeGreaterThan(0);
        }
        const ontLicenseHrefs = NANOPORE_LICENSE_LINKS.map((l) => l.href);
        expect(ontLicenseHrefs).toContain('https://github.com/nanoporetech/dorado/blob/master/LICENCE.txt');
        expect(ontLicenseHrefs).toContain('https://github.com/mmcguffi/pLannotate/blob/master/LICENSE');
        expect(ontLicenseHrefs).toContain('https://github.com/igvteam/igv.js/blob/master/LICENSE');
        expect(ontLicenseHrefs).toContain('https://github.com/nextflow-io/nextflow/blob/master/COPYING');
    });

    it('covers every workflow surface in WORKFLOW_MODEL_INVENTORY including MD, CM backends, alignments, and ONT', () => {
        const byId = new Map(WORKFLOW_MODEL_INVENTORY.map((entry) => [entry.workflowId, entry]));
        expect(byId.get('conformational_mapping')?.modelTopics).toEqual(
            expect.arrayContaining(['protenix', 'opendde', 'bioemu2', 'confornets', 'pytorch_frustratometer']),
        );
        expect(byId.get('molecular_dynamics')?.modelTopics).toEqual(
            expect.arrayContaining(['gromacs', 'ambertools', 'parmed', 'mdanalysis']),
        );
        expect(byId.get('binder_design')?.modelTopics).toEqual(
            expect.arrayContaining(['boltzgen', 'ppiflow', 'bindcraft2', 'opendde', 'pyrosetta', 'antifold', 'anarcii', 'pytorch_frustratometer']),
        );
        expect(byId.get('protein_modification_experimental')?.modelTopics).toEqual(
            expect.arrayContaining(['rfd4_proteina', 'openfold3', 'alphafold2', 'disco', 'laproteina', 'complexa', 'opendde', 'foundry']),
        );
        expect(byId.get('family_msa_protein')?.modelTopics).toEqual(['mafft', 'muscle', 'famsa']);
        expect(byId.get('family_msa_nucleic')?.modelTopics).toEqual(['mafft', 'muscle', 'twilight']);
        expect(byId.get('nanopore')?.modelTopics).toEqual(
            expect.arrayContaining(['dorado', 'modkit', 'wf_clone_validation', 'medaka', 'minimap2', 'samtools', 'plannotate', 'ont_signal_tools']),
        );
        expect(byId.get('dna_polymerase')?.modelTopics).toContain('fampnn');
        expect(getWorkflowModelTopics('molecular_dynamics')).toContain('ambertools');
    });

    it('resolves non-empty documentation topics for every enabled BMS model ID in Manual and Native mode', () => {
        const modelIds = [
            'antibody_child', 'antibody_denovo', 'bindcraft2', 'binder_refinement', 'boltz2',
            'boltz_cp_experimental', 'boltzgen', 'boltzgen_child', 'caliby_binder',
            'caliby_experimental', 'complexa', 'conformational_mapping', 'esmfold2',
            'family_msa_nucleic', 'family_msa_protein', 'fampnn', 'fampnn_child', 'laproteina',
            'ligandmpnn', 'molecular_dynamics', 'nanopore', 'opendde', 'ppiflow',
            'protein_modification_experimental', 'proteinmpnn', 'protenix', 'protonpottsmpnn',
            'pytorch_frustratometer', 'rfd4_proteina',
        ];
        for (const id of modelIds) {
            const topics = getModelDocumentationTopics({ id });
            expect(topics.length, `expected doc topics for model ${id}`).toBeGreaterThan(0);
            expect(getModelDocumentationLinks(topics).length).toBeGreaterThan(0);
        }
        expect(getModelDocumentationTopics({ id: 'opendde' })).toEqual(['opendde']);
        expect(getModelDocumentationTopics({ id: 'ppiflow' })).toEqual(['ppiflow']);
        expect(getModelDocumentationTopics({ id: 'fampnn' })).toEqual(['fampnn']);
        expect(getModelDocumentationTopics({ id: 'caliby_experimental' })).toEqual(['caliby']);
        expect(getModelDocumentationTopics({ id: 'pytorch_frustratometer' })).toEqual(['pytorch_frustratometer']);
        expect(getTemplateDocumentationTopics({ id: 'conformational_mapping' })).toContain('bioemu2');
        expect(getTemplateDocumentationTopics({ id: 'molecular_dynamics' })).toContain('mdanalysis');
        expect(getTemplateDocumentationTopics({ id: 'custom' }, { workflow_model_topic: 'bioemu2' })).toEqual(['bioemu2']);
    });

    it('includes complete ONT tool linkouts in NANOPORE_DOC_LINKS', () => {
        const hrefs = NANOPORE_DOC_LINKS.map((link) => link.href);
        expect(hrefs).toContain('https://software-docs.nanoporetech.com/dorado/latest/');
        expect(hrefs).toContain('https://github.com/nanoporetech/medaka');
        expect(hrefs).toContain('https://github.com/samtools/samtools');
        expect(hrefs).toContain('https://github.com/mmcguffi/pLannotate');
        expect(hrefs).toContain('https://github.com/hasindu2008/slow5tools');
        expect(hrefs).toContain('https://github.com/Psy-Fer/blue-crab');
        expect(hrefs).toContain('https://github.com/hiruna72/squigualiser');
        expect(hrefs).toContain('https://github.com/hasindu2008/squigulator');
    });
});

describe('Mounted workflow surface documentation linkouts', () => {
    it('renders Protenix doc linkouts inside ProtenixSettingsPanel', () => {
        const host = mount(
            <ProtenixSettingsPanel
                protenixModelWeights="protenix-v2"
                setProtenixModelWeights={vi.fn()}
                protenixUseMsa={true}
                setProtenixUseMsa={vi.fn()}
                protenixTargetGeometryMode="flexible"
                setProtenixTargetGeometryMode={vi.fn()}
                protenixSeeds="42"
                setProtenixSeeds={vi.fn()}
                protenixNSample={5}
                setProtenixNSample={vi.fn()}
                protenixNStep={200}
                setProtenixNStep={vi.fn()}
                protenixNCycle={10}
                setProtenixNCycle={vi.fn()}
            />,
        );
        const hrefs = Array.from(host.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(hrefs).toContain('https://github.com/bytedance/Protenix');
    });

    it('renders Boltz doc linkouts inside BoltzApiPanel', () => {
        const host = mount(
            <BoltzApiPanel
                boltzApiStatus={null}
                boltzUseMsa={true}
                setBoltzUseMsa={vi.fn()}
                boltzNumSamples={1}
                setBoltzNumSamples={vi.fn()}
                boltzApiEstimate={null}
                boltzApiEstimateApproved={false}
                setBoltzApiEstimateApproved={vi.fn()}
                boltzApiEstimateError={null}
            />,
        );
        const hrefs = Array.from(host.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(hrefs).toContain('https://docs.boltz.bio/');
        expect(hrefs).toContain('https://github.com/jwohlwend/boltz');
    });

    it('renders ColabFold and Neurosnap doc linkouts in MsaOptionsPanel and MsaHubView', () => {
        const host = mount(
            <MsaOptionsPanel
                showMsaOptions={true}
                setShowMsaOptions={vi.fn()}
                msaCacheSummary="No cache"
                msaCacheLoading={false}
                msaCacheError={null}
                msaCacheReady={false}
                msaProvider="auto"
                onSelectMsaProvider={vi.fn()}
                colabfoldMsa={hydrateColabfoldMsaSettings({})}
                setColabfoldMsa={vi.fn()}
                neurosnapMsa={hydrateNeurosnapMsaSettings({})}
                setNeurosnapMsa={vi.fn()}
                colabfoldEndpointConfigurable={false}
                colabfoldApiHost=""
                setColabfoldApiHost={vi.fn()}
                colabfoldApiMinInterval={1}
                setColabfoldApiMinInterval={vi.fn()}
                colabfoldApiPollInterval={5}
                setColabfoldApiPollInterval={vi.fn()}
                msaCacheOnly={false}
                setMsaCacheOnly={vi.fn()}
                msaForceRefresh={false}
                setMsaForceRefresh={vi.fn()}
                msaAllowEmptyFallback={false}
                setMsaAllowEmptyFallback={vi.fn()}
            />,
        );
        const hrefs = Array.from(host.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(hrefs).toContain('https://github.com/sokrypton/ColabFold');
        expect(hrefs).toContain('https://neurosnap.ai/docs/');

        act(() => { activeRoot!.unmount(); });
        activeRoot = null;
        activeHost!.remove();
        activeHost = null;

        const hubHost = mount(
            <MsaHubView
                isOpen={true}
                onToggle={vi.fn()}
                onClose={vi.fn()}
                indicatorClass="bg-emerald-400"
                providers={[
                    { id: 'colabfold_api', label: 'ColabFold API', configured: true, ready: true, source: 'default', needs_key: false, needs_controller: false, controller_enabled: true, endpoint_configurable: false },
                    { id: 'neurosnap_api', label: 'Neurosnap API', configured: false, ready: false, source: 'none', needs_key: true, needs_controller: false, controller_enabled: false, endpoint_configurable: false },
                ]}
                providersLoaded={true}
                busyProvider={null}
                error={null}
                onSaveCredential={vi.fn()}
                onClearCredential={vi.fn()}
                onSetController={vi.fn()}
            />,
        );
        const hubHrefs = Array.from(hubHost.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(hubHrefs).toContain('https://github.com/sokrypton/ColabFold');
        expect(hubHrefs).toContain('https://neurosnap.ai/docs/');
    });

    it('renders corrected PyTorch Frustratometer links on integration, upload, and handoff panels', () => {
        const host = mount(
            <div>
                <ModelIntegrationControl
                    modelId="pytorch_frustratometer"
                    workflowId="structure_prediction"
                    checked={false}
                    onChange={vi.fn()}
                    fallbackLabel="Frustration analysis"
                />
                <FrustratometerUploadPanel />
                <FrustratometerCandidateHandoffPanel />
            </div>,
        );
        const parraLinks = Array.from(host.querySelectorAll('a[href="https://github.com/ParraLab-ESBG/pytorch-frustratometer"]'));
        expect(parraLinks).toHaveLength(3);
    });

    it('renders BindCraft2, AlphaFold2, and ProteinMPNN doc linkouts in BindCraft2Campaign', () => {
        const host = mount(
            <BindCraft2Campaign
                name="Test campaign"
                onNameChange={vi.fn()}
                onBack={vi.fn()}
                generatorChooser={<div />}
                requestedSettings={{}}
                preview={null}
                previewBusy={false}
                submitting={false}
                onPreview={vi.fn()}
                onLaunch={vi.fn()}
                onOpenLibrary={vi.fn()}
                executionTarget={<div />}
                library={null}
            >
                <div />
            </BindCraft2Campaign>,
        );
        const hrefs = Array.from(host.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(hrefs).toContain('https://github.com/PacesaLab/BindCraft2');
        expect(hrefs).toContain('https://github.com/google-deepmind/alphafold');
        expect(hrefs).toContain('https://github.com/dauparas/ProteinMPNN');
    });

    it('renders dynamic engine and validator doc linkouts in ResequencePanel', () => {
        const host = mount(
            <ResequencePanel
                initialValues={{ seq_method: 'caliby', structure_validators: ['opendde_v2', 'boltz2'], msa_provider: 'neurosnap_api' }}
            />,
        );
        const hrefs = Array.from(host.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(hrefs).toContain('https://github.com/ProteinDesignLab/caliby');
        expect(hrefs).toContain('https://github.com/aurekaresearch/OpenDDE');
        expect(hrefs).toContain('https://github.com/jwohlwend/boltz');
        expect(hrefs).toContain('https://neurosnap.ai/docs/');
    });

    it('renders pLannotate doc linkouts inside MolBio AutoAnnotatePanel', () => {
        const host = mount(
            <AutoAnnotatePanel
                isOpen={true}
                onClose={vi.fn()}
                onAnnotate={vi.fn()}
                onClearAnnotations={vi.fn()}
                onImportAnnotations={vi.fn()}
                onRetrieveNcbi={vi.fn()}
                onRetrieveAddgene={vi.fn()}
                annotationSourceStatus={null}
                isAnnotating={false}
                hasSequence={true}
                featureCount={0}
                sequenceLength={4200}
                isCircular={true}
            />,
        );
        const hrefs = Array.from(host.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(hrefs).toContain('https://github.com/mmcguffi/pLannotate');
    });

    it('renders molecule-aware engine doc linkouts in AlignmentEditor', () => {
        const proteinHost = mount(<AlignmentEditor model="family_msa_protein" initialMolecule="protein" />);
        const proteinHrefs = Array.from(proteinHost.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(proteinHrefs).toContain('https://mafft.cbrc.jp/alignment/software/');
        expect(proteinHrefs).toContain('https://github.com/rcedgar/muscle');
        expect(proteinHrefs).toContain('https://github.com/refresh-bio/FAMSA');
        expect(proteinHrefs).not.toContain('https://github.com/TurakhiaLab/TWILIGHT');

        act(() => { activeRoot!.unmount(); });
        activeRoot = null;
        activeHost!.remove();
        activeHost = null;

        const dnaHost = mount(<AlignmentEditor model="family_msa_nucleic" initialMolecule="dna" />);
        const dnaHrefs = Array.from(dnaHost.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(dnaHrefs).toContain('https://mafft.cbrc.jp/alignment/software/');
        expect(dnaHrefs).toContain('https://github.com/rcedgar/muscle');
        expect(dnaHrefs).toContain('https://github.com/TurakhiaLab/TWILIGHT');
        expect(dnaHrefs).not.toContain('https://github.com/refresh-bio/FAMSA');
    });

    it('renders BioEmu2, OpenDDE, Protenix, ConforNets, and Frustratometer links in ConformationalMappingLauncher', () => {
        const host = mount(<ConformationalMappingLauncher onBack={vi.fn()} />);
        const hrefs = Array.from(host.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(hrefs).toContain('https://github.com/bytedance/Protenix');
        expect(hrefs).toContain('https://github.com/aurekaresearch/OpenDDE');
        expect(hrefs).toContain('https://github.com/microsoft/bioemu2');
        expect(hrefs).toContain('https://github.com/aqlaboratory/confornets');
        expect(hrefs).toContain('https://github.com/ParraLab-ESBG/pytorch-frustratometer');
    });

    it('renders GROMACS 2026.2, AmberTools, ParmEd, and MDAnalysis links in MolecularDynamicsTemplate', () => {
        const host = mount(<MolecularDynamicsTemplate onBack={vi.fn()} />);
        const hrefs = Array.from(host.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(hrefs).toContain('https://manual.gromacs.org/2026.2/');
        expect(hrefs).toContain('https://ambermd.org/AmberTools.php');
        expect(hrefs).toContain('https://github.com/ParmEd/ParmEd');
        expect(hrefs).toContain('https://www.mdanalysis.org/');
    });

    it('falls back to registry doc links in ModelReferenceCard when API engine_references is unavailable', async () => {
        vi.spyOn(apiModule, 'fetchModelById').mockRejectedValueOnce(new Error('offline'));
        const host = mount(<ModelReferenceCard model="rfd4_proteina" />);
        await act(async () => {
            await new Promise((resolve) => setTimeout(resolve, 20));
        });
        const hrefs = Array.from(host.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(hrefs).toContain('https://github.com/RosettaCommons/RFD4-Proteina');
        expect(hrefs).toContain('https://github.com/aqlaboratory/openfold-3');
        expect(hrefs).toContain('https://github.com/RosettaCommons/RFD4-Proteina/blob/main/LICENSE');
    });

    it('renders license linkouts as the second section across mounted workflow surfaces', () => {
        const cmHost = mount(<ConformationalMappingLauncher onBack={vi.fn()} />);
        const cmLicSection = cmHost.querySelector('[data-bms-model-license-linkouts="true"]');
        expect(cmLicSection).toBeTruthy();
        const cmLicHrefs = Array.from(cmLicSection!.querySelectorAll('a')).map((a) => a.getAttribute('href'));
        expect(cmLicHrefs).toContain('https://github.com/aurekaresearch/OpenDDE/blob/main/LICENSE-OpenDDE-v2.md');
        expect(cmLicHrefs).toContain('https://github.com/microsoft/bioemu2/blob/main/LICENSE');
        expect(cmLicHrefs).toContain('https://github.com/bytedance/Protenix/blob/main/LICENSE');
        expect(cmLicHrefs).toContain('https://github.com/bytedance/Protenix#-latest-updates');
        expect(cmLicHrefs).toContain('https://github.com/aqlaboratory/confornets/blob/main/LICENSE');

        act(() => { activeRoot!.unmount(); });
        activeRoot = null;
        activeHost!.remove();
        activeHost = null;

        const bc2Host = mount(
            <BindCraft2Campaign
                name="Lic test"
                onNameChange={vi.fn()}
                onBack={vi.fn()}
                generatorChooser={<div />}
                requestedSettings={{}}
                preview={null}
                previewBusy={false}
                submitting={false}
                onPreview={vi.fn()}
                onLaunch={vi.fn()}
                onOpenLibrary={vi.fn()}
                executionTarget={<div />}
                library={null}
            >
                <div />
            </BindCraft2Campaign>,
        );
        const bc2LicHrefs = Array.from(bc2Host.querySelectorAll('[data-bms-model-license-linkouts="true"] a')).map((a) => a.getAttribute('href'));
        expect(bc2LicHrefs).toContain('https://github.com/PacesaLab/BindCraft2/blob/main/LICENSE');
        expect(bc2LicHrefs).toContain('https://github.com/google-deepmind/alphafold#model-parameters-license');
        expect(bc2LicHrefs).toContain('https://github.com/dauparas/ProteinMPNN/blob/main/LICENSE');

        act(() => { activeRoot!.unmount(); });
        activeRoot = null;
        activeHost!.remove();
        activeHost = null;

        const msaHost = mount(
            <MsaHubView
                isOpen={true}
                onToggle={vi.fn()}
                onClose={vi.fn()}
                indicatorClass="bg-emerald-400"
                providers={[
                    { id: 'colabfold_api', label: 'ColabFold API', configured: true, ready: true, source: 'default', needs_key: false, needs_controller: false, controller_enabled: true, endpoint_configurable: false },
                    { id: 'neurosnap_api', label: 'Neurosnap API', configured: false, ready: false, source: 'none', needs_key: true, needs_controller: false, controller_enabled: false, endpoint_configurable: false },
                ]}
                providersLoaded={true}
                busyProvider={null}
                error={null}
                onSaveCredential={vi.fn()}
                onClearCredential={vi.fn()}
                onSetController={vi.fn()}
            />,
        );
        const msaLicHrefs = Array.from(msaHost.querySelectorAll('a[data-bms-model-license-linkouts="true"]')).map((a) => a.getAttribute('href'));
        expect(msaLicHrefs).toContain('https://github.com/sokrypton/ColabFold/blob/main/LICENSE');
        expect(msaLicHrefs).toContain('https://neurosnap.ai/terms');

        act(() => { activeRoot!.unmount(); });
        activeRoot = null;
        activeHost!.remove();
        activeHost = null;

        const micHost = mount(
            <ModelIntegrationControl
                modelId="pytorch_frustratometer"
                workflowId="structure_prediction"
                checked={false}
                onChange={vi.fn()}
                fallbackLabel="Frustration analysis"
            />,
        );
        const micLicHrefs = Array.from(micHost.querySelectorAll('a[data-bms-model-license-linkouts="true"]')).map((a) => a.getAttribute('href'));
        expect(micLicHrefs).toContain('https://github.com/ParraLab-ESBG/pytorch-frustratometer/blob/main/pyproject.toml');
    });
});
