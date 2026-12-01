import { strict as assert } from 'node:assert';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { test } from 'node:test';
import { visibleLauncherTemplates } from '../src/lib/launcherCatalog.js';

import {
  MODEL_DOCUMENTATION_LINKS,
  getModelDocumentationLinks,
  type ModelDocumentationTopic,
} from '../src/components/modelDocumentationRegistry.js';
import {
  UNIQUE_WORKFLOW_MODEL_TOPICS,
  WORKFLOW_MODEL_INVENTORY,
  getUniqueWorkflowModelInventory,
  getWorkflowModelTopics,
} from '../src/components/workflowModelInventory.js';

const readSource = (...parts: string[]) => readFileSync(join(process.cwd(), ...parts), 'utf8');

const requireSnippet = (source: string, snippet: string) => {
  assert.ok(source.includes(snippet), `missing source snippet: ${snippet}`);
};

const rejectSnippet = (source: string, snippet: string) => {
  assert.ok(!source.includes(snippet), `stale source snippet still present: ${snippet}`);
};

const sourceBlock = (source: string, startNeedle: string, endNeedle: string): string => {
  const start = source.indexOf(startNeedle);
  assert.notEqual(start, -1, `missing source block start: ${startNeedle}`);
  const end = source.indexOf(endNeedle, start);
  assert.notEqual(end, -1, `missing source block end: ${endNeedle}`);
  return source.slice(start, end);
};

const expectedUniqueTopics: ModelDocumentationTopic[] = [
  'alphafold2',
  'bindcraft2',
  'boltz2',
  'boltzgen',
  'caliby',
  'complexa',
  'confornets',
  'disco',
  'esmfold2',
  'fampnn',
  'fold_cp',
  'laproteina',
  'ligandmpnn',
  'opendde',
  'ppiflow',
  'proteinmpnn',
  'protenix',
  'protonpottsmpnn',
  'pytorch_frustratometer',
  'rfd4_proteina',
];

test('model documentation linkout registry exposes compact shared DOI/GitHub/preprint contracts', () => {
  const componentSource = readSource('src', 'components', 'ModelDocumentationLinks.tsx');
  const registrySource = readSource('src', 'components', 'modelDocumentationRegistry.ts');

  requireSnippet(componentSource, 'data-bms-model-doc-linkouts="true"');
  requireSnippet(componentSource, 'data-doc-topics={topics.join');
  requireSnippet(componentSource, 'target="_blank"');
  requireSnippet(componentSource, 'rel="noreferrer"');

  requireSnippet(registrySource, 'export type ModelDocumentationTopic =');
  requireSnippet(registrySource, 'export const MODEL_DOCUMENTATION_LINKS');
  requireSnippet(registrySource, 'export const getModelDocumentationLinks');
  requireSnippet(registrySource, 'if (seen.has(link.href)) return;');

  for (const topic of expectedUniqueTopics) {
    assert.ok(MODEL_DOCUMENTATION_LINKS[topic]?.length > 0, `${topic} should have at least one linkout`);
  }

  const requiredLinkouts = [
    'https://docs.boltz.bio/',
    'https://doi.org/10.1101/2025.06.14.659707',
    'https://github.com/RosettaCommons/RFantibody',
    'https://doi.org/10.1101/2024.03.14.585103',
    'https://github.com/HannesStark/boltzgen',

    'https://github.com/aqlaboratory/confornets',
    'https://arxiv.org/abs/2604.18559',
    'https://github.com/richardshuai/fampnn',
    'https://doi.org/10.1101/2025.02.13.637498',
    'https://github.com/dauparas/ProteinMPNN',
    'https://doi.org/10.1126/science.add2187',
    'https://github.com/dauparas/LigandMPNN',
    'https://doi.org/10.1038/s41592-025-02626-1',
    'https://github.com/bytedance/Protenix',
    'https://doi.org/10.1101/2025.01.08.631967',
    'https://github.com/NVIDIA-Digital-Bio/la-proteina',
    'https://arxiv.org/abs/2507.09466',
    'https://github.com/DISCO-design/DISCO',
    'https://arxiv.org/abs/2604.05181',
    'https://github.com/Biohub/esm',
    'https://huggingface.co/biohub/ESMFold2-Fast',
    'https://biohub.ai/papers/esm_protein.pdf',
    'https://github.com/chaidiscovery/chai-lab',
    'https://doi.org/10.1101/2024.10.10.615955',
    'https://doi.org/10.1101/2025.09.30.679633',
    'https://doi.org/10.1101/2025.11.28.691195',
    'https://github.com/PacesaLab/BindCraft2',
    'https://github.com/NVIDIA-BioNeMo/Proteina-Complexa',
    'https://arxiv.org/abs/2603.27950',
    'https://github.com/christian-creator/ProtonPottsMPNN',
    'https://github.com/RosettaCommons/RFD4-Proteina',
    'https://rfd4-proteina.org/latest/',
    'https://rfd4-proteina.org/assets/paper/RFD4-Proteina.pdf',
  ];
  const allHrefs = new Set<string>(Object.values(MODEL_DOCUMENTATION_LINKS).flat().map((link) => link.href));
  for (const href of requiredLinkouts) {
    assert.ok(allHrefs.has(href), `missing required model linkout: ${href}`);
  }

  const deduped = getModelDocumentationLinks(['boltz2', 'fold_cp', 'boltz2']);
  assert.equal(deduped.filter((link) => link.href === 'https://docs.boltz.bio/').length, 1);
});

