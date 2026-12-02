import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'
import { defineConfig, globalIgnores } from 'eslint/config'

// Shrink-only allowlist of legacy large files. Remove entries as files are split;
// do not add new files here.
const LEGACY_LARGE_FILES = [
      "src/components/AnalyticsDashboard.tsx",
      "src/components/AntibodyDenovoTemplate.tsx",
      "src/components/BioXpCockpit.tsx",
      "src/components/BioXpMethodDeckWorkbench.tsx",
      "src/components/BioXpOperatorControlTabs.tsx",
      "src/components/CohortAnalytics.tsx",
      "src/components/ColabWorkerFleet.tsx",
      "src/components/Dashboard.tsx",
      "src/components/DataViewerLanding.tsx",
      "src/components/FrameworkBrowser.tsx",
      "src/components/InfraLiveTelemetry.tsx",
      "src/components/JobQueuePanel.tsx",
      "src/components/JobSubmission.tsx",
      "src/components/Layout.tsx",
      "src/components/MDResultsPane.tsx",
      "src/components/MetricCharts.tsx",
      "src/components/MolBioToolkit/GCContentTrack.tsx",
      "src/components/MolBioToolkit/MolBioToolkitV2.tsx",
      "src/components/MolBioToolkit/MolecularInputModal.tsx",
      "src/components/MolBioToolkit/SequenceViewer.tsx",
      "src/components/MolBioToolkit/panels/AlignmentPanel.tsx",
      "src/components/MolBioToolkit/panels/AssemblyPanel.tsx",
      "src/components/MolBioToolkit/panels/FeaturePanel.tsx",
      "src/components/MolBioToolkit/panels/PCRPanel.tsx",
      "src/components/MolBioToolkit/panels/PrimerPanel.tsx",
      "src/components/MolBioToolkit/panels/RnaStructurePanel.tsx",
      "src/components/MolBioToolkit/panels/SearchPanel.tsx",
      "src/components/MolBioToolkit/utils/nucleotides.ts",
      "src/components/MolBioToolkit/utils/selectionActions.ts",
      "src/components/MolecularDynamicsNativeSettings.tsx",
      "src/components/MolecularDynamicsTemplate.tsx",
      "src/components/NGSToolkit.tsx",
      "src/components/NanoporeTemplate.tsx",
      "src/components/NativeBinderGenerationResults.tsx",
      "src/components/PlotlyFigureTools.tsx",
      "src/components/ProteinModificationTemplate.tsx",
      "src/components/QualitySettingsPanel.tsx",
      "src/components/ResultsViewer.tsx",
      "src/components/StructureMutagenesisPanel.tsx",
      "src/components/StructurePredictionTemplate.tsx",
      "src/components/StructureViewerPane.tsx",
      "src/components/TargetAntigenSelector.tsx",
      "src/components/conformationalMapping/BioEmu2PropagationPanel.tsx",
      "src/components/conformationalMapping/ConformationalMappingLauncher.tsx",
      "src/components/conformationalMapping/ConformationalMappingViewer.tsx",
      "src/components/conformationalMapping/conformationalMappingApi.ts",
      "src/components/conformationalMapping/conformationalMappingSemantics.ts",
      "src/components/dashboard/JobQueueTable.tsx",
      "src/components/dashboard/SystemResources.tsx",
      "src/components/designOutputSource.ts",
      "src/components/frustratometer/FrustratometerPlotlyAnalytics.tsx",
      "src/components/frustratometer/FrustratometerResultsViewer.tsx",
      "src/components/frustratometer/frustratometerPlotlyModel.ts",
      "src/components/molecularDynamicsUiState.ts",
      "src/components/ngs/OntFastqQcResultPanel.tsx",
      "src/components/ngs/OntInstrumentPanel.tsx",
      "src/components/ngs/OntRawSignalPanel.tsx",
      "src/components/ngs/ReadAndSignalWorkbench.tsx",
      "src/components/project-manager/ProjectHubPage.tsx",
      "src/components/qualitySettingsLogic.ts",
      "src/components/structurePredictionUiState.ts",
      "src/components/structureViewerSemantics.ts",
      "src/lib/api.ts",
      "src/lib/bioxpClient.ts",
      "src/lib/frustratometerApi.ts",
      "src/lib/goldenGateDesign.ts",
      "src/lib/ngsAlignmentSession.ts",
      "src/lib/ngsAlignmentViewer.ts",
      "src/lib/ontFastqQcResult.ts",
      "src/lib/plotlyFigureTools.ts",
      "src/lib/projectManager.ts",
      "src/structureViewer/StructureViewerHost.tsx",
      "src/structureViewer/adapters/MolstarDirectAdapter.ts",
      "src/structureViewer/runtime/StructureSceneController.ts",
      "src/utils/mutationUtils.ts",
      "src/utils/pdbUtils.ts",
]

export default defineConfig([
  globalIgnores(['dist', 'alignment-viewers/**/dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      js.configs.recommended,
      tseslint.configs.recommended,
      reactHooks.configs.flat.recommended,
      reactRefresh.configs.vite,
    ],
    languageOptions: {
      ecmaVersion: 2020,
      globals: globals.browser,
    },
    rules: {
      'react-hooks/preserve-manual-memoization': 'off',
      'react-hooks/set-state-in-effect': 'off',
      'no-restricted-imports': [
        'error',
        {
          paths: [
            { name: 'redux', message: 'Redux has been removed; use React Query or local/context state.' },
            { name: 'react-redux', message: 'Redux has been removed; use React Query or local/context state.' },
            { name: 'redux-form', message: 'Redux has been removed; use standard controlled inputs and src/components/ui/.' },
            { name: 'redux-thunk', message: 'Redux has been removed; use React Query.' },
          ],
          patterns: [
            {
              group: ['@blueprintjs/*'],
              message: 'BlueprintJS has been removed; use primitives from src/components/ui/.',
            },
          ],
        },
      ],
    },
  },
  {
    files: ['src/**/*.{ts,tsx}'],
    ignores: [...LEGACY_LARGE_FILES, 'src/**/__tests__/**'],
    rules: {
      'max-lines': ['error', { max: 500, skipBlankLines: true, skipComments: true }],
    },
  },
  {
    files: ['tests/**/*.{ts,tsx}'],
    ignores: ['tests/vitest/scientificStructureBytesMounted.test.tsx', 'tests/vitest/boltzgenAnalyticsMounted.test.tsx', 'tests/vitest/canonicalAnalyticsMounted.test.tsx', 'tests/vitest/maturationEvidenceMounted.test.tsx', 'tests/vitest/wp06ExecutionSettingsMounted.test.tsx', 'tests/fixtures/**'],
    rules: {
      'no-restricted-imports': [
        'error',
        {
          paths: [
            {
              name: 'fs',
              message: 'Do not write source-text grep tests using fs.readFileSync; test mounted UI behavior instead.',
            },
            {
              name: 'node:fs',
              message: 'Do not write source-text grep tests using node:fs; test mounted UI behavior instead.',
            },
          ],
        },
      ],
    },
  },
])
