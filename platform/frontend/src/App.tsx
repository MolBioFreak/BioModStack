import { lazy, Suspense } from 'react';
import { Navigate, Routes, Route, useLocation, useParams } from 'react-router-dom';
import { Layout } from './components/Layout';
import { ExecutionPlacementProvider } from './contexts/ExecutionPlacementContext';
import { GlobalExperimentProvider } from './components/experiments/GlobalExperimentContext';
import { DesktopShellNotifications } from './runtime/DesktopShellNotifications';
import { useResolvedBmsFeatures } from './runtime/installFeatures';

const NgsMolBioProjectHub = lazy(() => import('./components/molbio-ngs/NgsMolBioProjectHub'));

const Dashboard = lazy(() => import('./components/Dashboard').then((module) => ({ default: module.Dashboard })));
const ProjectCmSourcePage = lazy(() => import('./components/conformationalMapping/ProjectCmSourcePage'));
const ProjectAnalyticsPage = lazy(() => import('./features/projectAnalytics/ProjectAnalyticsPage'));
const SubjectAnalysis = lazy(() => import('./features/projectAnalytics/ProjectAnalyticsPage').then(m=>({default:m.SubjectAnalysis})));
const SubjectLibrary = lazy(() => import('./features/subjects/SubjectLibrary'));
const ProjectManager = lazy(() => import('./pages/ProjectManager').then((module) => ({ default: module.ProjectManager })));
const JobSubmission = lazy(() => import('./components/JobSubmission').then((module) => ({ default: module.JobSubmission })));
const ResultsViewer = lazy(() => import('./components/ResultsViewer').then((module) => ({ default: module.ResultsViewer })));
const JobDetailPage = lazy(() => import('./components/JobDetailPage').then((module) => ({ default: module.JobDetailPage })));
const MolBioToolkitV2 = lazy(() => import('./components/MolBioToolkit/indexV2').then((module) => ({ default: module.MolBioToolkitV2 })));
const NGSToolkit = lazy(() => import('./components/NGSToolkit').then((module) => ({ default: module.NGSToolkit })));
const BioXpCockpit = lazy(() => import('./components/BioXpCockpit').then((module) => ({ default: module.BioXpCockpit })));
const StatsToolkitLauncher = lazy(() => import('./components/StatsToolkitLauncher').then((module) => ({ default: module.StatsToolkitLauncher })));
const AlignmentPage = lazy(() => import('./components/alignments/AlignmentPage'));
const ToolsInstaller = lazy(() => import('./components/ToolsInstaller').then((module) => ({ default: module.ToolsInstaller })));

function RouteLoadingFallback() {
  return (
    <div className="flex min-h-[24rem] items-center justify-center px-6 text-sm text-content-secondary">
      Loading BioModStack workspace…
    </div>
  );
}

function OptionalModuleUnavailable({ moduleName, flagName }: { moduleName: string; flagName: string }) {
  return (
    <div className="mx-auto max-w-2xl p-6 text-[var(--text-primary)]">
      <section className="rounded-xl border border-amber-500/40 bg-amber-500/10 p-6">
        <h1 className="text-xl font-semibold">{moduleName} is disabled</h1>
        <p className="mt-2 text-sm text-[var(--text-secondary)]">
          This installation has <code>{flagName}</code> disabled. Existing Project records remain intact, and re-enabling the module restores access.
        </p>
      </section>
    </div>
  );
}

function HistoricalMolBioReopenRoute() {
  const location = useLocation();
  const query = new URLSearchParams(location.search);
  const sequenceId = query.get('sequence_id')?.trim();
  const revisionId = query.get('revision_id')?.trim();
  const primerId = query.get('primer_id')?.trim();
  const pcrExperimentId = query.get('experiment_id')?.trim();

  if (sequenceId && revisionId) {
    if (!query.has('molbio_sequence_id')) query.set('molbio_sequence_id', sequenceId);
    if (!query.has('molbio_revision_id')) query.set('molbio_revision_id', revisionId);
  }
  if (pcrExperimentId && revisionId) {
    if (!query.has('pcr_experiment_id')) query.set('pcr_experiment_id', pcrExperimentId);
    if (!query.has('pcr_revision_id')) query.set('pcr_revision_id', revisionId);
  }
  if (primerId && revisionId && !query.has('primer_revision_id')) {
    query.set('primer_revision_id', revisionId);
  }

  const search = query.toString();
  return <Navigate replace to={`/designer${search ? `?${search}` : ''}`} />;
}

function HistoricalDomainExperimentReopenRoute() {
  const location = useLocation();
  const { domainExperimentId } = useParams<{ domainExperimentId: string }>();
  const query = new URLSearchParams(location.search);
  if (domainExperimentId) query.set('domain_experiment_id', domainExperimentId);
  const search = query.toString();
  return <Navigate replace to={`/ngs${search ? `?${search}` : ''}`} />;
}

