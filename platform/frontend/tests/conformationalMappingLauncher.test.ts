import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';

const source = (relative: string) => readFileSync(resolve(process.cwd(), 'src/components', relative), 'utf8');

test('canonical launcher has dedicated backend-aware submission', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    assert.match(launcher, /protenix_v2_ensemble/);
    assert.match(launcher, /confornets/);
    assert.match(launcher, /external_import/);
    assert.match(launcher, /submitCmRequest/);
    assert.doesNotMatch(launcher, /serverPath|absolutePath/);
});

test('workflow display names the Protenix-first pipeline and downstream analysis', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    const submission = source('JobSubmission.tsx');
    const template = readFileSync(
        resolve(process.cwd(), '../api/config/templates/conformational_mapping.yaml'),
        'utf8',
    );

    for (const token of [
        'Complete-complex Protenix v2 ensembles',
        'Residue mapping',
        'PyTorch Frustratometer landscapes',
        'Support + ranking',
    ]) {
        assert.ok(`${launcher}\n${submission}\n${template}`.includes(token), `missing workflow display token: ${token}`);
    }
    assert.match(launcher, /ModelDocumentationLinks/);
    assert.match(launcher, /topics=\{\['protenix', 'confornets', 'pytorch_frustratometer'\]\}/);
});

test('launcher exposes lifecycle, failure, resource, and storage semantics', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    const viewer = source('conformationalMapping/ConformationalMappingViewer.tsx');
    for (const token of ['Planning storage', 'samples_per_seed', 'ordered_seeds']) assert.match(launcher, new RegExp(token));
    for (const token of ['cancelCmRequest', 'retryCmRequest', 'getCmFailureReceipts', 'getCmLogs']) assert.match(`${launcher}\n${viewer}`, new RegExp(token));
});

test('template state round-trips canonical launcher values', () => {
    const submission = source('JobSubmission.tsx');
    const state = source('jobSubmissionTemplateState.ts');
    assert.match(submission, /ConformationalMappingLauncher/);
    assert.match(state, /conformational_mapping/);
    assert.match(state, /ordered_seeds/);
    assert.match(submission, /bms\.conformational-mapping\.launcher\.v1/);
});

