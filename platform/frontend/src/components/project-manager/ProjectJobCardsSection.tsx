import { useEffect, useMemo, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { projectManagerErrorMessage } from '../../lib/projectManager';
import {
    EXECUTION_TARGET_POOL_ANY_REMOTE,
    EXECUTION_TARGET_POOL_ANY_WORKER,
    formatExecutionTargetPoolLabel,
    isExecutionTargetPool,
} from '../../lib/api/remoteTargets';
import {
    adoptProjectActiveJobs,
    createProjectJobCard,
    deleteProjectJobCard,
    dispatchProjectJobCards,
    importProjectWorkflowSetups,
    listProjectJobCards,
    previewProjectJobCardsDispatch,
    reorderProjectJobCards,
    unqueueProjectJobCard,
    updateProjectJobCard,
    type DispatchCardsRequest,
    type DispatchPreviewCardItem,
    type DispatchPreviewResponse,
    type DispatchSelectorRequest,
    type ProjectExternalActiveJob,
    type ProjectJobCard,
    type ProjectJobCardEffectiveState,
    type ProjectJobCardLocalGpu,
    type ProjectJobCardRemoteTarget,
    type ProjectJobCardTypeGroup,
    type UpdateProjectJobCardRequest,
} from '../../lib/api/projectJobCards';
import { ProjectExternalActiveJobsPanel } from './ProjectExternalActiveJobsPanel';

type FilterTabId = 'all' | 'staged' | 'drafts' | 'active' | 'templates';

const ACTIVE_EFFECTIVE_STATES = new Set<ProjectJobCardEffectiveState>([
    'queued',
    'preparing',
    'running',
    'awaiting_input',
]);

const KEEP_CARD_TARGETS = '__keep__';
const LOCAL_TARGET_VALUE = '__local__';

export interface ProjectJobCardsSectionProps {
    projectId: string;
    searchQuery?: string;
}

interface PendingRemoteApproval {
    selector: DispatchSelectorRequest;
    preview: DispatchPreviewResponse;
    notice?: string;
}

function isCardActive(card: Pick<ProjectJobCard, 'effective_state'>): boolean {
    return ACTIVE_EFFECTIVE_STATES.has(card.effective_state);
}

function isCardDispatchSelectable(card: ProjectJobCard): boolean {
    return card.card_state !== 'template' && !isCardActive(card);
}

export function buildEditCardHref(
    projectId: string,
    card: Pick<ProjectJobCard, 'id' | 'native_route' | 'model_id' | 'mode'>,
): string {
    const route =
        card.native_route && card.native_route.startsWith('/submit') && !card.native_route.startsWith('//')
            ? card.native_route
            : `/submit?model=${encodeURIComponent(card.model_id)}&mode=${encodeURIComponent(card.mode)}`;
    const sep = route.includes('?') ? '&' : '?';
    return `${route}${sep}project_id=${encodeURIComponent(projectId)}&project_card_id=${encodeURIComponent(card.id)}`;
}

function generateIdempotencyKey(): string {
    if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
        return crypto.randomUUID();
    }
    return `pjc-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

function extractCardErrorMessage(error: unknown): string {
    if (error && typeof error === 'object' && 'response' in error) {
        const data = (error as { response?: { data?: unknown } }).response?.data;
        if (data && typeof data === 'object') {
            const record = data as Record<string, unknown>;
            if (typeof record.detail === 'string' && record.detail.trim()) return record.detail;
            if (record.detail && typeof record.detail === 'object') {
                const nested = record.detail as Record<string, unknown>;
                if (typeof nested.detail === 'string' && nested.detail.trim()) return nested.detail;
                if (typeof nested.message === 'string' && nested.message.trim()) return nested.message;
            }
            if (typeof record.message === 'string' && record.message.trim()) return record.message;
        }
    }
    return projectManagerErrorMessage(error);
}

function extractRemoteApprovalRequired(
    error: unknown,
): { detail: string; preview: DispatchPreviewResponse } | null {
    if (!error || typeof error !== 'object') return null;
    const response = (error as { response?: { status?: number; data?: unknown } }).response;
    if (!response || response.status !== 409) return null;
    const data = response.data;
    const candidates: unknown[] = [data];
    if (data && typeof data === 'object' && 'detail' in data) {
        candidates.push((data as { detail?: unknown }).detail);
    }
    for (const candidate of candidates) {
        if (!candidate || typeof candidate !== 'object') continue;
        const record = candidate as Record<string, unknown>;
        if (record.code !== 'REMOTE_APPROVAL_REQUIRED') continue;
        const preview = record.preview;
        if (preview && typeof preview === 'object' && Array.isArray((preview as DispatchPreviewResponse).cards)) {
            const detail =
                typeof record.detail === 'string' && record.detail.trim()
                    ? record.detail.trim()
                    : 'Remote execution requires explicit review and approval before queuing.';
            return { detail, preview: preview as DispatchPreviewResponse };
        }
    }
    return null;
}

function formatLocalTargetLabel(localGpus: ProjectJobCardLocalGpu[]): string {
    if (localGpus.length === 0) return 'Local';
    const formatGpu = (gpu: ProjectJobCardLocalGpu) => {
        const vram = gpu.memory_total_mb ? ` (${Math.round(gpu.memory_total_mb / 1024)} GB)` : '';
        return `${gpu.name}${vram}`;
    };
    if (localGpus.length === 1) return `Local · ${formatGpu(localGpus[0])}`;
    return `Local · ${localGpus.length} GPUs (${formatGpu(localGpus[0])})`;
}

function formatRemoteTargetLabel(target: ProjectJobCardRemoteTarget): string {
    const gpuText = target.gpu_name
        ? ` (${target.gpu_count > 1 ? `${target.gpu_count}× ` : ''}${target.gpu_name})`
        : '';
    return `Remote · ${target.label}${gpuText}`;
}

function statusBadgeMeta(
    card: ProjectJobCard,
    stagedIndex = -1,
): { label: string; className: string } {
    switch (card.effective_state) {
        case 'staged':
            return {
                label:
                    stagedIndex >= 0
                        ? `Staged #${stagedIndex + 1}`
                        : card.queue_position !== null
                            ? `Staged #${card.queue_position + 1}`
                            : 'Staged',
                className: 'border-cyan-500/50 bg-cyan-950/60 text-cyan-200',
            };
        case 'queued':
            return {
                label: 'Queued',
                className: 'border-amber-500/50 bg-amber-950/60 text-amber-200',
            };
        case 'preparing':
            return {
                label: 'Preparing',
                className: 'border-sky-500/50 bg-sky-950/60 text-sky-200',
            };
        case 'running':
            return {
                label: 'Running',
                className: 'border-blue-500/50 bg-blue-950/60 text-blue-200',
            };
        case 'awaiting_input':
            return {
                label: 'Awaiting Input',
                className: 'border-amber-500/60 bg-amber-950/70 text-amber-100',
            };
        case 'template':
            return {
                label: 'Template',
                className: 'border-violet-500/50 bg-violet-950/60 text-violet-200',
            };
        case 'draft':
        default:
            return {
                label: 'Draft',
                className: 'border-slate-600 bg-slate-800 text-slate-200',
            };
    }
}

