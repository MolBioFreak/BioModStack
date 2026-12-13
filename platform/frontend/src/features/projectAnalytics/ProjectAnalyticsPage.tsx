import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useLocation, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueries, useQueryClient } from '@tanstack/react-query';
import { ArrowLeft, BookmarkCheck, ExternalLink, SlidersHorizontal, Sparkles } from 'lucide-react';
import { projectManagerErrorMessage, updateProjectRunLabel, type ProjectHubItem } from '../../lib/projectManager';
import { Button } from '../../components/ui/Button';
import { buildStatsToolkitRunUrl, type CalibrationScreeningResponse } from '../analytics/proteinAdvancedStatsApi';
import {
    PROJECT_ANALYTICS_CONFIG_SCHEMA,
    combinedStructuralRows, downloadTsv,
    fetchProjectJobsByIds,
    getAllProjectHub,
    getAnalysisRunEnvelope,
    getProjectAnalyticsConfig,
    registerProjectStatsHandoff,
    saveProjectAnalyticsConfig,
    suggestFactorTable,
    type CohortGroupCompareResponse,
    type FactorialMatrixResponse,
    type MsaConservationProjection,
    type ProjectAnalyticsConfig,
    type ProjectPairedCompareResponse,
    type SuggestFactorTableResponse,
} from './projectAnalyticsApi';
import { ProjectConfigDrawer } from './ProjectConfigDrawer';
import { ProjectRunScopeBar } from './ProjectRunScopeBar';
import { FactorialMatrixPcaTab } from './FactorialMatrixPcaTab';
import { CalibrationPairedTab } from './CalibrationPairedTab';
import { StructuralSurfaceTab, type MolColorMode } from './StructuralSurfaceTab';
import StructuralParts from './StructuralParts';
import { PoseContactsMsaTab } from './PoseContactsMsaTab';
import { CohortGroupStatsTab } from './CohortGroupStatsTab';

type AnalyticsTabId = 'factorial' | 'calibration' | 'structural' | 'contacts' | 'cohort_stats';

const VALID_TABS: readonly AnalyticsTabId[] = ['factorial', 'calibration', 'structural', 'contacts', 'cohort_stats'];

export interface CalibratedThresholdSelection {
    metric: string;
    threshold: number;
    youdenJ: number | null;
}

const EMPTY_CONFIG: ProjectAnalyticsConfig = {
    schema: PROJECT_ANALYTICS_CONFIG_SCHEMA,
    title: 'Project Analytics Configuration',
    reference_label: null,
    reference_offset: 1,
    rigid_core_plddt_cutoff: 80,
    exclude_ranges: [],
    factor_rows: [],
    subdomains: [],
    pocket_pairs: [],
    residue_crosswalk: {},
    linked_msa_receipt_id: null,
    saved_cohorts: [],
};

// Reuse the original result tabs without fetching a project or selecting its jobs.
export function SubjectAnalysis() {
    const {id='',runId=''}=useParams();
    const [params]=useSearchParams();
    const go=useNavigate();
    const stored=useQuery({queryKey:['subject-analysis',runId],retry:false,
        queryFn:({signal})=>getAnalysisRunEnvelope(runId,signal),
        refetchInterval:q=>['queued','running'].includes(q.state.data?.status??'')?3000:false});
    const env=stored.data;
    const qs=params.toString();
    const back=<Link className="text-accent" to={`/subjects/${encodeURIComponent(id)}${qs?'?'+qs:''}`}>Return to structure</Link>;
    const openPart=(nextRunId:string)=>go(`/subjects/${encodeURIComponent(id)}/analysis/${encodeURIComponent(nextRunId)}${qs?'?'+qs:''}`);
    if(!env || env.run_id!==runId)return <main className="space-y-3 p-4">{back}<p>{stored.isPending?'Loading…':'Saved analysis unavailable.'}</p>{!stored.isPending && runId && <StructuralParts runId={runId} open={openPart}/>}</main>;
    const isStructural=['structural_surface_v1','structural_cross_analysis_v1'].includes(env.analysis_type);
    const cfg={...EMPTY_CONFIG,reference_offset:Number(env.params.reference_numbering_offset??1),
        reference_label:typeof env.params.reference_label==='string'?env.params.reference_label:null,
        subdomains:Array.isArray(env.params.subdomains)?env.params.subdomains:[]};
    return <main className="space-y-3 p-4">
        {back}<h1 className="text-lg font-semibold">{env.analysis_type.replaceAll('_',' ')} · {env.status}</h1>
        {env.error_message && <p role="alert">{env.error_message}</p>}
        {isStructural && env.status!=='completed' && <StructuralParts runId={runId} open={openPart}/>}
        {env.status==='completed' && (env.analysis_type==='cohort_structural_compare_v1'?
            <PoseContactsMsaTab key={runId} projectId="" jobs={[]} config={cfg} cohortRunId={runId}
                onCohortRunIdChange={()=>{}} msaProjection={null} onMsaProjectionChange={()=>{}} onFocusResidueInMolstar={()=>{}}/>:
            env.analysis_type==='protein_cohort_group_compare_v1'?
            <CohortGroupStatsTab key={runId} projectId="" hubItems={[]} selectedJobIds={[]} savedAnalyticsRuns={[]}
                hydratedResult={env.result as unknown as CohortGroupCompareResponse}/>:
            isStructural?
            <StructuralSurfaceTab key={runId} focusDesignId={id.startsWith('structure:')?id.slice(10):undefined} jobs={[]} config={cfg} cohortRunId={null}
                initialCrossRunId={env.analysis_type==='structural_cross_analysis_v1'?runId:null}
                initialSurfaceRunId={env.analysis_type==='structural_surface_v1'?runId:null}
                onSelectCrossRun={openPart} onSelectSurfaceRun={openPart}
                msaProjection={null} focusedResidueRange={null} onFocusResidueRange={()=>{}}/>:null)}
    </main>;
}