test('CM result shell uses the shared workbench with an explicit fullscreen canvas mode', () => {
    const viewer = source('conformationalMapping/ConformationalMappingViewer.tsx');
    assert.match(viewer, /from ['"]\.\.\/\.\.\/structureViewer\/StructureWorkbench['"]/);
    assert.match(viewer, /Workbench = StructureWorkbench/);
    assert.match(viewer, /<Workbench/);
    assert.doesNotMatch(viewer, /<MolstarViewer/);
    assert.doesNotMatch(viewer, /height=\{650\}/);
    assert.match(viewer, /data-cm-viewer-fullscreen/);
    assert.match(viewer, /requestFullscreen\(\)/);
    assert.match(viewer, /height="100%"/);
    assert.match(viewer, /showMetricWorkbench=\{false\}/);
    assert.match(viewer, /showSequenceTrack=\{false\}/);
    assert.match(viewer, /<FrustraWorkbench/);
    assert.match(viewer, /Structural hypotheses in API order/);
    assert.match(viewer, /Compare as structural overlay/);
    assert.match(viewer, /firstAlternative/);
    assert.match(viewer, /not time-resolved sampling or state populations/);
});

test('downloads use content-addressed CM request-scoped API identities', () => {
    const api = source('conformationalMapping/conformationalMappingApi.ts');
    const viewer = source('conformationalMapping/ConformationalMappingViewer.tsx');
    assert.match(api, /cmArtifactUrl/);
    assert.match(api, /encodeURIComponent\(artifactId\)/);
    assert.match(viewer, /cmArtifactUrl/);
    assert.doesNotMatch(viewer, /artifactJobId=/);
});

test('launcher exposes state-conditioned PyTorch Frustratometer comparison as an explicit typed payload option', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    const api = source('conformationalMapping/conformationalMappingApi.ts');
    assert.match(launcher, /State-landscape comparison/);
    assert.match(launcher, /payload\.state_landscape_comparison/);
    assert.match(api, /state_landscape_comparison\?:/);
});

test('launcher uses the shared global PyTorch Frustratometer settings plane with opt-in default and fail-closed enabled config', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    const api = source('conformationalMapping/conformationalMappingApi.ts');
    assert.match(launcher, /FrustratometerSettingsPanel/);
    assert.match(launcher, /useModelIntegrationConfig\(/);
    assert.match(launcher, /workflows\?\.conformational_mapping/);
    assert.match(launcher, /frustratometerConfigurationReady/);
    assert.match(launcher, /Run PyTorch Frustratometer/);
    assert.match(launcher, /frustratometerEnabled: false/);
    assert.match(launcher, /payload\.frustratometer_settings = enforceCmFrustratometerSettings/);
    assert.match(launcher, /hydrateFrustratometerSettings/);
    assert.match(api, /frustratometer_requiredness\?: CmFrustratometerRequiredness/);
    assert.match(api, /frustratometer_selection\?: CmFrustratometerSelection/);
    assert.match(api, /frustratometer_settings\?: FrustratometerSettings/);
});

test('launcher can register a pasted canonical protein sequence into the existing immutable source registry', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    const api = source('conformationalMapping/conformationalMappingApi.ts');
    assert.match(launcher, /Paste protein sequence/);
    assert.match(launcher, /registerPastedSequence/);
    assert.match(launcher, /new File\(\[canonicalSequence\], 'protein-sequence\.fasta'/);
    assert.match(launcher, /source_kind === 'protein_sequence'/);
    assert.match(launcher, /update\('sequenceId', source\.source_id\)/);
    assert.match(launcher, /RCSB PDB tie-in/);
    assert.match(launcher, /Search RCSB/);
    assert.match(launcher, /Register selected RCSB mmCIF/);
    assert.match(launcher, /searchCmRcsb/);
    assert.match(api, /registerCmRcsbMmcif/);
    assert.match(api, /sources\/rcsb/);
});

test('normal external import is mmCIF-only with server-derived snapshot authority', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    assert.match(launcher, /Protein mmCIF upload/);
    assert.match(launcher, /\.cif,\.mmcif/);
    assert.match(launcher, /source\.format === 'mmcif'/);
    assert.match(launcher, /External import accepts registered mmCIF handles only/);
    assert.match(launcher, /form\.importIds\.length !== 1/);
    assert.doesNotMatch(launcher, /<select multiple value=\{form\.importIds\}/);
    assert.doesNotMatch(launcher, /\.cif,\.mmcif,\.pdb/);
    assert.match(launcher, /Snapshot and residue identity are derived server-side from immutable staged bytes/);
    assert.doesNotMatch(
        launcher,
        /if \(form\.backend === 'external_import'\) \{\s*payload\.registered_snapshot_id/,
    );
    assert.doesNotMatch(launcher, /form\.snapshotId\) errors\.push\('Select the matching ordered complete-complex snapshot bundle/);
});

test('template makes Protenix-only controls conditional on the selected backend', () => {
    const template = readFileSync(resolve(process.cwd(), '../api/config/templates/conformational_mapping.yaml'), 'utf8');
    const paramBlock = (name: string): string => {
        const start = template.indexOf(`  - name: ${name}\n`);
        assert.notEqual(start, -1, `missing template parameter ${name}`);
        const next = template.indexOf('\n  - name: ', start + 1);
        return template.slice(start, next === -1 ? undefined : next);
    };

    for (const name of ['ordered_seeds', 'samples_per_seed', 'feature_policy']) {
        const block = paramBlock(name);
        assert.match(block, /condition:\s*
\s+param: backend\s*
\s+values: \[protenix_v2_ensemble, bioemu2_ensemble\]/);
    }
    assert.match(
        paramBlock('runtime_policy'),
        /condition:\s*
\s+param: backend\s*
\s+values: \[protenix_v2_ensemble\]/,
    );
    assert.match(
        paramBlock('bioemu2'),
        /condition:\s*
\s+param: backend\s*
\s+values: \[bioemu2_ensemble\]/,
    );
});

test('server-owned policy and singular external artifact contracts stay out of editable launcher state', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    const state = source('jobSubmissionTemplateState.ts');
    const template = readFileSync(resolve(process.cwd(), '../api/config/templates/conformational_mapping.yaml'), 'utf8');
    assert.match(launcher, /registered_artifact_ids/);
    assert.doesNotMatch(launcher, /form\.analysis/);
    assert.doesNotMatch(state, /analysis_policy|chain_id:|test_case_id:|benchmark_name:/);
    assert.match(template, /registered_artifact_ids/);
    assert.doesNotMatch(template, /name: registered_artifact_id,|name: analysis_policy/);
});

test('launcher is a full-width card-grid run workspace with one backend authority', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    assert.match(launcher, /data-bms-cm-launcher="canonical"/);
    assert.match(launcher, /className="w-full space-y-5 text-slate-200"/);
    assert.doesNotMatch(launcher, /mx-auto max-w-7xl/);
    assert.match(launcher, />Run record</);
    assert.match(launcher, />Scientific controls</);
    assert.match(launcher, />Source browser</);
    assert.match(launcher, />Input preview</);
    assert.match(launcher, />Pre-submit summary</);
    assert.doesNotMatch(launcher, />Backend<select/);
    assert.match(launcher, /data-cm-launcher-columns/);
    assert.match(launcher, /data-cm-launcher-column="record-source"/);
    assert.match(launcher, /data-cm-launcher-column="science-preview"/);
    assert.match(launcher, /grid items-start gap-5 xl:grid-cols-2/);
    assert.doesNotMatch(launcher, /order-[1-4] xl:order-[1-4]/);
    assert.match(launcher, /const effectivePayload = validationErrors\.length === 0 \? buildPayload\(\) : null/);
});