function terminalRunBadgeMeta(status: string | null | undefined): { label: string; className: string } | null {
    const normalized = (status ?? '').trim().toLowerCase();
    if (normalized === 'completed') {
        return { label: 'Completed', className: 'border-emerald-500/50 bg-emerald-950/60 text-emerald-200' };
    }
    if (normalized === 'failed') {
        return { label: 'Failed', className: 'border-red-500/50 bg-red-950/60 text-red-200' };
    }
    if (normalized === 'cancelled') {
        return { label: 'Cancelled', className: 'border-slate-600 bg-slate-800 text-slate-300' };
    }
    return null;
}

function matchesCardSearch(card: ProjectJobCard, query: string): boolean {
    if (!query) return true;
    const needle = query.toLowerCase();
    return (
        card.name.toLowerCase().includes(needle) ||
        (card.description ?? '').toLowerCase().includes(needle) ||
        card.model_id.toLowerCase().includes(needle) ||
        card.mode.toLowerCase().includes(needle) ||
        card.effective_state.toLowerCase().includes(needle) ||
        card.settings_summary.some(
            (field) =>
                field.label.toLowerCase().includes(needle) ||
                field.value.toLowerCase().includes(needle),
        )
    );
}

function stateSortBucket(card: ProjectJobCard): number {
    if (isCardActive(card)) return 0;
    if (card.effective_state === 'staged') return 1;
    if (card.effective_state === 'draft') return 2;
    return 3;
}

function compareStagedOrder(a: ProjectJobCard, b: ProjectJobCard): number {
    const posA = a.queue_position ?? Number.MAX_SAFE_INTEGER;
    const posB = b.queue_position ?? Number.MAX_SAFE_INTEGER;
    if (posA !== posB) return posA - posB;
    const createdA = a.created_at ?? '';
    const createdB = b.created_at ?? '';
    if (createdA !== createdB) return createdA.localeCompare(createdB);
    return a.id.localeCompare(b.id);
}