test('workflow model inventory is source-grounded and exposes the total unique model list', () => {
  const inventorySource = readSource('src', 'components', 'workflowModelInventory.ts');

  requireSnippet(inventorySource, 'WORKFLOW_MODEL_INVENTORY');
  requireSnippet(inventorySource, 'UNIQUE_WORKFLOW_MODEL_TOPICS');
  requireSnippet(inventorySource, 'platform/api/config/templates/structure_prediction.yaml');
  requireSnippet(inventorySource, 'platform/frontend/src/components/JobSubmission.tsx');
  requireSnippet(inventorySource, 'main.nf');
  requireSnippet(inventorySource, 'nextflow.config');

  assert.deepEqual(UNIQUE_WORKFLOW_MODEL_TOPICS, expectedUniqueTopics);
  assert.deepEqual(getUniqueWorkflowModelInventory().map((entry) => entry.topic), expectedUniqueTopics);
  for (const entry of getUniqueWorkflowModelInventory()) {
    assert.ok(entry.links.length > 0, `${entry.topic} should carry linkouts`);
  }

  const workflowsById = new Map(WORKFLOW_MODEL_INVENTORY.map((entry) => [entry.workflowId, entry]));
  assert.equal(workflowsById.has('mutagenesis'), false);
  assert.deepEqual(getWorkflowModelTopics('mutagenesis'), ['boltz2', 'fold_cp', 'protenix', 'opendde', 'esmfold2', 'pytorch_frustratometer']);
  assert.deepEqual(workflowsById.get('structure_prediction')?.modelTopics, ['boltz2', 'fold_cp', 'protenix', 'opendde', 'esmfold2', 'pytorch_frustratometer']);
  assert.equal(workflowsById.has('antibody_child'), false);
  assert.equal(workflowsById.has('antibody_denovo'), false);
  assert.deepEqual(workflowsById.get('binder_design')?.modelTopics, ['boltzgen', 'ppiflow', 'bindcraft2', 'fampnn', 'caliby', 'proteinmpnn', 'protonpottsmpnn', 'protenix', 'boltz2', 'esmfold2']);
  assert.deepEqual(getWorkflowModelTopics('antibody_denovo'), ['boltzgen', 'ppiflow', 'bindcraft2', 'fampnn', 'caliby', 'proteinmpnn', 'protonpottsmpnn', 'protenix', 'boltz2', 'esmfold2']);
  assert.deepEqual(workflowsById.get('protein_modification_experimental')?.modelTopics, ['rfd4_proteina', 'disco', 'laproteina', 'complexa', 'proteinmpnn', 'fampnn', 'ligandmpnn', 'caliby', 'protonpottsmpnn', 'protenix', 'boltz2', 'esmfold2']);
  assert.equal(workflowsById.has('protein_local_redesign'), false);
  assert.equal(workflowsById.has('protein_cad_experimental'), false);
  assert.equal(workflowsById.has('esmfold2'), false);
  assert.deepEqual(getWorkflowModelTopics('esmfold2'), ['boltz2', 'fold_cp', 'protenix', 'opendde', 'esmfold2', 'pytorch_frustratometer']);

  for (const workflow of WORKFLOW_MODEL_INVENTORY) {
    assert.ok(workflow.sourceFiles.length > 0, `${workflow.workflowId} should name source files`);
    assert.ok(workflow.modelTopics.length > 0, `${workflow.workflowId} should name model topics`);
  }
});