export default function ProjectAnalyticsPage() {
    const { projectId = '' } = useParams<{ projectId: string }>();
    return <AnalyticsWorkspace key={projectId} projectId={projectId}/>;
}
function AnalyticsWorkspace({projectId}:{projectId:string}) {
    const [searchParams, setSearchParams] = useSearchParams();
    const queryClient = useQueryClient();

    const initialTabParam = searchParams.get('tab') as AnalyticsTabId | null;
    const [activeTab, setActiveTab] = useState<AnalyticsTabId>(
        initialTabParam && VALID_TABS.includes(initialTabParam) ? initialTabParam : 'factorial',
    );
    const [configOpen, setConfigOpen] = useState(false);
    const [customSelectedJobIds, setCustomSelectedJobIds] = useState<string[] | null>(null);
    const [autoSaveToHub, setAutoSaveToHub] = useState<boolean>(true);

    // Saved/hydrated run states across all 5 tabs
    const [activeAnalysisRunId, setActiveAnalysisRunId] = useState<string | null>(searchParams.get('analysis_run_id'));
    const [hydratedCrossRunId, setHydratedCrossRunId] = useState<string | null>(null);
    const [hydratedSurfaceRunId, setHydratedSurfaceRunId] = useState<string | null>(null);
    const [cohortRunId, setCohortRunId] = useState<string | null>(null);
    const [hydratedFactorial, setHydratedFactorial] = useState<FactorialMatrixResponse | null>(null);
    const [hydratedCalibration, setHydratedCalibration] = useState<CalibrationScreeningResponse | null>(null);
    const [hydratedPaired, setHydratedPaired] = useState<ProjectPairedCompareResponse | null>(null);
    const [hydratedCohortGroup, setHydratedCohortGroup] = useState<CohortGroupCompareResponse | null>(null);

    const [msaProjection, setMsaProjection] = useState<MsaConservationProjection | null>(null);
    const [focusedResidueRange, setFocusedResidueRange] = useState<[number, number] | null>(null);
    const [requestedMolColorMode, setRequestedMolColorMode] = useState<MolColorMode | null>(null);
    const [suggestedFactors, setSuggestedFactors] = useState<SuggestFactorTableResponse | null>(null);
    const [calibratedThreshold, setCalibratedThreshold] = useState<CalibratedThresholdSelection | null>(null);
    const [activeRunRef, setActiveRunRef] = useState<{
        ids?: string[];
        runId: string;
        toolId: string;
        title: string;
        entityKind: 'stats_toolkit_run' | 'analysis_run';
    } | null>(null);
    const [handoffNotice, setHandoffNotice] = useState<string | null>(null);
    const [nextRunTitle, setNextRunTitle] = useState('');
    const [nextRunCaption, setNextRunCaption] = useState('');
    const [editingLoadedRun, setEditingLoadedRun] = useState(false);
    const [loadedEditTitle, setLoadedEditTitle] = useState('');
    const [loadedEditCaption, setLoadedEditCaption] = useState('');
    const [savingLoadedLabel, setSavingLoadedLabel] = useState(false);
    const autoSavedIdsRef = useRef<Set<string>>(new Set());

    // Sync URL analysis_run_id changes (e.g. browser navigation)
    const urlAnalysisRunId = searchParams.get('analysis_run_id');
    useEffect(() => {
        if (urlAnalysisRunId !== activeAnalysisRunId) {
            setActiveAnalysisRunId(urlAnalysisRunId);
        }
    }, [urlAnalysisRunId, activeAnalysisRunId]);

    // Fetch ALL project hub pages (removes the 500-run silent cutoff)
    const hubQuery = useQuery({
        queryKey: ['project-hub-analytics-scope-all', projectId],
        enabled: Boolean(projectId),
        queryFn: ({ signal }) => getAllProjectHub(projectId, signal),
        refetchInterval:q=>q.state.data?.sections.analytics_runs?.some(r=>['running','queued'].includes(r.status))?15000:false,
    });

    const allInSilicoItems = useMemo(
        () => hubQuery.data?.sections.in_silico ?? [],
        [hubQuery.data?.sections.in_silico],
    );
    const savedAnalyticsRuns = useMemo(
        () => hubQuery.data?.sections.analytics_runs ?? [],
        [hubQuery.data?.sections.analytics_runs],
    );

    const location = useLocation();
    const urlJobIds = useMemo(() => {
        const raw = searchParams.get('jobs');
        if (raw && raw.trim()) {
            return [...new Set(raw.split(',').map((s) => s.trim()).filter(Boolean))];
        }
        return location.state?.projectId===projectId && Array.isArray(location.state.jobIds)
            ? location.state.jobIds as string[] : null;
    }, [searchParams,location.state,projectId]);

    const selectedJobIds = useMemo(() => {
        if (customSelectedJobIds !== null) return customSelectedJobIds;
        if (urlJobIds && !activeAnalysisRunId) return urlJobIds;
        const saved = savedAnalyticsRuns.find(item=>item.id===activeAnalysisRunId);
        if(saved?.source_job_ids?.length) return saved.source_job_ids;
        return allInSilicoItems.map((item) => item.id);
    }, [customSelectedJobIds, urlJobIds, allInSilicoItems,savedAnalyticsRuns,activeAnalysisRunId]);

    // Only hydrate full Job details for up to active selected runs (chunked, never truncated at 500)
    const jobsQuery = useQuery({
        queryKey: ['project-analytics-jobs', projectId, selectedJobIds],
        enabled: selectedJobIds.length > 0,
        queryFn: ({ signal }) => fetchProjectJobsByIds(selectedJobIds, signal),
    });

    const configQuery = useQuery({
        queryKey: ['project-analytics-config', projectId],
        enabled: Boolean(projectId),
        queryFn: ({ signal }) => getProjectAnalyticsConfig(projectId, signal),
    });

    // Hydrate ANY saved AnalysisRun from ?analysis_run_id= or Saved Analyses picker
    const analysisEnvelopeQuery = useQuery({
        queryKey: ['project-analytics-hydrate-run', activeAnalysisRunId],
        enabled: Boolean(activeAnalysisRunId),
        retry: false,
        queryFn: ({ signal }) => getAnalysisRunEnvelope(activeAnalysisRunId!, signal),
    });

    useEffect(() => {
        const env = analysisEnvelopeQuery.data;
        if (!env || !env.run_id) return;
        setHydratedCrossRunId(null);setHydratedSurfaceRunId(null);setCohortRunId(null);
        setHydratedCalibration(null);setHydratedPaired(null);setHydratedFactorial(null);setHydratedCohortGroup(null);
        setActiveRunRef(null);
        const aType = env.analysis_type;
        if (aType === 'structural_cross_analysis_v1') {
            setActiveTab('structural');
            setHydratedCrossRunId(env.run_id);
            setHandoffNotice(`Loaded saved 3D Cross-Analysis (${env.run_id.slice(0, 12)}).`);
        } else if (aType === 'structural_surface_v1') {
            setActiveTab('structural');
            setHydratedSurfaceRunId(env.run_id);
            const linkedCross = typeof env.params?.cross_analysis_run_id === 'string'
                ? env.params.cross_analysis_run_id
                : null;
            if (linkedCross) setHydratedCrossRunId(linkedCross);
            setHandoffNotice(`Loaded saved Surface SASA & ESP (${env.run_id.slice(0, 12)}).`);
        } else if (aType === 'cohort_structural_compare_v1') {
            setActiveTab('contacts');
            setCohortRunId(env.run_id);
            setHandoffNotice(`Loaded saved Pose Geometry & Contacts (${env.run_id.slice(0, 12)}).`);
        } else if (aType === 'protein_factorial_matrix_v1' && env.result) {
            setActiveTab('factorial');
            setHydratedFactorial(env.result as unknown as FactorialMatrixResponse);
            setHandoffNotice(`Loaded saved Factorial Matrix (${env.run_id.slice(0, 12)}).`);
        } else if (aType === 'protein_calibration_screening_v1' && env.result) {
            setActiveTab('calibration');
            setHydratedCalibration(env.result as unknown as CalibrationScreeningResponse);
            setHandoffNotice(`Loaded saved Calibration ROC (${env.run_id.slice(0, 12)}).`);
        } else if (aType === 'protein_paired_compare_v1' && env.result) {
            setActiveTab('calibration');
            setHydratedPaired(env.result as unknown as ProjectPairedCompareResponse);
            setHandoffNotice(`Loaded saved Paired Compare (${env.run_id.slice(0, 12)}).`);
        } else if (aType === 'protein_cohort_group_compare_v1' && env.result) {
            setActiveTab('cohort_stats');
            setHydratedCohortGroup(env.result as unknown as CohortGroupCompareResponse);
            setHandoffNotice(`Loaded saved Cohort Group Stats (${env.run_id.slice(0, 12)}).`);
        }
    }, [analysisEnvelopeQuery.data]);

    const saveConfigMutation = useMutation({
        mutationFn: (next: ProjectAnalyticsConfig) => saveProjectAnalyticsConfig(projectId, next),
        onSuccess: async () => {
            await queryClient.invalidateQueries({ queryKey: ['project-analytics-config', projectId] });
            await queryClient.invalidateQueries({ queryKey: ['project-records', projectId] });
        },
    });

    const suggestFactorsMutation = useMutation({
        mutationFn: () => !selectedJobIds.length ? Promise.reject(new Error("Select jobs first")) : suggestFactorTable({
            project_id: projectId,
            job_ids: selectedJobIds,
            include_completed_only: true,
        }),
        onSuccess: (data) => {
            setSuggestedFactors(data);
        },
    });

    const saveHandoffMutation = useMutation({
        mutationFn: async (overrideRef?: {
            ids?:string[];
            runId: string;
            toolId: string;
            title: string;
            caption?: string;
            entityKind: 'stats_toolkit_run' | 'analysis_run';
        }) => {
            const target = overrideRef ?? activeRunRef;
            if (!target) throw new Error('Run an analysis first before saving a verified receipt.');
            const chosenTitle = (target.title || nextRunTitle.trim()).trim() || target.toolId;
            const chosenCaption = (overrideRef?.caption ?? nextRunCaption).trim() || undefined;
            return registerProjectStatsHandoff(projectId, {
                stats_run_id: target.runId,
                entity_kind: target.entityKind,
                tool_id: target.toolId,
                title: chosenTitle,
                ...(chosenCaption ? { caption: chosenCaption } : {}),
                source_job_ids: target.ids??selectedJobIds,
            });
        },
        onError: (error,ref)=>{
            if(ref) autoSavedIdsRef.current.delete(ref.runId);
            setHandoffNotice(`Report not linked. Retry Save. ${projectManagerErrorMessage(error)}`);
        },
        onSuccess: async (receipt) => {
            setHandoffNotice(`Saved verified receipt (${receipt.receipt_id.slice(0, 12)}) to Project Hub.`);
            await queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] });
            await queryClient.invalidateQueries({ queryKey: ['project-hub-analytics-scope-all', projectId] });
        },
    });

    type PendingReport = {runId:string;toolId:string;title:string;caption?:string;entityKind:'analysis_run';ids:string[]};
    const [pending,setPending]=useState<PendingReport[]>([]);
    const pendingResults=useQueries({queries:pending.map(r=>({
        queryKey:['pending-project-analysis',projectId,r.runId],
        queryFn:()=>getAnalysisRunEnvelope(r.runId),
        refetchInterval:2500,
    }))});
    useEffect(()=>{
        pendingResults.forEach((q,i)=>{
            const item=pending[i];
            if(!item || autoSavedIdsRef.current.has(item.runId)) return;
            if(q.isError || ['failed','cancelled'].includes(q.data?.status??'')){
                setHandoffNotice(`Could not save ${item.title}: ${q.data?.status??'status unavailable'}`);
                setPending(prev=>prev.filter(x=>x.runId!==item.runId));return;
            }
            if(q.data?.status!=='completed') return;
            autoSavedIdsRef.current.add(item.runId);
            setPending(prev=>prev.filter(x=>x.runId!==item.runId));
            saveHandoffMutation.mutate(item);
        });
    },[pendingResults,pending,saveHandoffMutation]);
    const handleSaveRunLabel = async (
        item: { id: string; kind: string },
        title: string,
        caption: string,
    ) => {
        const entityKind = item.kind === 'stats_toolkit_run' ? 'stats_toolkit_run' : 'analysis_run';
        await updateProjectRunLabel(projectId, item.id, {
            entity_kind: entityKind,
            title: title.trim() || null,
            caption: caption.trim() || null,
        });
        await queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] });
        await queryClient.invalidateQueries({ queryKey: ['project-hub-analytics-scope-all', projectId] });
        if (activeAnalysisRunId === item.id) {
            await queryClient.invalidateQueries({ queryKey: ['analysis-run-envelope', item.id] });
        }
        setHandoffNotice('Saved run name and caption.');
    };

    const handleRunReady = (ref: {
        ids?: string[];
        runId: string;
        toolId: string;
        title: string;
        entityKind: 'stats_toolkit_run' | 'analysis_run';
    } | null) => {
        const customTitle = nextRunTitle.trim();
        const customCaption = nextRunCaption.trim();
        const resolvedRef = ref && customTitle ? { ...ref, title: customTitle } : ref;
        setActiveRunRef(resolvedRef);
        if (resolvedRef && (customTitle || customCaption)) {
            setNextRunTitle('');
            setNextRunCaption('');
            void updateProjectRunLabel(projectId, resolvedRef.runId, {
                entity_kind: resolvedRef.entityKind,
                ...(customTitle ? { title: customTitle } : {}),
                ...(customCaption ? { caption: customCaption } : {}),
            }).then(() => {
                void queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] });
                void queryClient.invalidateQueries({ queryKey: ['project-hub-analytics-scope-all', projectId] });
            }).catch(() => {});
        }
        if(resolvedRef?.entityKind==='analysis_run') void queryClient.invalidateQueries({queryKey:['project-hub-analytics-scope-all',projectId]});
        if (!resolvedRef || !autoSaveToHub) return;
        const alreadySaved = savedAnalyticsRuns.some((item) => item.id === resolvedRef.runId)
            || autoSavedIdsRef.current.has(resolvedRef.runId);
        if (alreadySaved) return;
        if(resolvedRef.entityKind==='analysis_run') {
            const item:PendingReport={
                ...resolvedRef,
                ...(customCaption ? { caption: customCaption } : {}),
                entityKind:'analysis_run',
                ids:resolvedRef.ids??selectedJobIds,
            };
            if(['structural_cross_analysis_v1','structural_surface_v1','cohort_structural_compare_v1'].includes(resolvedRef.toolId)){
                setPending(prev=>prev.some(r=>r.runId===resolvedRef.runId)?prev:[...prev,item]);
            } else {
                autoSavedIdsRef.current.add(resolvedRef.runId);
                saveHandoffMutation.mutate(item);
            }
        }
    };

    const projectName = hubQuery.data?.project.name ?? projectId;
    const jobs = jobsQuery.data ?? [];
    const exportGroup = useMutation({mutationFn:async (items:ProjectHubItem[])=>{
        const surface=items[0].tool_id==='structural_surface_v1';
        const rows=await combinedStructuralRows(items.map(r=>r.id),surface,items.flatMap(r=>r.source_job_ids??[]));
        downloadTsv(`structural_${items[0].batch_id}.tsv`,surface?
            ['job_id','design_id','job_name','exposed_net_charge','total_net_charge','mean_esp_kTe','sasa_A2','dipole_D','salt_bridges']:
            ['job_id','job_name','n_models','within_rmsd_median_A','mean_rmsf_A','peak_rmsf_A'],rows);
    },onError:error=>setHandoffNotice(String(error))});
    const completedJobs = jobs.filter(j=>j.status==='completed');
    const emptyJobs = new Set(allInSilicoItems.filter(j=>j.design_count===0).map(j=>j.id));
    const structuralJobs = completedJobs.filter(j=>!emptyJobs.has(j.id));
    const activity = savedAnalyticsRuns.filter(r=>['structural_cross_analysis_v1','structural_surface_v1','cohort_structural_compare_v1'].includes(r.tool_id??''));
    const running = activity.filter(r=>r.status==='running').length;
    const activeCount = running + activity.filter(r=>r.status==='queued').length;
    const activityGroups = new Map<string,ProjectHubItem[]>();
    for(const row of activity){
        const key=row.batch_id||row.id;
        activityGroups.set(key,[...(activityGroups.get(key)??[]),row]);
    }
    useEffect(()=>{ if(projectId) sessionStorage.setItem('bms.stats.project',projectId); },[projectId]);
    const effectiveConfig = configQuery.data?.config ?? EMPTY_CONFIG;

    const handleTabSwitch = (nextTab: AnalyticsTabId) => {
        setActiveRunRef(null);
        if(activeAnalysisRunId) setCustomSelectedJobIds(selectedJobIds);
        setActiveTab(nextTab);
        const nextParams = new URLSearchParams(searchParams);
        nextParams.delete('analysis_run_id');
        nextParams.set('tab', nextTab);
        setSearchParams(nextParams, { replace: true,state:{projectId,jobIds:selectedJobIds} });
    };

    const handleLoadSavedAnalysisRun = (item: ProjectHubItem) => {
        setCustomSelectedJobIds(item.source_job_ids?.length ? item.source_job_ids : null);
        setActiveAnalysisRunId(item.id);
        const nextParams = new URLSearchParams(searchParams);
        nextParams.set('analysis_run_id', item.id);
        if (item.tool_id === 'structural_cross_analysis_v1' || item.tool_id === 'structural_surface_v1') {
            setActiveTab('structural');
            nextParams.set('tab', 'structural');
            if (item.tool_id === 'structural_cross_analysis_v1') setHydratedCrossRunId(item.id);
            else setHydratedSurfaceRunId(item.id);
        } else if (item.tool_id === 'cohort_structural_compare_v1') {
            setActiveTab('contacts');
            nextParams.set('tab', 'contacts');
            setCohortRunId(item.id);
        } else if (item.tool_id === 'protein_cohort_group_compare_v1') {
            setActiveTab('cohort_stats');
            nextParams.set('tab', 'cohort_stats');
        }
        setSearchParams(nextParams, { replace: true,state:{projectId,jobIds:selectedJobIds} });
    };

    const handleSaveCohort = async (name: string, jobIds: string[], filterQuery: string) => {
        const existing = effectiveConfig.saved_cohorts ?? [];
        const nextCohort = {
            id: `cohort_${Date.now().toString(36)}`,
            name,
            job_ids: [...new Set(jobIds)],
            filter_query: filterQuery || null,
            created_at: new Date().toISOString(),
        };
        await saveConfigMutation.mutateAsync({
            ...effectiveConfig,
            saved_cohorts: [...existing.filter((c) => c.name !== name), nextCohort],
        });
        setHandoffNotice(`Saved cohort "${name}" (${nextCohort.job_ids.length} runs).`);
    };

    const handleDeleteCohort = async (cohortId: string) => {
        const existing = effectiveConfig.saved_cohorts ?? [];
        await saveConfigMutation.mutateAsync({
            ...effectiveConfig,
            saved_cohorts: existing.filter((c) => c.id !== cohortId),
        });
    };

    const handleApplySuggestedFactors = async () => {
        if (!suggestedFactors || suggestedFactors.suggested_rows.length === 0) return;
        const nextRows = suggestedFactors.suggested_rows.map((r) => ({
            job_id: r.job_id,
            row_factor: r.row_factor,
            col_factor: r.col_factor,
            label: r.label ?? null,
            expected_positive: r.expected_positive ?? null,
            subgroup: null,
        }));
        await saveConfigMutation.mutateAsync({
            ...effectiveConfig,
            factor_rows: nextRows,
        });
        setSuggestedFactors(null);
        setHandoffNotice(`Applied ${nextRows.length} suggested factor rows to Project Analytics Config.`);
    };

    if (hubQuery.isError) {
        return (
            <main className="mx-auto w-full max-w-6xl px-4 py-8">
                <div role="alert" className="rounded-xl border border-error/50 bg-error/10 p-4 text-sm text-error">
                    {projectManagerErrorMessage(hubQuery.error)}
                </div>
            </main>
        );
    }

    return (
        <main className="mx-auto w-full max-w-7xl space-y-4 px-4 py-5 sm:px-6">
            {/* Project Return Banner & Header */}
            <header className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border-primary bg-surface-secondary p-4">
                <div className="min-w-0 space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                        <Link
                            to={`/projects/${encodeURIComponent(projectId)}`}
                            className="inline-flex items-center gap-1 rounded-lg border border-border-primary bg-surface px-2.5 py-1 text-xs font-semibold text-accent hover:bg-surface-tertiary"
                        >
                            <ArrowLeft className="h-3.5 w-3.5" /> Return to Project
                        </Link>
                        <h1 className="truncate text-base font-bold text-content-primary">
                            {projectName} — Project Analytics
                        </h1>
                        <span className="rounded-full border border-accent/40 bg-accent/10 px-2.5 py-0.5 text-xs font-semibold text-accent">
                            {selectedJobIds.length} project runs scoped
                            {allInSilicoItems.length > selectedJobIds.length ? ` (of ${allInSilicoItems.length})` : ''}
                        </span>
                    </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <Button
                        variant="secondary"
                        size="sm"
                        disabled={suggestFactorsMutation.isPending || !projectId}
                        onClick={() => suggestFactorsMutation.mutate()}
                    >
                        <Sparkles className="h-3.5 w-3.5" />
                        {suggestFactorsMutation.isPending ? 'Suggesting…' : 'Auto-Suggest Factor Table'}
                    </Button>
                    <Button variant="secondary" size="sm" onClick={() => setConfigOpen(true)}>
                        <SlidersHorizontal className="h-3.5 w-3.5" /> Configure Factors &amp; Subdomains
                    </Button>
                    <a
                        href={(activeRunRef?.entityKind === 'stats_toolkit_run'
                            ? buildStatsToolkitRunUrl(activeRunRef.runId)
                            : null) ?? `/stats?project=${encodeURIComponent(projectId)}`}
                        className="inline-flex items-center gap-1 rounded-lg border border-border-primary bg-surface px-3 py-1.5 text-xs font-semibold text-content-primary hover:bg-surface-tertiary"
                    >
                        Open in Stats Toolkit <ExternalLink className="h-3.5 w-3.5" />
                    </a>
                    <Button
                        size="sm"
                        disabled={!activeRunRef || saveHandoffMutation.isPending}
                        onClick={() => saveHandoffMutation.mutate(undefined)}
                    >
                        <BookmarkCheck className="h-3.5 w-3.5" />
                        {saveHandoffMutation.isPending ? 'Verifying…' : 'Save Verified Receipt'}
                    </Button>
                </div>
            </header>

            {analysisEnvelopeQuery.data && <details className="text-xs"><summary>Saved settings and source data · {analysisEnvelopeQuery.data.status}</summary><pre className="max-h-64 overflow-auto">{JSON.stringify(analysisEnvelopeQuery.data.params,null,2)}</pre></details>}
            {jobsQuery.isError && <p role="alert">{projectManagerErrorMessage(jobsQuery.error)}</p>}
            {analysisEnvelopeQuery.isError && <p role="alert">{projectManagerErrorMessage(analysisEnvelopeQuery.error)}</p>}
            <p className="text-xs text-content-muted">{jobs.length} loaded · {jobs.filter(j=>j.status==='completed').length} completed · Factorial and calibration use saved factor rows ({effectiveConfig.factor_rows.length}, {effectiveConfig.factor_rows.filter(r=>selectedJobIds.includes(r.job_id)).length} in scope). Use Auto-Suggest to preview replacement rows.</p>
            <details className="rounded-xl border border-border-primary bg-surface px-4 py-3 text-xs" open={activeCount>0}>
                <summary className="cursor-pointer font-semibold">Analysis activity · {running} running · {activeCount-running} queued · {activity.filter(r=>['completed','verified'].includes(r.status)).length} completed · {activity.filter(r=>r.status==='failed').length} failed</summary>
                <div className="mt-2 max-h-64 overflow-auto">
                    {Array.from(activityGroups, ([id,items])=><div key={id} className="border-t border-border-primary py-2">
                        {items.length>1 && <div className="mb-1 font-semibold">{new Set(items.flatMap(r=>r.source_job_ids??[])).size} unique runs · {items.filter(r=>['completed','verified'].includes(r.status)).length}/{items.length} parts complete
                            {items.every(r=>['completed','verified'].includes(r.status)) && <button type="button" disabled={exportGroup.isPending} className="ml-3 text-accent" onClick={()=>exportGroup.mutate(items)}>Combined TSV</button>}
                        </div>}
                        {items.map(r=><button type="button" key={r.id} onClick={()=>handleLoadSavedAnalysisRun(r)} className="flex w-full items-center gap-3 rounded px-2 py-1 text-left hover:bg-surface-secondary">
                            <span className={`rounded px-2 py-1 ${r.status==='failed'?'bg-red-500/10 text-red-400':r.status==='running'?'bg-accent/10 text-accent':'bg-surface-secondary'}`}>{r.status==='verified'?'completed':r.status}</span>
                            <span className="font-semibold">{r.title}</span><span className="flex-1 text-content-muted">{r.subtitle.replace(/^(queued|running|failed|completed|cancelled) · /,'')}</span>
                            <span>{r.updated_at?.slice(0,16).replace('T',' ')}</span><span className="text-accent">Open</span>
                        </button>)}
                    </div>)}
                    {!activity.length && <p>No structural analyses yet.</p>}
                </div>
            </details>
            {/* Collapsible Run Scope, Cohort Selector & Saved Analyses Switcher */}
            <ProjectRunScopeBar
                allItems={allInSilicoItems}
                selectedJobIds={selectedJobIds}
                onChangeSelectedJobIds={(nextIds) => {
                    setActiveRunRef(null);setCustomSelectedJobIds(nextIds);setSuggestedFactors(null);
                    setHydratedCrossRunId(null);setHydratedSurfaceRunId(null);setCohortRunId(null);
                    setHydratedCohortGroup(null);setHydratedPaired(null);setHandoffNotice(null);
                    const next=new URLSearchParams(searchParams);next.delete('analysis_run_id');next.delete('jobs');
                    setSearchParams(next,{replace:true,state:{projectId,jobIds:nextIds}});
                }}
                savedCohorts={effectiveConfig.saved_cohorts ?? []}
                onSaveCohort={handleSaveCohort}
                onDeleteCohort={handleDeleteCohort}
                savingConfig={saveConfigMutation.isPending}
                savedAnalyticsRuns={savedAnalyticsRuns}
                activeAnalysisRunId={activeAnalysisRunId}
                onLoadSavedAnalysisRun={handleLoadSavedAnalysisRun}
                onSaveRunLabel={handleSaveRunLabel}
                autoSaveToHub={autoSaveToHub}
                onToggleAutoSaveToHub={setAutoSaveToHub}
            />

            {/* Compact Run Name & Caption Bar (for loaded run OR next run launch) */}
            {(() => {
                const activeSaved = savedAnalyticsRuns.find(
                    (r) => r.id === (activeRunRef?.runId ?? activeAnalysisRunId),
                );
                const currentRunId = activeRunRef?.runId ?? activeAnalysisRunId;
                const currentKind = activeSaved?.kind ?? activeRunRef?.entityKind ?? 'analysis_run';
                const currentTitle =
                    activeSaved?.title
                    ?? analysisEnvelopeQuery.data?.title
                    ?? activeRunRef?.title
                    ?? null;
                const currentCaption =
                    activeSaved?.caption
                    ?? analysisEnvelopeQuery.data?.caption
                    ?? null;
                return (
                    <div className="rounded-xl border border-border-primary bg-surface px-4 py-2.5 text-xs">
                        {currentRunId && editingLoadedRun ? (
                            <form
                                className="grid gap-2 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.5fr)_auto]"
                                onSubmit={async (e) => {
                                    e.preventDefault();
                                    setSavingLoadedLabel(true);
                                    try {
                                        await handleSaveRunLabel(
                                            { id: currentRunId, kind: currentKind },
                                            loadedEditTitle,
                                            loadedEditCaption,
                                        );
                                        setEditingLoadedRun(false);
                                    } finally {
                                        setSavingLoadedLabel(false);
                                    }
                                }}
                            >
                                <input
                                    type="text"
                                    aria-label="Current run name"
                                    value={loadedEditTitle}
                                    onChange={(e) => setLoadedEditTitle(e.target.value)}
                                    maxLength={255}
                                    placeholder="Run name"
                                    className="rounded border border-border-primary bg-surface-tertiary px-2.5 py-1.5 text-xs text-content-primary"
                                />
                                <input
                                    type="text"
                                    aria-label="Current run caption"
                                    value={loadedEditCaption}
                                    onChange={(e) => setLoadedEditCaption(e.target.value)}
                                    maxLength={4000}
                                    placeholder="Optional caption or figure notes"
                                    className="rounded border border-border-primary bg-surface-tertiary px-2.5 py-1.5 text-xs text-content-primary"
                                />
                                <div className="flex items-center gap-1.5">
                                    <Button size="sm" type="submit" disabled={savingLoadedLabel}>
                                        {savingLoadedLabel ? 'Saving…' : 'Save'}
                                    </Button>
                                    <Button
                                        size="sm"
                                        variant="secondary"
                                        type="button"
                                        disabled={savingLoadedLabel}
                                        onClick={() => setEditingLoadedRun(false)}
                                    >
                                        Cancel
                                    </Button>
                                </div>
                            </form>
                        ) : (
                            <div className="flex flex-wrap items-center gap-2">
                                {currentRunId ? (
                                    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                                        <span className="font-semibold text-content-primary">
                                            {currentTitle || currentRunId.slice(0, 12)}
                                        </span>
                                        {currentCaption && (
                                            <span className="truncate text-content-muted">{currentCaption}</span>
                                        )}
                                        <Button
                                            size="sm"
                                            variant="secondary"
                                            onClick={() => {
                                                setLoadedEditTitle(currentTitle ?? '');
                                                setLoadedEditCaption(currentCaption ?? '');
                                                setEditingLoadedRun(true);
                                            }}
                                        >
                                            Edit name &amp; caption
                                        </Button>
                                    </div>
                                ) : null}
                                <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2">
                                    <input
                                        type="text"
                                        aria-label="Next run name (optional)"
                                        value={nextRunTitle}
                                        onChange={(e) => setNextRunTitle(e.target.value)}
                                        maxLength={255}
                                        placeholder="Next run name (optional)"
                                        className="min-w-[11rem] flex-1 rounded border border-border-primary bg-surface-tertiary px-2.5 py-1 text-xs text-content-primary placeholder:text-content-muted"
                                    />
                                    <input
                                        type="text"
                                        aria-label="Next run caption (optional)"
                                        value={nextRunCaption}
                                        onChange={(e) => setNextRunCaption(e.target.value)}
                                        maxLength={4000}
                                        placeholder="Caption / notes for next run (optional)"
                                        className="min-w-[14rem] flex-[1.4] rounded border border-border-primary bg-surface-tertiary px-2.5 py-1 text-xs text-content-primary placeholder:text-content-muted"
                                    />
                                </div>
                            </div>
                        )}
                    </div>
                );
            })()}

            {suggestedFactors && (
                <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-accent/40 bg-accent/10 px-4 py-3 text-xs">
                    <div className="min-w-0 space-y-0.5">
                        <div className="font-bold text-content-primary">
                            Factor Table Preview: {suggestedFactors.suggested_rows.length} matched jobs
                            {' '}({suggestedFactors.row_factors.length} Row factor × {suggestedFactors.col_factors.length} Column factor)
                            {suggestedFactors.unmatched_job_ids.length > 0 && (
                                <span className="ml-1.5 font-normal text-content-muted">
                                    · {suggestedFactors.unmatched_job_ids.length} unmatched
                                </span>
                            )}
                        </div>
                        <p className="text-content-muted">
                            Strategy: <code className="font-mono">{suggestedFactors.strategy}</code> — {suggestedFactors.confidence_note}
                        </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                        <Button
                            size="sm"
                            disabled={saveConfigMutation.isPending || suggestedFactors.suggested_rows.length === 0}
                            onClick={() => void handleApplySuggestedFactors()}
                        >
                            {saveConfigMutation.isPending ? 'Applying…' : 'Apply Suggested Factor Table'}
                        </Button>
                        <Button
                            size="sm"
                            variant="secondary"
                            onClick={() => setSuggestedFactors(null)}
                        >
                            Dismiss
                        </Button>
                    </div>
                </div>
            )}

            {suggestFactorsMutation.isError && (
                <div role="alert" className="rounded-lg border border-error/50 bg-error/10 px-4 py-2 text-xs text-error">
                    {suggestFactorsMutation.error instanceof Error ? suggestFactorsMutation.error.message : 'Unable to suggest factor table.'}
                </div>
            )}

            {handoffNotice && (
                <div className="flex items-center justify-between rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-4 py-2 text-xs text-emerald-300">
                    <span>{handoffNotice}</span>
                    <button type="button" onClick={() => setHandoffNotice(null)} className="text-[11px] underline">
                        Dismiss
                    </button>
                </div>
            )}
            {saveHandoffMutation.isError && (
                <div role="alert" className="rounded-lg border border-error/50 bg-error/10 px-4 py-2 text-xs text-error">
                    {saveHandoffMutation.error instanceof Error ? saveHandoffMutation.error.message : 'Unable to save verified receipt.'}
                </div>
            )}

            {/* Unified 5-Tab Bar */}
            <nav aria-label="Project analytics tabs" className="flex items-center gap-1.5 overflow-x-auto pb-1">
                {([
                    ['factorial', '1. Factorial Matrix & Clade PCA'],
                    ['calibration', '2. Calibration ROC & Paired Δ'],
                    ['structural', '3. 3D Cross-Analysis & Surface ESP'],
                    ['contacts', '4. Pose Geometry, Contacts & MSA'],
                    ['cohort_stats', '5. Cohort Group & Biophysical Stats'],
                ] as const).map(([tabId, label]) => (
                    <button
                        key={tabId}
                        type="button"
                        aria-selected={activeTab === tabId}
                        onClick={() => handleTabSwitch(tabId)}
                        className={`whitespace-nowrap rounded-lg border px-3.5 py-2 text-xs font-semibold transition ${
                            activeTab === tabId
                                ? 'border-accent bg-accent/15 text-accent'
                                : 'border-border-primary bg-surface-secondary text-content-muted hover:text-content-primary'
                        }`}
                    >
                        {label}
                    </button>
                ))}
            </nav>

            {activeTab === 'factorial' && (
                <FactorialMatrixPcaTab
                    projectId={projectId}
                    config={effectiveConfig}
                    calibratedThreshold={calibratedThreshold}
                    hydratedResult={hydratedFactorial}
                    suggestingFactors={suggestFactorsMutation.isPending}
                    onSuggestFactors={() => suggestFactorsMutation.mutate()}
                    onOpenConfig={() => setConfigOpen(true)}
                    onActiveStatsRunChange={(ref) =>
                        handleRunReady(ref ? { ...ref, entityKind: ref.entityKind ?? 'stats_toolkit_run' } : null)
                    }
                />
            )}

            {activeTab === 'calibration' && (
                <CalibrationPairedTab
                    config={effectiveConfig}
                    jobs={jobs}
                    hydratedCalibrationResult={hydratedCalibration}
                    hydratedPairedResult={hydratedPaired}
                    onYoudenThresholdChange={setCalibratedThreshold}
                    onActiveStatsRunChange={(ref) =>
                        handleRunReady(ref ? { ...ref, entityKind: ref.entityKind ?? 'stats_toolkit_run' } : null)
                    }
                />
            )}

            {(activeTab==='structural'||activeTab==='contacts') && <p className="text-xs text-content-muted">
                {structuralJobs.length} structural runs · {completedJobs.length-structuralJobs.length} completed runs without designs excluded
            </p>}
            {activeTab === 'structural' && (
                <StructuralSurfaceTab key={activeAnalysisRunId??'new'}
                    jobs={structuralJobs}
                    config={effectiveConfig}
                    cohortRunId={cohortRunId}
                    initialCrossRunId={hydratedCrossRunId}
                    initialSurfaceRunId={hydratedSurfaceRunId}
                    msaProjection={msaProjection}
                    focusedResidueRange={focusedResidueRange}
                    onFocusResidueRange={setFocusedResidueRange}
                    requestedColorMode={requestedMolColorMode}
                    onRequestedColorModeApplied={() => setRequestedMolColorMode(null)}
                    onAnalysisRunReady={(ref) => handleRunReady({ ...ref, entityKind: 'analysis_run' })}
                />
            )}

            {activeTab === 'contacts' && (
                <PoseContactsMsaTab
                    projectId={projectId}
                    jobs={structuralJobs}
                    config={effectiveConfig}
                    cohortRunId={cohortRunId}
                    onCohortRunIdChange={runId=>{setCohortRunId(runId);handleRunReady({runId,entityKind:'analysis_run',toolId:'cohort_structural_compare_v1',ids:structuralJobs.map(j=>j.id),title:'Pose geometry and contacts'});}}
                    msaProjection={msaProjection}
                    onMsaProjectionChange={setMsaProjection}
                    onFocusResidueInMolstar={(pos) => {
                        setFocusedResidueRange([pos, pos]);
                        handleTabSwitch('structural');
                    }}
                    onProjectJsdToMolstar={() => {
                        setRequestedMolColorMode('jsd');
                        handleTabSwitch('structural');
                    }}
                />
            )}

            {activeTab === 'cohort_stats' && (
                <CohortGroupStatsTab
                    projectId={projectId}
                    hubItems={allInSilicoItems}
                    selectedJobIds={selectedJobIds}
                    savedAnalyticsRuns={savedAnalyticsRuns}
                    hydratedResult={hydratedCohortGroup}
                    onAnalysisRunReady={(ref) => handleRunReady(ref)}
                />
            )}

            <ProjectConfigDrawer
                open={configOpen}
                onClose={() => setConfigOpen(false)}
                config={effectiveConfig}
                recordId={configQuery.data?.record_id ?? null}
                jobs={jobs}
                saving={saveConfigMutation.isPending}
                suggestedFactors={suggestedFactors}
                suggestingFactors={suggestFactorsMutation.isPending}
                onSuggestFactors={() => suggestFactorsMutation.mutate()}
                onClearSuggestedFactors={() => setSuggestedFactors(null)}
                onSave={async (next) => {
                    await saveConfigMutation.mutateAsync(next);
                }}
            />
        </main>
    );
}