test('run notes and general CM source paths are typed without unrelated metadata systems', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    const api = source('conformationalMapping/conformationalMappingApi.ts');
    assert.match(launcher, /notes: string/);
    assert.match(api, /notes: string/);
    assert.match(launcher, /notes: form\.notes\.trim\(\)/);
    for (const label of ['Upload', 'Your Runs', 'RCSB', 'Cached']) {
        assert.match(launcher, new RegExp(`label: '${label}'`));
    }
    assert.doesNotMatch(launcher, /label: 'Presets'/);
    assert.doesNotMatch(launcher, /SAbDab|campaign|project(?!Request\b|DraftJson\b)/i);
});

test('launcher does not promote browser-augmented metadata into server-owned source identity', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    const api = source('conformationalMapping/conformationalMappingApi.ts');
    const sourceLabelBlock = launcher.match(/const sourceLabel = \(source: CmSource\): string => \{[\s\S]*?\n\};/)?.[0] || '';
    assert.match(sourceLabelBlock, /source\.source_id/);
    assert.doesNotMatch(sourceLabelBlock, /source\.metadata/);
    for (const authorityLabel of ['Selected input', 'Input authority']) {
        const start = launcher.indexOf(`>${authorityLabel}<`);
        assert.notEqual(start, -1, `missing ${authorityLabel} surface`);
        assert.doesNotMatch(launcher.slice(start, start + 900), /selectedSource\.metadata/);
    }
    assert.doesNotMatch(launcher, /const contextSource: CmSource|const sourceWithContext: CmSource/);
    assert.doesNotMatch(launcher, /normalizedMetadata|source\.metadata\]/);
    assert.doesNotMatch(api, /defaultRcsbModel|defaultRcsbSample/);
});

test('ConforNets starts with one explicit seed and server-derived chain authority', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    assert.match(launcher, /seeds: '101'/);
    assert.doesNotMatch(launcher, /selectedChainIds/);
    assert.match(launcher, /submission_policy/);
    assert.match(launcher, /availableChainIds/);
    assert.match(launcher, /managed_checkpoint === true/);
    assert.doesNotMatch(launcher, /metadata\.managed === true/);
    assert.match(launcher, /if \(!selectedSnapshot\) errors\.push/);
    assert.match(launcher, /if \(form\.configId && !selectedConfig\) errors\.push/);
    assert.match(launcher, /referenceSources\.length !== form\.referenceIds\.length/);
    assert.match(launcher, /if \(form\.task === 'transfer' && !selectedTransfer\) errors\.push/);
    assert.match(launcher, /form\.task === 'diversity' \|\| form\.task === 'mse'/);
    assert.doesNotMatch(launcher, />Chain ID<input/);
});


test('launcher and template state expose BioEmu2 all-atom ensemble backend, controls, and opt-in physicality filter', () => {
    const launcher = source('conformationalMapping/ConformationalMappingLauncher.tsx');
    const api = source('conformationalMapping/conformationalMappingApi.ts');
    const state = source('jobSubmissionTemplateState.ts');
    assert.match(launcher, /bioemu2_ensemble/);
    assert.match(launcher, /BioEmu2 \(All-Atom Ensemble\)/);
    assert.match(launcher, /Exclude physicality-rejected frames from Frustratometer/);
    assert.match(launcher, /Contact conditioning/);
    assert.match(launcher, /Compute pairwise CA-RMSD/);
    assert.match(api, /export interface CmBioEmu2Settings/);
    assert.match(api, /export interface CmCandidatePhysicality/);
    assert.match(api, /export interface CmBioEmu2MdsSummary/);
    assert.match(api, /bioemu2\?: CmBioEmu2Settings/);
    assert.match(state, /normalizeBioEmu2TemplateDraft/);
    assert.match(state, /serializeConformationalMappingTemplateDraft/);
});