test('JobSubmission keeps workflow cards concise, hides Advanced Models, and routes method detail into linkouts', () => {
  const source = readSource('src', 'components', 'JobSubmission.tsx');

  requireSnippet(source, "import { ModelDocumentationLinks, getModelDocumentationLinks, type ModelDocumentationTopic } from './ModelDocumentationLinks';");
  const parameterSource = readSource('src', 'components', 'ModelParameterField.tsx');
  requireSnippet(source, "import { ParamField, compactUiCopy } from './ModelParameterField';");
  requireSnippet(source, '<ParamField');
  requireSnippet(parameterSource, 'export const compactUiCopy = (value: unknown, maxLength = 118): string => {');
  requireSnippet(parameterSource, 'compactUiCopy(param.description, 112)');
  requireSnippet(source, 'compactUiCopy(selectedMode.description, 120)');

  const modeToggle = sourceBlock(source, '{/* 2. Mode Toggle: workflow cards only; the raw model-picker tab stays hidden for now. */}', '{/* Templates Mode */}');
  requireSnippet(modeToggle, 'Workflows');
  requireSnippet(modeToggle, 'Experimental');
  rejectSnippet(modeToggle, 'Advanced (Models)');
  rejectSnippet(modeToggle, "setWizardMode('manual')");

  requireSnippet(source, 'const getTemplateDocumentationTopics = (');
  requireSnippet(source, 'launchParams?.workflow_model_topic');
  requireSnippet(source, 'template?.preset_params?.workflow_model_topic');
  requireSnippet(source, "return ['fold_cp', 'boltz2'];");
  requireSnippet(source, "return ['confornets'];");
  requireSnippet(source, "return ['esmfold2'];");
  requireSnippet(source, "return ['rfd4_proteina', 'disco', 'laproteina', 'complexa', 'proteinmpnn', 'fampnn', 'ligandmpnn', 'caliby', 'protonpottsmpnn', 'protenix', 'boltz2', 'esmfold2'];");
  requireSnippet(source, "return ['boltzgen', 'ppiflow', 'bindcraft2', 'fampnn', 'caliby', 'proteinmpnn', 'protonpottsmpnn', 'protenix', 'boltz2', 'esmfold2'];");
  requireSnippet(source, "return ['boltz2', 'fold_cp', 'protenix', 'esmfold2'];");

  requireSnippet(source, "return 'NVIDIA Fold-CP predictor inside Structure Prediction.';");
  requireSnippet(source, 'const visibleApiTemplates = useMemo(() => visibleLauncherTemplates(');
  rejectSnippet(source, "return 'Standalone ESMFold2 protein/complex fold.';");

  rejectSnippet(source, "if (template.id === 'esmfold2' || template.id === 'esmfold2_experimental') return 'EF';");
  rejectSnippet(source, 'const getCompactModelDescription');
  rejectSnippet(source, 'const getModelCardBadge');
  rejectSnippet(source, '>Select Model</label>');
  rejectSnippet(source, 'models.map((model: UntypedApiValue) =>');
  requireSnippet(source, 'getModelDocumentationLinks(docTopics)');
  requireSnippet(source, 'data-bms-workflow-doc-hover="true"');
  rejectSnippet(source, 'data-bms-model-doc-hover="true"');
  requireSnippet(source, 'topics={getModelDocumentationTopics(selectedModel)}');
  requireSnippet(source, 'group-hover/docs:flex');
  requireSnippet(source, 'Docs ({docLinks.length})');
  rejectSnippet(source, 'data-bms-workflow-doc-table="true"');
  rejectSnippet(source, "{docsExpanded ? 'Hide docs' : `Docs (${docLinks.length})`}");
  rejectSnippet(source, 'Hide docs');
  rejectSnippet(source, 'Docs available');
  requireSnippet(source, 'const visibleTemplateParams = useMemo(() => {');
  requireSnippet(source, 'const groupedTemplateParams = useMemo(() => {');
  requireSnippet(source, 'data-bms-template-config-shell="true"');
  requireSnippet(source, "'Model Orchestration'");
  requireSnippet(source, "'Outputs'");
  requireSnippet(source, 'templateManagerParams');
  requireSnippet(source, "setSelectedTemplateId('conformational_mapping')");
  requireSnippet(source, 'const matchedApiTemplate = apiTemplateId');
  requireSnippet(source, 'setSelectedTemplateId(apiTemplateId)');
  rejectSnippet(source, '{templateDetail.name} - Configuration');
  rejectSnippet(source, 'Stage Explanation');
  requireSnippet(parameterSource, 'data-bms-sequence-pdb-import-modal="true"');
  requireSnippet(parameterSource, "import { TargetAntigenSelector, type SelectedTarget } from './TargetAntigenSelector';");
  requireSnippet(parameterSource, "import { parsePDBFile, type Chain, type ParsedPDB } from '../utils/pdbUtils';");
  requireSnippet(parameterSource, 'Import from PDB');
  requireSnippet(parameterSource, 'handlePdbSequenceImportSelect');
  requireSnippet(parameterSource, 'applySequenceImport(chain.sequence');
  requireSnippet(parameterSource, 'updateParam(\'chain_id\', chainId)');
  requireSnippet(source, 'topics={getTemplateDocumentationTopics(templateDetail, params)}');
  requireSnippet(source, 'summary="Model docs update from the selected workflow model; launch controls stay here."');
  rejectSnippet(source, 'topics={getTemplateDocumentationTopics(templateDetail)}');
  rejectSnippet(source, 'summary="Docs carry method detail."');
  requireSnippet(source, 'topics={getModelDocumentationTopics(selectedModel)}');
  requireSnippet(source, 'summary="Docs linked; launch controls here."');

  rejectSnippet(source, 'Choose a preset workflow for your experiment goal:');
  rejectSnippet(source, 'Choose an active alpha workflow:');
  rejectSnippet(source, 'This template runs the following stages:');
  rejectSnippet(source, 'Method detail lives in maintained docs, not inline launcher prose.');
  rejectSnippet(source, 'Method background is linked out; this panel stays focused on launch controls.');
  rejectSnippet(source, 'Experimental workflows are isolated here on purpose');
  rejectSnippet(source, 'Frontier mode:');
  rejectSnippet(source, 'real integrations, but they are still alpha-grade systems intended for iterative frontier work');
  rejectSnippet(source, 'Launch RFantibody, BoltzGen nanobody, or seeded PPIFlow generation from one toolkit');
  rejectSnippet(source, 'Predict 3D protein, RNA, DNA, or complex structures from sequences using Boltz-2');
  rejectSnippet(source, 'Use RFdiffusion3 to locally remodel a selected region of an existing structure');
});