function App() {
  const { features: bmsFeatures, resolved: bmsFeaturesResolved, known: bmsFeaturesKnown } = useResolvedBmsFeatures();

  return (
      <ExecutionPlacementProvider>
        <GlobalExperimentProvider>
          <DesktopShellNotifications />
          <Layout>
          <Suspense fallback={<RouteLoadingFallback />}>
            <Routes>
            <Route path="/" element={<Dashboard />} />
            <Route path="/subjects" element={<SubjectLibrary />} />
            <Route path="/subjects/:id/analysis/:runId" element={<SubjectAnalysis />} />
            <Route path="/subjects/:id" element={<SubjectLibrary />} />
            <Route path="/projects" element={<ProjectManager />} />
            <Route path="/projects/:projectId/conformational-sources/:sourceId" element={<ProjectCmSourcePage />} />
            <Route path="/projects/:projectId/analytics" element={<ProjectAnalyticsPage />} />
            <Route path="/projects/:projectId" element={<ProjectManager />} />
            <Route path="/projects/:projectId/experiments/:experimentId" element={<ProjectManager />} />
            <Route path="/projects/:projectId/experiments/:experimentId/domains/:domainId" element={<ProjectManager />} />
            <Route path="/submit" element={<JobSubmission />} />
            <Route path="/alignments" element={<AlignmentPage />} />
            <Route path="/alignments/library" element={<AlignmentPage />} />
            <Route path="/alignments/new" element={<AlignmentPage />} />
            <Route path="/alignments/compare" element={<AlignmentPage />} />
            <Route path="/alignments/jobs/:jobId" element={<AlignmentPage />} />
            <Route path="/alignments/results/:resultId" element={<AlignmentPage />} />
            <Route path="/results" element={<ResultsViewer />} />
            <Route path="/designs" element={<ResultsViewer />} />
            <Route path="/designs/:jobId" element={<ResultsViewer />} />
            <Route path="/jobs" element={<Navigate replace to="/designs" />} />
            <Route path="/jobs/:jobId" element={<JobDetailPage />} />
            <Route path="/molbio" element={<HistoricalMolBioReopenRoute />} />
            <Route
              path="/molbio-ngs/domain-experiments/:domainExperimentId"
              element={<HistoricalDomainExperimentReopenRoute />}
            />
            {/* Molecular Biology Toolkit - Seqviz-based sequence editor */}
            <Route
              path="/designer"
              element={!bmsFeaturesResolved
                ? <RouteLoadingFallback />
                : bmsFeatures.ngs_ont || !bmsFeaturesKnown
                  ? (
                    <div className="flex h-full min-h-0 w-full flex-col">
                      <NgsMolBioProjectHub presentation="viewer"><MolBioToolkitV2 /></NgsMolBioProjectHub>
                    </div>
                  )
                  : (
                    <div className="flex h-full min-h-0 w-full flex-col">
                      <MolBioToolkitV2 />
                    </div>
                  )}
            />
            {/* NGS Data Visualization Toolkit - Nanopore-focused orchestration surface */}
            <Route
              path="/ngs"
              element={!bmsFeaturesResolved
                ? <RouteLoadingFallback />
                : bmsFeatures.ngs_ont || !bmsFeaturesKnown
                  ? (
                    <div className="w-full max-w-none">
                      <NGSToolkit />
                    </div>
                  )
                  : <OptionalModuleUnavailable moduleName="NGS Toolkit" flagName="ngs_ont" />}
            />
            {/* Isolated Stats Toolkit rendered inside the BioModStack workspace. */}
            <Route
              path="/stats"
              element={!bmsFeaturesResolved
                ? <RouteLoadingFallback />
                : bmsFeatures.stats || !bmsFeaturesKnown
                  ? <StatsToolkitLauncher />
                  : <OptionalModuleUnavailable moduleName="Stats Toolkit" flagName="stats" />}
            />
            {/* Build or adopt the third-party tools this install uses. */}
            <Route path="/tools" element={<ToolsInstaller />} />
            {/* Historical analytics route now resolves to Dashboard telemetry. */}
            <Route path="/infra" element={<Navigate replace to="/" />} />
            {/* Saved workflows live inside the BioXP Handler workspace. */}
            <Route
              path="/bioxp/workflows"
              element={!bmsFeaturesResolved
                ? <RouteLoadingFallback />
                : bmsFeatures.bioxp || !bmsFeaturesKnown
                  ? <BioXpCockpit initialTab="workflows" />
                  : <Navigate replace to="/" />}
            />
            {/* Live travel stays within the same robot workspace. */}
            <Route
              path="/bioxp/live-deck"
              element={!bmsFeaturesResolved
                ? <RouteLoadingFallback />
                : bmsFeatures.bioxp || !bmsFeaturesKnown
                  ? <BioXpCockpit initialTab="live-deck" />
                  : <Navigate replace to="/" />}
            />
            {/* BioXP Handler Controls */}
            <Route
              path="/bioxp"
              element={!bmsFeaturesResolved
                ? <RouteLoadingFallback />
                : bmsFeatures.bioxp || !bmsFeaturesKnown
                  ? <BioXpCockpit />
                  : <Navigate replace to="/" />}
            />
            </Routes>
          </Suspense>
          </Layout>
        </GlobalExperimentProvider>
      </ExecutionPlacementProvider>
  );
}

export default App