export function ProjectJobCardsSection({
    projectId,
    searchQuery = '',
}: ProjectJobCardsSectionProps) {
    const queryClient = useQueryClient();
    const [manualOpen, setManualOpen] = useState<boolean | null>(null);
    const [activeTab, setActiveTab] = useState<FilterTabId>('all');
    const [selectedIds, setSelectedIds] = useState<string[]>([]);
    const [targetOverride, setTargetOverride] = useState<string>(KEEP_CARD_TARGETS);
    const [typeMenuOpen, setTypeMenuOpen] = useState(false);
    const [pendingApproval, setPendingApproval] = useState<PendingRemoteApproval | null>(null);
    const [actionError, setActionError] = useState<string | null>(null);
    const [actionNotice, setActionNotice] = useState<string | null>(null);
    const [busyCardId, setBusyCardId] = useState<string | null>(null);
    const typeMenuRef = useRef<HTMLDivElement | null>(null);

    useEffect(() => {
        setManualOpen(null);
        setSelectedIds([]);
        setPendingApproval(null);
        setActionError(null);
        setActionNotice(null);
    }, [projectId]);

    useEffect(() => {
        if (!typeMenuOpen) return undefined;
        const handlePointerDown = (event: MouseEvent) => {
            if (typeMenuRef.current && !typeMenuRef.current.contains(event.target as Node)) {
                setTypeMenuOpen(false);
            }
        };
        const handleKeyDown = (event: KeyboardEvent) => {
            if (event.key === 'Escape') setTypeMenuOpen(false);
        };
        document.addEventListener('mousedown', handlePointerDown);
        document.addEventListener('keydown', handleKeyDown);
        return () => {
            document.removeEventListener('mousedown', handlePointerDown);
            document.removeEventListener('keydown', handleKeyDown);
        };
    }, [typeMenuOpen]);

    const cardsQuery = useQuery({
        queryKey: ['project-job-cards', projectId],
        queryFn: ({ signal }) => listProjectJobCards(projectId, signal),
        refetchInterval: (query) => {
            const list = query.state.data?.cards ?? [];
            const ext = query.state.data?.external_active_jobs ?? [];
            return list.some((card) => isCardActive(card)) || ext.length > 0 ? 5000 : false;
        },
    });

    const cards = cardsQuery.data?.cards ?? [];
    const typeGroups = cardsQuery.data?.type_groups ?? [];
    const unimportedSetups = cardsQuery.data?.unimported_setups ?? [];
    const externalActiveJobs = useMemo(
        () => cardsQuery.data?.external_active_jobs ?? [],
        [cardsQuery.data?.external_active_jobs],
    );
    const localGpus = cardsQuery.data?.targets.local_gpus ?? [];
    const remoteTargets = cardsQuery.data?.targets.remote_targets ?? [];
    const readyRemoteTargets = useMemo(
        () => remoteTargets.filter((target) => target.ready),
        [remoteTargets],
    );
    const remoteTargetById = useMemo(
        () => new Map(remoteTargets.map((target) => [target.id, target])),
        [remoteTargets],
    );

    const hasContent = cards.length > 0 || unimportedSetups.length > 0 || externalActiveJobs.length > 0;
    const isOpen = manualOpen !== null ? manualOpen : hasContent;

    const orderedStagedCards = useMemo(
        () => cards.filter((card) => card.effective_state === 'staged').sort(compareStagedOrder),
        [cards],
    );

    const eligibleTypeGroups = useMemo(
        () => typeGroups.filter((group) => group.staged_count > 0),
        [typeGroups],
    );

    const trimmedSearch = searchQuery.trim();
    const searchedCards = useMemo(
        () => cards.filter((card) => matchesCardSearch(card, trimmedSearch)),
        [cards, trimmedSearch],
    );
    const searchedExternalActiveJobs = useMemo<ProjectExternalActiveJob[]>(() => {
        if (!trimmedSearch) return externalActiveJobs;
        const needle = trimmedSearch.toLowerCase();
        return externalActiveJobs.filter((job) =>
            [
                job.name,
                job.model_id,
                job.mode,
                job.type_label,
                job.batch_name,
                job.experiment_name,
                job.status,
                job.execution_target_label,
                ...job.settings_summary.map((f) => `${f.label} ${f.value}`),
            ]
                .filter(Boolean)
                .join(' ')
                .toLowerCase()
                .includes(needle),
        );
    }, [externalActiveJobs, trimmedSearch]);

    const tabCounts = useMemo(() => {
        let staged = 0;
        let drafts = 0;
        let active = searchedExternalActiveJobs.length;
        let templates = 0;
        for (const card of searchedCards) {
            if (isCardActive(card)) active += 1;
            else if (card.effective_state === 'staged') staged += 1;
            else if (card.effective_state === 'draft') drafts += 1;
            else if (card.effective_state === 'template') templates += 1;
        }
        return {
            all: searchedCards.length + searchedExternalActiveJobs.length,
            staged,
            drafts,
            active,
            templates,
        };
    }, [searchedCards, searchedExternalActiveJobs.length]);

    const visibleCards = useMemo(() => {
        let list: ProjectJobCard[];
        switch (activeTab) {
            case 'staged':
                list = searchedCards.filter((card) => card.effective_state === 'staged');
                return [...list].sort(compareStagedOrder);
            case 'drafts':
                return searchedCards.filter((card) => card.effective_state === 'draft');
            case 'active':
                return searchedCards.filter((card) => isCardActive(card));
            case 'templates':
                return searchedCards.filter((card) => card.effective_state === 'template');
            case 'all':
            default:
                return [...searchedCards].sort((a, b) => {
                    const bucketDiff = stateSortBucket(a) - stateSortBucket(b);
                    if (bucketDiff !== 0) return bucketDiff;
                    if (a.effective_state === 'staged' && b.effective_state === 'staged') {
                        return compareStagedOrder(a, b);
                    }
                    return 0;
                });
        }
    }, [activeTab, searchedCards]);

    const selectableCardMap = useMemo(() => {
        const map = new Map<string, ProjectJobCard>();
        for (const card of cards) {
            if (isCardDispatchSelectable(card) && card.is_ready) {
                map.set(card.id, card);
            }
        }
        return map;
    }, [cards]);

    const effectiveSelectedCards = useMemo(
        () =>
            selectedIds
                .map((id) => selectableCardMap.get(id))
                .filter((card): card is ProjectJobCard => Boolean(card)),
        [selectableCardMap, selectedIds],
    );
    const effectiveSelectedSet = useMemo(
        () => new Set(effectiveSelectedCards.map((card) => card.id)),
        [effectiveSelectedCards],
    );

    const invalidateProjectCards = async (includeHub = false) => {
        const tasks: Array<Promise<unknown>> = [
            queryClient.invalidateQueries({ queryKey: ['project-job-cards', projectId] }),
        ];
        if (includeHub) {
            tasks.push(queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] }));
            tasks.push(queryClient.invalidateQueries({ queryKey: ['projects-index'] }));
        }
        await Promise.all(tasks);
    };

    const adoptActiveMutation = useMutation({
        mutationFn: ({ recallToStaged, jobIds }: { recallToStaged: boolean; jobIds?: string[] }) =>
            adoptProjectActiveJobs(projectId, {
                recall_to_staged: recallToStaged,
                ...(jobIds && jobIds.length > 0 ? { job_ids: jobIds } : {}),
            }),
        onMutate: () => {
            setActionError(null);
            setActionNotice(null);
        },
        onSuccess: async (result, vars) => {
            if (vars.recallToStaged) {
                setActionNotice(
                    `Moved ${result.recalled_count} queued job${result.recalled_count === 1 ? '' : 's'} into the Staged project queue` +
                        (result.skipped.length > 0 ? ` (${result.skipped.length} kept live/skipped)` : '') +
                        '.',
                );
            } else {
                setActionNotice(
                    `Now tracking ${result.adopted_count} live project job${result.adopted_count === 1 ? '' : 's'} as Job Cards` +
                        (result.skipped.length > 0 ? ` (${result.skipped.length} skipped)` : '') +
                        '.',
                );
            }
            await invalidateProjectCards(true);
        },
        onError: (error) => {
            setActionError(extractCardErrorMessage(error));
        },
    });

    const importSetupsMutation = useMutation({
        mutationFn: () => importProjectWorkflowSetups(projectId, {}),
        onMutate: () => {
            setActionError(null);
            setActionNotice(null);
        },
        onSuccess: async (result) => {
            setActionNotice(
                `Imported ${result.imported_count} saved setup${result.imported_count === 1 ? '' : 's'}` +
                    (result.skipped_count > 0 ? ` (${result.skipped_count} already imported)` : '') +
                    '.',
            );
            await invalidateProjectCards(true);
        },
        onError: (error) => {
            setActionError(extractCardErrorMessage(error));
        },
    });

    const updateCardMutation = useMutation({
        mutationFn: ({ cardId, payload }: { cardId: string; payload: UpdateProjectJobCardRequest }) =>
            updateProjectJobCard(projectId, cardId, payload),
        onMutate: ({ cardId }) => {
            setActionError(null);
            setActionNotice(null);
            setBusyCardId(cardId);
        },
        onSuccess: async () => {
            await invalidateProjectCards(false);
        },
        onError: (error) => {
            setActionError(extractCardErrorMessage(error));
        },
        onSettled: () => {
            setBusyCardId(null);
        },
    });

    const cloneCardMutation = useMutation({
        mutationFn: (payload: Parameters<typeof createProjectJobCard>[1]) =>
            createProjectJobCard(projectId, payload),
        onMutate: (payload) => {
            setActionError(null);
            setActionNotice(null);
            setBusyCardId(payload.from_card_id ?? payload.from_template_id ?? null);
        },
        onSuccess: async (created) => {
            setActionNotice(
                created.card_state === 'template'
                    ? `Saved template "${created.name}".`
                    : `Created card "${created.name}".`,
            );
            await invalidateProjectCards(false);
        },
        onError: (error) => {
            setActionError(extractCardErrorMessage(error));
        },
        onSettled: () => {
            setBusyCardId(null);
        },
    });

    const reorderMutation = useMutation({
        mutationFn: (cardIds: string[]) => reorderProjectJobCards(projectId, cardIds),
        onMutate: () => {
            setActionError(null);
            setActionNotice(null);
        },
        onSuccess: async () => {
            await invalidateProjectCards(false);
        },
        onError: (error) => {
            setActionError(extractCardErrorMessage(error));
        },
    });

    const unqueueMutation = useMutation({
        mutationFn: (cardId: string) => unqueueProjectJobCard(projectId, cardId, 'staged'),
        onMutate: (cardId) => {
            setActionError(null);
            setActionNotice(null);
            setBusyCardId(cardId);
        },
        onSuccess: async (updated) => {
            setActionNotice(`Unqueued "${updated.name}" back to ${updated.card_state}.`);
            await invalidateProjectCards(true);
        },
        onError: (error) => {
            setActionError(extractCardErrorMessage(error));
        },
        onSettled: () => {
            setBusyCardId(null);
        },
    });

    const deleteCardMutation = useMutation({
        mutationFn: (cardId: string) => deleteProjectJobCard(projectId, cardId),
        onMutate: (cardId) => {
            setActionError(null);
            setActionNotice(null);
            setBusyCardId(cardId);
        },
        onSuccess: async (result) => {
            setSelectedIds((prev) => prev.filter((id) => id !== result.card_id));
            await invalidateProjectCards(true);
        },
        onError: (error) => {
            setActionError(extractCardErrorMessage(error));
        },
        onSettled: () => {
            setBusyCardId(null);
        },
    });

    const previewMutation = useMutation({
        mutationFn: (selector: DispatchSelectorRequest) =>
            previewProjectJobCardsDispatch(projectId, selector),
        onMutate: () => {
            setActionError(null);
            setActionNotice(null);
        },
        onSuccess: (preview, selector) => {
            setPendingApproval({ selector, preview });
        },
        onError: (error) => {
            setActionError(extractCardErrorMessage(error));
        },
    });

    const dispatchMutation = useMutation({
        mutationFn: ({ payload }: { selector: DispatchSelectorRequest; payload: DispatchCardsRequest }) =>
            dispatchProjectJobCards(projectId, payload, generateIdempotencyKey()),
        onMutate: () => {
            setActionError(null);
            setActionNotice(null);
        },
        onSuccess: async (result) => {
            setPendingApproval(null);
            const submittedIds = new Set(result.submitted.map((item) => item.card_id));
            setSelectedIds((prev) => prev.filter((id) => !submittedIds.has(id)));
            if (result.failed.length > 0) {
                setActionError(
                    `Queued ${result.submitted.length} job(s); ${result.failed.length} failed: ` +
                        result.failed.map((item) => `${item.name}: ${item.detail}`).join('; '),
                );
            } else {
                setActionNotice(
                    `Queued ${result.submitted.length} job${result.submitted.length === 1 ? '' : 's'}` +
                        (result.batch_name ? ` (${result.batch_name})` : '') +
                        '.',
                );
            }
            await invalidateProjectCards(true);
        },
        onError: (error, variables) => {
            const approvalRequired = extractRemoteApprovalRequired(error);
            if (approvalRequired) {
                setPendingApproval({
                    selector: variables.selector,
                    preview: approvalRequired.preview,
                    notice: approvalRequired.detail,
                });
                return;
            }
            setActionError(extractCardErrorMessage(error));
        },
    });

    const isDispatchBusy = previewMutation.isPending || dispatchMutation.isPending;

    const buildTargetOverrideFields = (): Pick<
        DispatchSelectorRequest,
        'override_target' | 'execution_target_id'
    > => {
        if (targetOverride === KEEP_CARD_TARGETS) return {};
        if (targetOverride === LOCAL_TARGET_VALUE) {
            return { override_target: true, execution_target_id: null };
        }
        return { override_target: true, execution_target_id: targetOverride };
    };

    const startDispatchFlow = (selector: DispatchSelectorRequest, targetCards: ProjectJobCard[]) => {
        const isRemoteOverride =
            targetOverride !== KEEP_CARD_TARGETS && targetOverride !== LOCAL_TARGET_VALUE;
        const isLocalOverride = targetOverride === LOCAL_TARGET_VALUE;
        const anyEffectiveRemote = isRemoteOverride
            ? true
            : isLocalOverride
                ? false
                : targetCards.some((card) => Boolean(card.execution_target_id));

        if (anyEffectiveRemote) {
            previewMutation.mutate(selector);
            return;
        }
        dispatchMutation.mutate({ selector, payload: selector });
    };

    const handleQueueSelected = () => {
        if (effectiveSelectedCards.length === 0) return;
        const selector: DispatchSelectorRequest = {
            card_ids: effectiveSelectedCards.map((card) => card.id),
            ...buildTargetOverrideFields(),
        };
        startDispatchFlow(selector, effectiveSelectedCards);
    };

    const handleQueueByType = (group: ProjectJobCardTypeGroup) => {
        setTypeMenuOpen(false);
        const selector: DispatchSelectorRequest = {
            by_model_id: group.model_id,
            ...(group.mode ? { by_mode: group.mode } : {}),
            ...buildTargetOverrideFields(),
        };
        const matchingCards = cards.filter(
            (card) =>
                card.effective_state === 'staged' &&
                card.model_id === group.model_id &&
                (!group.mode || card.mode === group.mode),
        );
        startDispatchFlow(selector, matchingCards);
    };

    const handleConfirmRemoteApproval = () => {
        if (!pendingApproval) return;
        const approvals: Record<string, string> = {};
        const approvedRequests: Record<string, Record<string, unknown>> = {};
        for (const item of pendingApproval.preview.cards) {
            if (item.approval_digest) {
                approvals[item.card_id] = item.approval_digest;
            }
            if (item.approved_request) {
                approvedRequests[item.card_id] = item.approved_request;
            }
        }
        const payload: DispatchCardsRequest = {
            ...pendingApproval.selector,
            approvals,
            approved_requests: approvedRequests,
        };
        dispatchMutation.mutate({ selector: pendingApproval.selector, payload });
    };

    const handleToggleSelectCard = (cardId: string) => {
        setSelectedIds((prev) =>
            prev.includes(cardId) ? prev.filter((id) => id !== cardId) : [...prev, cardId],
        );
    };

    const handleMoveStagedCard = (cardId: string, direction: -1 | 1) => {
        const ids = orderedStagedCards.map((card) => card.id);
        const index = ids.indexOf(cardId);
        const targetIndex = index + direction;
        if (index < 0 || targetIndex < 0 || targetIndex >= ids.length) return;
        const nextIds = [...ids];
        [nextIds[index], nextIds[targetIndex]] = [nextIds[targetIndex], nextIds[index]];
        reorderMutation.mutate(nextIds);
    };

    const localTargetLabel = formatLocalTargetLabel(localGpus);
    const newCardHref = `/submit?project_id=${encodeURIComponent(projectId)}&new_card=1`;

    const formatPreviewTarget = (item: DispatchPreviewCardItem): string => {
        if (!item.effective_target_id) return 'Local';
        const poolLabel = formatExecutionTargetPoolLabel(item.effective_target_id);
        if (poolLabel) return poolLabel;
        const remote = remoteTargetById.get(item.effective_target_id);
        return remote ? formatRemoteTargetLabel(remote) : `Remote · ${item.effective_target_id}`;
    };

    const tabs: Array<{ id: FilterTabId; label: string; count: number }> = [
        { id: 'all', label: 'All', count: tabCounts.all },
        { id: 'staged', label: 'Staged', count: tabCounts.staged },
        { id: 'drafts', label: 'Drafts', count: tabCounts.drafts },
        { id: 'active', label: 'Active / Queued', count: tabCounts.active },
        { id: 'templates', label: 'Templates', count: tabCounts.templates },
    ];

    const canApprovePending =
        Boolean(pendingApproval) &&
        pendingApproval!.preview.all_admissible &&
        pendingApproval!.preview.cards.length > 0 &&
        pendingApproval!.preview.cards.every((item) => item.admissible) &&
        !dispatchMutation.isPending;

    return (
        <section
            aria-labelledby="section-job-cards-heading"
            className="overflow-hidden rounded-xl border border-slate-700 bg-slate-900/90"
        >
            <div className="flex flex-wrap items-center justify-between gap-2 bg-slate-800/70 transition-colors hover:bg-slate-800">
                <button
                    id="section-job-cards-heading"
                    type="button"
                    aria-expanded={isOpen}
                    onClick={() => setManualOpen(!isOpen)}
                    className="flex min-w-0 flex-1 items-center gap-3 px-4 py-3.5 text-left focus:outline-none focus:ring-2 focus:ring-inset focus:ring-cyan-400"
                >
                    <span aria-hidden="true" className="text-xs font-bold text-slate-300">
                        {isOpen ? '▾' : '▸'}
                    </span>
                    <span className="truncate text-sm font-semibold text-slate-100">
                        Job Cards &amp; Queue
                    </span>
                    <span
                        className={
                            cards.length + externalActiveJobs.length > 0
                                ? 'inline-flex min-w-[1.75rem] justify-center rounded-full border border-slate-500 bg-slate-700 px-2 py-0.5 text-xs font-semibold text-slate-100'
                                : 'inline-flex min-w-[1.75rem] justify-center rounded-full border border-slate-600 bg-slate-900 px-2 py-0.5 text-xs font-semibold text-slate-300'
                        }
                    >
                        {cards.length + externalActiveJobs.length}
                    </span>
                    {tabCounts.staged > 0 && (
                        <span className="rounded-full border border-cyan-500/40 bg-cyan-950/60 px-2 py-0.5 text-[11px] font-medium text-cyan-200">
                            {tabCounts.staged} staged
                        </span>
                    )}
                    {tabCounts.active > 0 && (
                        <span className="rounded-full border border-blue-500/40 bg-blue-950/60 px-2 py-0.5 text-[11px] font-medium text-blue-200">
                            {tabCounts.active} active
                        </span>
                    )}
                </button>
                <div className="shrink-0 pr-3">
                    <Link
                        to={newCardHref}
                        className="inline-flex items-center rounded-lg border border-cyan-500/60 bg-cyan-950/60 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/70"
                    >
                        + New Job Card
                    </Link>
                </div>
            </div>

            {isOpen && (
                <div className="space-y-4 border-t border-slate-700 p-4">
                    {cardsQuery.isLoading && (
                        <p role="status" className="text-sm text-slate-300">
                            Loading job cards…
                        </p>
                    )}

                    {cardsQuery.isError && (
                        <p
                            role="alert"
                            className="rounded-lg border border-red-500/50 bg-red-950/60 px-3 py-2 text-xs text-red-200"
                        >
                            {extractCardErrorMessage(cardsQuery.error)}
                        </p>
                    )}

                    {unimportedSetups.length > 0 && (
                        <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-cyan-500/40 bg-cyan-950/30 px-4 py-3">
                            <div className="min-w-0 flex-1">
                                <p className="text-sm font-medium text-cyan-100">
                                    {unimportedSetups.length} saved workflow{' '}
                                    {unimportedSetups.length === 1 ? 'setup' : 'setups'} available
                                </p>
                                <p className="mt-0.5 text-xs text-slate-300">
                                    Import open setups into editable project job cards without modifying experiment records.
                                </p>
                            </div>
                            <button
                                type="button"
                                disabled={importSetupsMutation.isPending}
                                onClick={() => importSetupsMutation.mutate()}
                                className="shrink-0 rounded-lg bg-cyan-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
                            >
                                {importSetupsMutation.isPending
                                    ? 'Importing…'
                                    : `Import ${unimportedSetups.length} saved setup${unimportedSetups.length === 1 ? '' : 's'}`}
                            </button>
                        </div>
                    )}

                    {actionError && (
                        <p
                            role="alert"
                            className="rounded-lg border border-red-500/50 bg-red-950/60 px-3 py-2 text-xs text-red-200"
                        >
                            {actionError}
                        </p>
                    )}

                    {actionNotice && (
                        <p
                            role="status"
                            className="rounded-lg border border-emerald-500/40 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-200"
                        >
                            {actionNotice}
                        </p>
                    )}

                    <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 pb-3">
                        <div
                            role="tablist"
                            aria-label="Filter job cards"
                            className="inline-flex flex-wrap gap-1 rounded-lg border border-slate-700 bg-slate-950 p-1"
                        >
                            {tabs.map((tab) => {
                                const active = activeTab === tab.id;
                                return (
                                    <button
                                        key={tab.id}
                                        type="button"
                                        role="tab"
                                        aria-selected={active}
                                        onClick={() => setActiveTab(tab.id)}
                                        className={
                                            active
                                                ? 'inline-flex items-center gap-1.5 rounded-md bg-slate-700 px-2.5 py-1 text-xs font-semibold text-slate-100'
                                                : 'inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium text-slate-300 hover:bg-slate-800/80 hover:text-slate-100'
                                        }
                                    >
                                        <span>{tab.label}</span>
                                        <span className="rounded-full bg-slate-900/80 px-1.5 py-0.2 text-[10px] text-slate-300">
                                            {tab.count}
                                        </span>
                                    </button>
                                );
                            })}
                        </div>

                        <div className="flex flex-wrap items-center gap-2">
                            <select
                                aria-label="Dispatch target override"
                                value={targetOverride}
                                disabled={isDispatchBusy}
                                onChange={(event) => setTargetOverride(event.target.value)}
                                className="rounded-lg border border-slate-600 bg-slate-950 px-2.5 py-1.5 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none disabled:opacity-50"
                            >
                                <option value={KEEP_CARD_TARGETS}>Keep card targets</option>
                                <option value={LOCAL_TARGET_VALUE}>Local</option>
                                <option value={EXECUTION_TARGET_POOL_ANY_REMOTE}>Any Ready Remote</option>
                                <option value={EXECUTION_TARGET_POOL_ANY_WORKER}>Any Worker (Local + Remote)</option>
                                {readyRemoteTargets.map((target) => (
                                    <option key={target.id} value={target.id}>
                                        {formatRemoteTargetLabel(target)}
                                    </option>
                                ))}
                            </select>

                            <button
                                type="button"
                                disabled={effectiveSelectedCards.length === 0 || isDispatchBusy}
                                onClick={handleQueueSelected}
                                className="rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-cyan-500 disabled:cursor-not-allowed disabled:opacity-50"
                            >
                                {isDispatchBusy
                                    ? 'Working…'
                                    : `Queue Selected (${effectiveSelectedCards.length})`}
                            </button>

                            {effectiveSelectedCards.length > 0 && (
                                <button
                                    type="button"
                                    disabled={isDispatchBusy}
                                    onClick={() => setSelectedIds([])}
                                    className="rounded-lg border border-slate-600 px-2.5 py-1.5 text-xs font-medium text-slate-300 hover:bg-slate-800"
                                >
                                    Clear
                                </button>
                            )}

                            <div ref={typeMenuRef} className="relative">
                                <button
                                    type="button"
                                    aria-haspopup="menu"
                                    aria-expanded={typeMenuOpen}
                                    disabled={eligibleTypeGroups.length === 0 || isDispatchBusy}
                                    onClick={() => setTypeMenuOpen((prev) => !prev)}
                                    className="rounded-lg border border-cyan-500/60 bg-cyan-950/60 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/70 disabled:cursor-not-allowed disabled:opacity-50"
                                >
                                    Queue by type ▾
                                </button>
                                {typeMenuOpen && eligibleTypeGroups.length > 0 && (
                                    <div
                                        role="menu"
                                        className="absolute right-0 z-30 mt-1.5 min-w-[15rem] rounded-xl border border-slate-700 bg-slate-900 p-1.5 shadow-xl"
                                    >
                                        {eligibleTypeGroups.map((group) => {
                                            const groupKey = `${group.model_id}:${group.mode ?? ''}`;
                                            const labelText = group.label || group.model_id;
                                            return (
                                                <button
                                                    key={groupKey}
                                                    type="button"
                                                    role="menuitem"
                                                    onClick={() => handleQueueByType(group)}
                                                    className="flex w-full items-center justify-between gap-3 rounded-lg px-3 py-2 text-left text-xs font-medium text-slate-100 hover:bg-slate-800"
                                                >
                                                    <span>
                                                        Queue all {labelText} ({group.staged_count})
                                                    </span>
                                                </button>
                                            );
                                        })}
                                    </div>
                                )}
                            </div>
                        </div>
                    </div>

                    {(activeTab === 'all' || activeTab === 'active') && searchedExternalActiveJobs.length > 0 && (
                        <ProjectExternalActiveJobsPanel
                            jobs={searchedExternalActiveJobs}
                            busy={adoptActiveMutation.isPending}
                            onAdoptAll={(recallToStaged, jobIds) => adoptActiveMutation.mutate({ recallToStaged, jobIds })}
                        />
                    )}

                    {!cardsQuery.isLoading && visibleCards.length === 0 ? (
                        (activeTab === 'all' || activeTab === 'active') && searchedExternalActiveJobs.length > 0 ? null : (
                            <div className="rounded-xl border border-dashed border-slate-700 bg-slate-950/40 px-4 py-6 text-center text-sm text-slate-400">
                                {cards.length === 0 && externalActiveJobs.length === 0
                                    ? 'No job cards yet. Use + New Job Card to configure a run in a native launcher.'
                                    : 'No job cards match this filter.'}
                            </div>
                        )
                    ) : (
                        <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                            {visibleCards.map((card) => {
                                const active = isCardActive(card);
                                const selectable = isCardDispatchSelectable(card);
                                const selected = effectiveSelectedSet.has(card.id);
                                const cardBusy = busyCardId === card.id || reorderMutation.isPending;
                                const stagedIndex =
                                    card.effective_state === 'staged'
                                        ? orderedStagedCards.findIndex((item) => item.id === card.id)
                                        : -1;
                                const statusMeta = statusBadgeMeta(card, stagedIndex);
                                const terminalMeta = !active
                                    ? terminalRunBadgeMeta(card.last_run_status ?? card.active_job?.status)
                                    : null;
                                const editHref = buildEditCardHref(projectId, card);
                                const currentTargetValue = card.execution_target_id ?? LOCAL_TARGET_VALUE;
                                const currentTargetIsPool = isExecutionTargetPool(card.execution_target_id);
                                const currentTargetMissingReady =
                                    Boolean(card.execution_target_id) &&
                                    !currentTargetIsPool &&
                                    !readyRemoteTargets.some((t) => t.id === card.execution_target_id);
                                const cardRemoteTarget =
                                    card.execution_target_id && !currentTargetIsPool
                                        ? remoteTargetById.get(card.execution_target_id)
                                        : undefined;
                                const cardPinGpuOptions: Array<{ index: number; label: string }> =
                                    card.execution_target_id === null
                                        ? localGpus.length > 1
                                            ? localGpus.map((gpu) => ({ index: gpu.index, label: `GPU ${gpu.index} · ${gpu.name}` }))
                                            : []
                                        : !currentTargetIsPool && cardRemoteTarget && cardRemoteTarget.gpu_count > 1
                                            ? (cardRemoteTarget.gpus && cardRemoteTarget.gpus.length > 0
                                                ? cardRemoteTarget.gpus.map((gpu) => ({
                                                      index: gpu.index,
                                                      label: `GPU ${gpu.index}${gpu.name ? ` · ${gpu.name}` : ''}`,
                                                  }))
                                                : Array.from({ length: cardRemoteTarget.gpu_count }, (_, idx) => ({
                                                      index: idx,
                                                      label: `GPU ${idx}${cardRemoteTarget.gpu_name ? ` · ${cardRemoteTarget.gpu_name}` : ''}`,
                                                  })))
                                            : [];
                                const missingTargetInfo = card.execution_target_id
                                    ? remoteTargetById.get(card.execution_target_id)
                                    : undefined;

                                return (
                                    <article
                                        key={card.id}
                                        data-card-id={card.id}
                                        className={`flex flex-col gap-3 rounded-xl border p-4 transition-colors ${
                                            selected
                                                ? 'border-cyan-400/80 bg-slate-900/95'
                                                : 'border-slate-700/80 bg-slate-950/70'
                                        }`}
                                    >
                                        <div className="flex items-start justify-between gap-2">
                                            <div className="flex min-w-0 flex-1 items-start gap-2.5">
                                                {selectable && (
                                                    <input
                                                        type="checkbox"
                                                        aria-label={`Select ${card.name}`}
                                                        checked={selected}
                                                        disabled={!card.is_ready || isDispatchBusy}
                                                        title={
                                                            card.is_ready
                                                                ? 'Select card to queue'
                                                                : 'Complete draft settings in native launcher before queuing'
                                                        }
                                                        onChange={() => handleToggleSelectCard(card.id)}
                                                        className="mt-1 h-4 w-4 rounded border-slate-500 bg-slate-900 text-cyan-500 focus:ring-cyan-400 disabled:opacity-40"
                                                    />
                                                )}
                                                <div className="min-w-0 flex-1">
                                                    <h3 className="truncate text-sm font-semibold text-slate-100" title={card.name}>
                                                        {card.name}
                                                    </h3>
                                                    {card.description && (
                                                        <p className="mt-0.5 line-clamp-2 text-xs text-slate-400">
                                                            {card.description}
                                                        </p>
                                                    )}
                                                </div>
                                            </div>

                                            <div className="flex shrink-0 flex-wrap items-center justify-end gap-1.5">
                                                <span
                                                    className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold ${statusMeta.className}`}
                                                >
                                                    {statusMeta.label}
                                                </span>
                                                {terminalMeta && (
                                                    <span
                                                        className={`rounded-full border px-2 py-0.5 text-[11px] font-semibold ${terminalMeta.className}`}
                                                    >
                                                        {terminalMeta.label}
                                                    </span>
                                                )}
                                                {!card.is_ready && card.card_state === 'draft' && (
                                                    <span className="rounded-full border border-amber-500/50 bg-amber-950/50 px-2 py-0.5 text-[11px] font-medium text-amber-200">
                                                        Incomplete
                                                    </span>
                                                )}
                                                {stagedIndex >= 0 && (
                                                    <div className="inline-flex items-center gap-0.5">
                                                        <button
                                                            type="button"
                                                            aria-label={`Move ${card.name} up`}
                                                            disabled={stagedIndex === 0 || cardBusy}
                                                            onClick={() => handleMoveStagedCard(card.id, -1)}
                                                            className="rounded border border-slate-600 bg-slate-900 px-1.5 py-0.5 text-xs font-semibold text-slate-200 hover:bg-slate-800 disabled:opacity-35"
                                                            title="Move earlier in staged order"
                                                        >
                                                            ↑
                                                        </button>
                                                        <button
                                                            type="button"
                                                            aria-label={`Move ${card.name} down`}
                                                            disabled={stagedIndex === orderedStagedCards.length - 1 || cardBusy}
                                                            onClick={() => handleMoveStagedCard(card.id, 1)}
                                                            className="rounded border border-slate-600 bg-slate-900 px-1.5 py-0.5 text-xs font-semibold text-slate-200 hover:bg-slate-800 disabled:opacity-35"
                                                            title="Move later in staged order"
                                                        >
                                                            ↓
                                                        </button>
                                                    </div>
                                                )}
                                            </div>
                                        </div>

                                        <div className="flex flex-wrap items-center gap-1.5">
                                            <span className="rounded border border-cyan-500/40 bg-cyan-950/40 px-2 py-0.5 text-[11px] font-medium text-cyan-200">
                                                {card.model_id}
                                            </span>
                                            <span className="rounded border border-slate-600 bg-slate-800/80 px-2 py-0.5 text-[11px] font-medium text-slate-200">
                                                {card.mode}
                                            </span>
                                        </div>

                                        {card.settings_summary.length > 0 && (
                                            <dl className="grid grid-cols-2 gap-x-3 gap-y-1.5 rounded-lg border border-slate-800 bg-slate-900/70 p-2.5 text-xs">
                                                {card.settings_summary.map((field) => (
                                                    <div
                                                        key={field.key}
                                                        className={field.span === 2 ? 'col-span-2 min-w-0' : 'min-w-0'}
                                                    >
                                                        <dt className="text-[11px] text-slate-400">{field.label}</dt>
                                                        <dd
                                                            className="truncate font-medium text-slate-100"
                                                            title={field.value}
                                                        >
                                                            {field.value}
                                                        </dd>
                                                    </div>
                                                ))}
                                            </dl>
                                        )}

                                        {card.active_job?.error_message && (
                                            <p className="rounded-lg border border-red-500/40 bg-red-950/40 px-2.5 py-1.5 text-[11px] text-red-200">
                                                {card.active_job.error_message}
                                            </p>
                                        )}

                                        <label className="block text-[11px] font-medium text-slate-400">
                                            Compute target
                                            <select
                                                aria-label={`Compute target for ${card.name}`}
                                                value={currentTargetValue}
                                                disabled={active || cardBusy}
                                                onChange={(event) => {
                                                    const nextTarget =
                                                        event.target.value === LOCAL_TARGET_VALUE
                                                            ? null
                                                            : event.target.value;
                                                    updateCardMutation.mutate({
                                                        cardId: card.id,
                                                        payload: { execution_target_id: nextTarget },
                                                    });
                                                }}
                                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none disabled:opacity-50"
                                            >
                                                <option value={LOCAL_TARGET_VALUE}>{localTargetLabel}</option>
                                                <option value={EXECUTION_TARGET_POOL_ANY_REMOTE}>Any Ready Remote</option>
                                                <option value={EXECUTION_TARGET_POOL_ANY_WORKER}>Any Worker (Local + Remote)</option>
                                                {readyRemoteTargets.map((target) => (
                                                    <option key={target.id} value={target.id}>
                                                        {formatRemoteTargetLabel(target)}
                                                    </option>
                                                ))}
                                                {currentTargetMissingReady && card.execution_target_id && (
                                                    <option value={card.execution_target_id}>
                                                        Remote · {missingTargetInfo?.label ?? card.execution_target_id} (Unavailable)
                                                    </option>
                                                )}
                                            </select>
                                        </label>

                                        {cardPinGpuOptions.length > 1 && (
                                            <label className="block text-[11px] font-medium text-slate-400">
                                                GPU pin
                                                <select
                                                    aria-label={`GPU pin for ${card.name}`}
                                                    value={card.pinned_gpu ?? ''}
                                                    disabled={active || cardBusy}
                                                    onChange={(event) => {
                                                        const nextGpu =
                                                            event.target.value === ''
                                                                ? null
                                                                : Number(event.target.value);
                                                        updateCardMutation.mutate({
                                                            cardId: card.id,
                                                            payload: { pinned_gpu: nextGpu },
                                                        });
                                                    }}
                                                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none disabled:opacity-50"
                                                >
                                                    <option value="">Auto GPU</option>
                                                    {cardPinGpuOptions.map((gpu) => (
                                                        <option key={gpu.index} value={gpu.index}>
                                                            {gpu.label}
                                                        </option>
                                                    ))}
                                                </select>
                                            </label>
                                        )}

                                        <div className="mt-auto flex flex-wrap items-center gap-1.5 border-t border-slate-800 pt-2.5">
                                            <Link
                                                to={editHref}
                                                className="rounded-lg border border-slate-600 bg-slate-900 px-2.5 py-1 text-xs font-semibold text-slate-100 hover:border-cyan-400 hover:text-cyan-200"
                                            >
                                                Edit
                                            </Link>

                                            {!active && card.card_state === 'draft' && (
                                                <button
                                                    type="button"
                                                    disabled={!card.is_ready || cardBusy}
                                                    onClick={() =>
                                                        updateCardMutation.mutate({
                                                            cardId: card.id,
                                                            payload: { card_state: 'staged' },
                                                        })
                                                    }
                                                    className="rounded-lg border border-cyan-500/60 bg-cyan-950/60 px-2.5 py-1 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/70 disabled:opacity-45"
                                                >
                                                    Stage
                                                </button>
                                            )}

                                            {!active && card.card_state === 'staged' && (
                                                <button
                                                    type="button"
                                                    disabled={cardBusy}
                                                    onClick={() =>
                                                        updateCardMutation.mutate({
                                                            cardId: card.id,
                                                            payload: { card_state: 'draft' },
                                                        })
                                                    }
                                                    className="rounded-lg border border-slate-600 bg-slate-900 px-2.5 py-1 text-xs font-semibold text-slate-200 hover:bg-slate-800 disabled:opacity-45"
                                                >
                                                    Unstage
                                                </button>
                                            )}

                                            {card.can_unqueue && (
                                                <button
                                                    type="button"
                                                    disabled={cardBusy}
                                                    onClick={() => unqueueMutation.mutate(card.id)}
                                                    className="rounded-lg border border-amber-500/60 bg-amber-950/60 px-2.5 py-1 text-xs font-semibold text-amber-200 hover:bg-amber-900/70 disabled:opacity-45"
                                                >
                                                    Unqueue
                                                </button>
                                            )}

                                            {card.active_job && (
                                                <Link
                                                    to={
                                                        card.active_job.open_href ||
                                                        `/jobs/${encodeURIComponent(card.active_job.id)}`
                                                    }
                                                    className="rounded-lg border border-emerald-500/50 bg-emerald-950/50 px-2.5 py-1 text-xs font-semibold text-emerald-200 hover:bg-emerald-900/60"
                                                >
                                                    Open Results
                                                </Link>
                                            )}

                                            {card.card_state === 'template' ? (
                                                <button
                                                    type="button"
                                                    disabled={cardBusy}
                                                    onClick={() =>
                                                        cloneCardMutation.mutate({
                                                            from_template_id: card.id,
                                                            card_state: 'draft',
                                                            name: card.name.replace(/\s*\(Template\)$/i, '') || card.name,
                                                        })
                                                    }
                                                    className="rounded-lg border border-cyan-500/50 bg-cyan-950/50 px-2.5 py-1 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/60 disabled:opacity-45"
                                                >
                                                    + New Card from Template
                                                </button>
                                            ) : (
                                                <>
                                                    <button
                                                        type="button"
                                                        disabled={cardBusy}
                                                        onClick={() =>
                                                            cloneCardMutation.mutate({
                                                                from_card_id: card.id,
                                                                card_state: 'template',
                                                                name: `${card.name} (Template)`,
                                                            })
                                                        }
                                                        className="rounded-lg border border-slate-600 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-45"
                                                    >
                                                        Save as Template
                                                    </button>
                                                    <button
                                                        type="button"
                                                        disabled={cardBusy}
                                                        onClick={() =>
                                                            cloneCardMutation.mutate({
                                                                from_card_id: card.id,
                                                                card_state: 'draft',
                                                                name: `${card.name} (Copy)`,
                                                            })
                                                        }
                                                        className="rounded-lg border border-slate-600 bg-slate-900 px-2.5 py-1 text-xs font-medium text-slate-200 hover:bg-slate-800 disabled:opacity-45"
                                                    >
                                                        Duplicate
                                                    </button>
                                                </>
                                            )}

                                            <button
                                                type="button"
                                                disabled={cardBusy}
                                                onClick={() => deleteCardMutation.mutate(card.id)}
                                                className="ml-auto rounded-lg border border-slate-700 px-2.5 py-1 text-xs font-medium text-slate-300 hover:border-red-400 hover:text-red-200 disabled:opacity-45"
                                            >
                                                Delete
                                            </button>
                                        </div>
                                    </article>
                                );
                            })}
                        </div>
                    )}
                </div>
            )}

            {pendingApproval && (
                <div
                    className="fixed inset-0 z-[100] grid place-items-center bg-black/75 p-4"
                    onMouseDown={(event) => {
                        if (event.currentTarget === event.target && !dispatchMutation.isPending) {
                            setPendingApproval(null);
                        }
                    }}
                >
                    <section
                        role="dialog"
                        aria-modal="true"
                        aria-labelledby="remote-dispatch-approval-title"
                        className="flex max-h-[85vh] w-full max-w-3xl flex-col rounded-2xl border border-slate-700 bg-slate-900 text-slate-100 shadow-2xl"
                    >
                        <header className="flex items-start justify-between gap-4 border-b border-slate-700 px-5 py-4">
                            <div>
                                <h2
                                    id="remote-dispatch-approval-title"
                                    className="text-lg font-semibold text-slate-100"
                                >
                                    Review Remote Dispatch Plan
                                </h2>
                                <p className="mt-0.5 text-xs text-slate-400">
                                    Confirm compute targets, admissibility, and approval digests before queuing.
                                </p>
                            </div>
                            <button
                                type="button"
                                disabled={dispatchMutation.isPending}
                                onClick={() => setPendingApproval(null)}
                                className="rounded-lg border border-slate-600 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
                            >
                                Close
                            </button>
                        </header>

                        <div className="space-y-3 overflow-y-auto p-5">
                            {pendingApproval.notice && (
                                <p
                                    role="status"
                                    className="rounded-lg border border-amber-500/50 bg-amber-950/50 px-3 py-2 text-xs text-amber-200"
                                >
                                    {pendingApproval.notice}
                                </p>
                            )}

                            {pendingApproval.preview.cards.map((item) => (
                                <article
                                    key={item.card_id}
                                    className="space-y-2 rounded-xl border border-slate-700 bg-slate-950/70 p-3.5 text-xs"
                                >
                                    <div className="flex flex-wrap items-center justify-between gap-2">
                                        <div className="flex flex-wrap items-center gap-2">
                                            <span className="font-semibold text-slate-100">{item.name}</span>
                                            <span className="rounded border border-slate-700 bg-slate-800 px-1.5 py-0.5 text-[11px] text-slate-300">
                                                {item.model_id} / {item.mode}
                                            </span>
                                        </div>
                                        <span
                                            className={
                                                item.admissible
                                                    ? 'rounded-full border border-emerald-500/50 bg-emerald-950/60 px-2 py-0.5 text-[11px] font-semibold text-emerald-200'
                                                    : 'rounded-full border border-red-500/50 bg-red-950/60 px-2 py-0.5 text-[11px] font-semibold text-red-200'
                                            }
                                        >
                                            {item.admissible ? 'Admissible' : 'Blocked'}
                                        </span>
                                    </div>

                                    <div className="text-slate-300">
                                        <span className="text-slate-400">Target: </span>
                                        <span className="font-medium text-cyan-200">
                                            {formatPreviewTarget(item)}
                                        </span>
                                    </div>

                                    {item.approval_digest && (
                                        <div className="text-slate-300">
                                            <span className="text-slate-400">Approval digest: </span>
                                            <code className="break-all rounded bg-slate-900 px-1.5 py-0.5 font-mono text-[11px] text-slate-200">
                                                {item.approval_digest}
                                            </code>
                                        </div>
                                    )}

                                    {item.blockers.length > 0 && (
                                        <div className="space-y-1">
                                            {item.blockers.map((blocker, idx) => (
                                                <p
                                                    key={`${item.card_id}-blocker-${idx}`}
                                                    role="alert"
                                                    className="rounded-md border border-red-500/40 bg-red-950/50 px-2.5 py-1.5 text-red-200"
                                                >
                                                    {blocker.reason}
                                                </p>
                                            ))}
                                        </div>
                                    )}

                                    {!item.admissible && item.blockers.length === 0 && (
                                        <p
                                            role="alert"
                                            className="rounded-md border border-red-500/40 bg-red-950/50 px-2.5 py-1.5 text-red-200"
                                        >
                                            This card is not admissible for remote execution.
                                        </p>
                                    )}
                                </article>
                            ))}
                        </div>

                        <footer className="flex items-center justify-end gap-2 border-t border-slate-700 px-5 py-4">
                            <button
                                type="button"
                                disabled={dispatchMutation.isPending}
                                onClick={() => setPendingApproval(null)}
                                className="rounded-lg border border-slate-600 px-4 py-2 text-xs font-semibold text-slate-200 hover:bg-slate-800"
                            >
                                Cancel
                            </button>
                            <button
                                type="button"
                                disabled={!canApprovePending}
                                onClick={handleConfirmRemoteApproval}
                                className="rounded-lg bg-cyan-600 px-4 py-2 text-xs font-semibold text-white hover:bg-cyan-500 disabled:cursor-not-allowed disabled:opacity-50"
                            >
                                {dispatchMutation.isPending
                                    ? 'Queuing…'
                                    : `Approve & Queue (${pendingApproval.preview.cards.length})`}
                            </button>
                        </footer>
                    </section>
                </div>
            )}
        </section>
    );
}