test('dedicated model launchers expose compact documentation linkouts instead of explainer panels', () => {
  const structureSource = readSource('src', 'components', 'StructurePredictionTemplate.tsx');


  requireSnippet(structureSource, "import { ModelDocumentationLinks, type ModelDocumentationTopic } from './ModelDocumentationLinks';");
  requireSnippet(structureSource, 'const structureDocumentationTopics = useMemo<ModelDocumentationTopic[]>(() => {');
  requireSnippet(structureSource, "if (isBoltzCpLaunch) return ['fold_cp', 'boltz2'];");
  requireSnippet(structureSource, "if (usesBoltz) topics.push('boltz2');");
  requireSnippet(structureSource, "if (usesEsmFold2) topics.push('esmfold2');");
  requireSnippet(structureSource, "return topics.length > 0 ? topics : ['boltz2'];");
  rejectSnippet(structureSource, "if (usesRf3) topics.push('rf3');");
  requireSnippet(structureSource, "if (usesProtenix) topics.push('protenix');");
  requireSnippet(structureSource, 'topics={structureDocumentationTopics}');
  requireSnippet(structureSource, 'NVIDIA Fold-CP Settings');
  requireSnippet(structureSource, 'OEM context parallelism');
  requireSnippet(structureSource, 'OEM DTensor context-parallel Boltz (2D / 1D).');
  requireSnippet(structureSource, 'Runtime knobs below; model docs linked above.');
  rejectSnippet(structureSource, 'NVIDIA Fold-CP runs the selected structure input with OEM DTensor context parallelism.');
  rejectSnippet(structureSource, 'Method background is linked out; this panel only exposes runtime knobs.');
  rejectSnippet(structureSource, 'Single-fold Boltz launcher with Fold-CP runtime controls below.');
  rejectSnippet(structureSource, 'Logical topology and DTensor details are linked out; launch controls stay action-first here.');
  rejectSnippet(structureSource, 'This workflow stays on single-fold Boltz mode and reuses the standard structure input flow.');


});
