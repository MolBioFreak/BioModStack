import { useEffect, useMemo, useState } from 'react';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';

import {
    fetchMolBioNgsReferenceRevision,
    fetchMolBioNgsStateRevision,
    fetchMolBioNgsSummaries,
    fetchMolBioSequenceRevisions,
    fetchNucleotideSequences,
    type MolBioSequenceRevision,
    type NucleotideSequenceListItem,
} from '../../../lib/api';
import { type WorkflowKey } from '../../../components/ngs/NanoporeWorkflowChooser';
import { type ApprovedComparisonPanel, type InputSource } from './types';

const MOLBIO_SEQUENCE_PAGE_SIZE = 100;

interface UseNanoporeReferenceStateParams {
    initialValues?: Record<string, unknown>;
    exactDomainExperimentId: string | null;
    exactStateRevisionId: string | null;
    canMutateDomain: boolean;
    availabilityReason: string;
    selectedWorkflow: WorkflowKey;
    inputSource: InputSource;
    runModkit: boolean;
    runFastqQc: boolean;
}

export function useNanoporeReferenceState({
    initialValues,
    exactDomainExperimentId,
    exactStateRevisionId,
    canMutateDomain,
    availabilityReason,
    selectedWorkflow,
    inputSource,
    runModkit,
    runFastqQc,
}: UseNanoporeReferenceStateParams) {
    const [{ molbioSequenceId, molbioRevisionId }] = useState(() => {
        const params = new URLSearchParams(window.location.search);
        return {
            molbioSequenceId: params.get('molbio_sequence_id') || String(initialValues?.molbioSequenceId ?? ''),
            molbioRevisionId: params.get('molbio_revision_id') || String(initialValues?.molbioRevisionId ?? ''),
        };
    });
    const [selectedMolbioSequenceId, setSelectedMolbioSequenceId] = useState(molbioSequenceId);
    const [selectedMolbioRevisionId, setSelectedMolbioRevisionId] = useState(molbioRevisionId);
    const [molbioSequenceSearch, setMolbioSequenceSearch] = useState('');
    const [includeAllLibrarySequences, setIncludeAllLibrarySequences] = useState(false);
    const [showOptionalReference, setShowOptionalReference] = useState(false);
    // Assembly report without an expected sequence: assemble and annotate only.
    const [noExpectedReference, setNoExpectedReference] = useState(initialValues?.assembleWithoutReference === true);
    const molbioRevisionPairError = Boolean(selectedMolbioSequenceId) !== Boolean(selectedMolbioRevisionId)
        ? 'Exact molecular sequence and revision IDs must be supplied together.'
        : null;
    const [approvedComparisonPanelId, setApprovedComparisonPanelId] = useState(String(initialValues?.approvedComparisonPanelId ?? ''));

    const workflowRequiresReference = selectedWorkflow === 'clone'
        || selectedWorkflow === 'plasmidQc'
        || selectedWorkflow === 'constructScreening'
        || selectedWorkflow === 'fastqQc'
        || selectedWorkflow === 'modified';
    const usesMolBioReceiptLane = Boolean(selectedMolbioSequenceId);

    const [managedReferenceSelection, setManagedReferenceSelection] = useState({
        domainId: exactDomainExperimentId,
        revisionId: typeof initialValues?.ngsReferenceRevisionId === 'string' ? initialValues.ngsReferenceRevisionId : '',
    });
    const selectedManagedReferenceRevisionId = managedReferenceSelection.domainId === exactDomainExperimentId
        ? managedReferenceSelection.revisionId
        : '';
    const setSelectedManagedReferenceRevisionId = (revisionId: string) =>
        setManagedReferenceSelection({ domainId: exactDomainExperimentId, revisionId });

    const assembleOnly = selectedWorkflow === 'clone' && noExpectedReference
        && !selectedMolbioSequenceId && !selectedManagedReferenceRevisionId;
    const requiresReference = (workflowRequiresReference && !assembleOnly)
        || (selectedWorkflow === 'dna' && (inputSource === 'fastq' || runModkit || runFastqQc));

    const trimmedSearch = molbioSequenceSearch.trim();
    // W4-G5: paginated + searchable MolBio sequence listing past the 100-sequence ceiling.
    const molbioSequencesQuery = useInfiniteQuery<NucleotideSequenceListItem[]>({
        queryKey: ['molbio-ngs-sequences', trimmedSearch],
        initialPageParam: 0,
        queryFn: async ({ pageParam }) => (await fetchNucleotideSequences({
            limit: MOLBIO_SEQUENCE_PAGE_SIZE,
            offset: typeof pageParam === 'number' ? pageParam : 0,
            ...(trimmedSearch ? { search: trimmedSearch } : {}),
            sort_by: 'name',
            sort_desc: false,
        })).data,
        getNextPageParam: (lastPage, allPages) => (
            lastPage.length >= MOLBIO_SEQUENCE_PAGE_SIZE
                ? allPages.reduce((sum, page) => sum + page.length, 0)
                : undefined
        ),
        staleTime: 30_000,
        retry: false,
    });
    const pagedMolbioSequences = useMemo(() => {
        const seen = new Set<string>();
        const merged: NucleotideSequenceListItem[] = [];
        for (const page of molbioSequencesQuery.data?.pages ?? []) {
            for (const seq of page) {
                if (seen.has(seq.id)) continue;
                seen.add(seq.id);
                merged.push(seq);
            }
        }
        return merged;
    }, [molbioSequencesQuery.data]);
    const molbioRevisionsQuery = useQuery<MolBioSequenceRevision[]>({
        queryKey: ['molbio-ngs-revisions', selectedMolbioSequenceId],
        queryFn: async () => (await fetchMolBioSequenceRevisions(selectedMolbioSequenceId)).data,
        enabled: Boolean(selectedMolbioSequenceId),
        retry: false,
    });
    const managedReferencesQuery = useInfiniteQuery({
        queryKey: ['molbio-ngs-summaries', exactDomainExperimentId, 'reference'],
        initialPageParam: undefined as string | undefined,
        queryFn: ({ pageParam, signal }) => fetchMolBioNgsSummaries(exactDomainExperimentId as string, 'reference', { limit: 50, cursor: pageParam }, signal),
        getNextPageParam: (page) => page.next_cursor ?? undefined,
        enabled: exactDomainExperimentId !== null && !usesMolBioReceiptLane
            && Boolean(initialValues?.ngsReferenceRevisionId) && selectedWorkflow !== 'pooledAssignment',
        retry: false,
    });
    const exactStateRevisionQuery = useQuery({
        queryKey: ['molbio-ngs-state-revision', exactDomainExperimentId, exactStateRevisionId],
        queryFn: () => fetchMolBioNgsStateRevision(
            exactDomainExperimentId as string,
            exactStateRevisionId as string,
        ),
        enabled: exactDomainExperimentId !== null && exactStateRevisionId !== null,
        retry: false,
    });
    const { data: approvedPanelResponse } = useQuery({
        queryKey: ['approved-ngs-comparison-panels'],
        queryFn: async () => {
            const response = await fetch('/api/molbio/ngs-comparison-panels');
            if (!response.ok) throw new Error('Unable to load approved comparison panels.');
            return response.json() as Promise<{ panels?: ApprovedComparisonPanel[]; absence_label?: string | null }>;
        },
        enabled: Boolean(selectedMolbioSequenceId && selectedMolbioRevisionId),
        staleTime: 30_000,
    });
    const approvedComparisonPanels = approvedPanelResponse?.panels || [];

    const pagedReferenceOptions = useMemo(() => (
        (managedReferencesQuery.data?.pages.flatMap((page) => page.items) ?? []).map((revision) => ({
            resource: { id: revision.reference_id ?? '', name: revision.name ?? revision.reference_id ?? revision.id },
            revision,
        }))
    ), [managedReferencesQuery.data]);
    const selectedStateReference = (exactStateRevisionQuery.data?.members ?? []).find((member) => (
        member.role === 'ngs_reference' && member.entity_kind === 'ngs_reference_revision'
        && member.entity_id === selectedManagedReferenceRevisionId
    ));
    const selectedDestination = selectedStateReference?.reopen_destination as { params?: Record<string, unknown> } | undefined;
    const selectedReferenceResourceId = selectedDestination?.params?.global_domain_experiment_id === exactDomainExperimentId
        && selectedDestination.params.revision_id === selectedManagedReferenceRevisionId
        && typeof selectedDestination.params.reference_id === 'string'
        ? selectedDestination.params.reference_id : null;
    const selectedReferenceDetailQuery = useQuery({
        queryKey: ['molbio-ngs-selected-reference', exactDomainExperimentId, selectedReferenceResourceId, selectedManagedReferenceRevisionId],
        queryFn: async () => {
            const revision = await fetchMolBioNgsReferenceRevision(selectedReferenceResourceId as string, selectedManagedReferenceRevisionId);
            if (revision.id !== selectedManagedReferenceRevisionId || revision.reference_id !== selectedReferenceResourceId
                || revision.global_domain_experiment_id !== exactDomainExperimentId) {
                throw new Error('Selected reference does not match the exact state-owned identity.');
            }
            return revision;
        },
        enabled: !usesMolBioReceiptLane && Boolean(selectedReferenceResourceId)
            && !pagedReferenceOptions.some(({ revision }) => revision.id === selectedManagedReferenceRevisionId),
        retry: false,
    });
    const managedReferenceOptions = useMemo(() => {
        const revision = selectedReferenceDetailQuery.data;
        if (!revision || pagedReferenceOptions.some((option) => option.revision.id === revision.id)) return pagedReferenceOptions;
        return [...pagedReferenceOptions, { resource: { id: revision.reference_id, name: revision.reference_id }, revision }];
    }, [pagedReferenceOptions, selectedReferenceDetailQuery.data]);
    const exactStateReferenceRevisionIds = useMemo(() => new Set(
        (exactStateRevisionQuery.data?.members ?? [])
            .filter((member) => member.role === 'ngs_reference' && member.entity_kind === 'ngs_reference_revision')
            .map((member) => member.entity_id),
    ), [exactStateRevisionQuery.data?.members]);
    const selectedManagedReference = useMemo(() => (
        managedReferenceOptions.find(({ revision }) => revision.id === selectedManagedReferenceRevisionId) ?? null
    ), [managedReferenceOptions, selectedManagedReferenceRevisionId]);
    const selectedReferenceIsExactStateMember = Boolean(
        selectedManagedReference
        && exactStateReferenceRevisionIds.has(selectedManagedReference.revision.id),
    );

    useEffect(() => {
        if (!requiresReference || usesMolBioReceiptLane || selectedManagedReferenceRevisionId || !exactStateRevisionQuery.isSuccess) return;
        const firstStateBoundReference = exactStateReferenceRevisionIds.values().next().value;
        if (firstStateBoundReference) {
            setManagedReferenceSelection({ domainId: exactDomainExperimentId, revisionId: firstStateBoundReference });
        }
    }, [
        exactDomainExperimentId,
        exactStateReferenceRevisionIds,
        requiresReference,
        usesMolBioReceiptLane,
        exactStateRevisionQuery.isSuccess,
        selectedManagedReferenceRevisionId,
    ]);

    const exactStateMolecularRevisionKeys = useMemo(() => new Set(
        (exactStateRevisionQuery.data?.members ?? [])
            .filter((member) => member.entity_kind === 'molecular_revision')
            .map((member) => {
                const destination = member.reopen_destination;
                const params = destination && typeof destination === 'object' && !Array.isArray(destination)
                    ? (destination as { params?: unknown }).params
                    : null;
                if (!params || typeof params !== 'object' || Array.isArray(params)) return null;
                const sequenceId = (params as Record<string, unknown>).sequence_id;
                const revisionId = (params as Record<string, unknown>).revision_id;
                return typeof sequenceId === 'string' && typeof revisionId === 'string'
                    ? `${sequenceId}:${revisionId}`
                    : null;
            })
            .filter((value): value is string => Boolean(value)),
    ), [exactStateRevisionQuery.data?.members]);
    const missingSequenceIds = [...new Set([...exactStateMolecularRevisionKeys].map((key) => key.split(':')[0]))]
        .filter((id) => !pagedMolbioSequences.some((sequence) => sequence.id === id)).sort();
    const projectSequenceSummaries = useQuery({
        queryKey: ['molbio-ngs-sequences', 'exact-project-members', exactDomainExperimentId, exactStateRevisionId, missingSequenceIds.join(',')],
        queryFn: async () => {
            const result: NucleotideSequenceListItem[] = [];
            for (let index = 0; index < missingSequenceIds.length; index += 128) {
                result.push(...(await fetchNucleotideSequences({ sequence_ids: missingSequenceIds.slice(index, index + 128).join(','), limit: 500 })).data);
            }
            return result;
        },
        enabled: Boolean(exactDomainExperimentId && missingSequenceIds.length),
        retry: false,
    });
    const allMolbioSequences = useMemo(() => {
        const seen = new Set<string>();
        const combined: NucleotideSequenceListItem[] = [];
        for (const seq of [...pagedMolbioSequences, ...(projectSequenceSummaries.data ?? [])]) {
            if (seen.has(seq.id)) continue;
            seen.add(seq.id);
            combined.push(seq);
        }
        return combined;
    }, [pagedMolbioSequences, projectSequenceSummaries.data]);
    const allMolbioRevisions = molbioRevisionsQuery.data || [];
    const restrictToExactState = Boolean(exactDomainExperimentId && !includeAllLibrarySequences && !trimmedSearch);
    const molbioSequences = restrictToExactState
        ? allMolbioSequences.filter((sequence) => [...exactStateMolecularRevisionKeys].some((key) => key.startsWith(`${sequence.id}:`)))
        : allMolbioSequences;
    const molbioRevisions = restrictToExactState
        ? allMolbioRevisions.filter((revision) => exactStateMolecularRevisionKeys.has(`${selectedMolbioSequenceId}:${revision.id}`))
        : allMolbioRevisions;
    const selectedMolbioSequence = molbioSequences.find((sequence) => sequence.id === selectedMolbioSequenceId)
        || allMolbioSequences.find((sequence) => sequence.id === selectedMolbioSequenceId)
        || null;
    const selectedMolbioRevision = molbioRevisions.find((revision) => revision.id === selectedMolbioRevisionId)
        || allMolbioRevisions.find((revision) => revision.id === selectedMolbioRevisionId)
        || null;
    const expectedReferenceLength = usesMolBioReceiptLane
        ? selectedMolbioRevision?.content_length
        : selectedReferenceDetailQuery.data?.payload.contigs?.[0]?.length;
    const managedReferenceBlocker = useMemo(() => {
        // W4-G2: reference-free workflows (basecalling, assemble-only wf_clone_validation) must NEVER
        // be blocked by Project state-revision or mutation checks when no reference is selected.
        if (!requiresReference && !selectedMolbioSequenceId && !selectedManagedReferenceRevisionId) {
            return null;
        }
        if (!exactDomainExperimentId) {
            if (molbioRevisionPairError) return molbioRevisionPairError;
            if (usesMolBioReceiptLane) return selectedMolbioSequence && selectedMolbioRevision ? null : 'Select a version of the saved sequence.';
            return requiresReference ? 'Choose a reference sequence: paste or upload one below, pick a saved one, or open a Project.' : null;
        }
        if (usesMolBioReceiptLane) {
            if (molbioRevisionPairError) return molbioRevisionPairError;
            if (!selectedMolbioSequence || !selectedMolbioRevision) {
                return restrictToExactState
                    ? 'Select a molecular sequence revision belonging to the exact selected local state revision.'
                    : 'Select a version of the saved sequence.';
            }
            return null;
        }
        if (!exactStateRevisionId) return 'Select an exact local state revision.';
        if (!canMutateDomain) return availabilityReason;
        if (selectedReferenceDetailQuery.isError) return 'The selected immutable reference revision could not be loaded.';
        if (exactStateRevisionQuery.isError) return 'The exact local state revision could not be loaded.';
        if (managedReferencesQuery.isError) return 'Managed references could not be loaded.';
        if (!selectedManagedReference) return 'Select an immutable managed reference revision.';
        if (!selectedReferenceIsExactStateMember) return 'The selected reference revision is not a member of the exact selected local state revision.';
        return null;
    }, [
        requiresReference, selectedMolbioSequenceId, selectedManagedReferenceRevisionId,
        canMutateDomain, availabilityReason, exactDomainExperimentId, exactStateRevisionId,
        exactStateRevisionQuery.isError, managedReferencesQuery.isError, selectedReferenceDetailQuery.isError,
        molbioRevisionPairError, restrictToExactState, selectedManagedReference, selectedMolbioSequence, selectedMolbioRevision,
        selectedReferenceIsExactStateMember, usesMolBioReceiptLane,
    ]);

    return {
        selectedMolbioSequenceId, setSelectedMolbioSequenceId,
        selectedMolbioRevisionId, setSelectedMolbioRevisionId,
        molbioSequenceSearch, setMolbioSequenceSearch,
        includeAllLibrarySequences, setIncludeAllLibrarySequences,
        showOptionalReference, setShowOptionalReference,
        noExpectedReference, setNoExpectedReference,
        molbioRevisionPairError,
        approvedComparisonPanelId, setApprovedComparisonPanelId,
        approvedPanelResponse, approvedComparisonPanels,
        usesMolBioReceiptLane, assembleOnly, requiresReference,
        selectedManagedReferenceRevisionId, setSelectedManagedReferenceRevisionId,
        molbioSequencesQuery, molbioRevisionsQuery, managedReferencesQuery,
        exactStateRevisionQuery, projectSequenceSummaries,
        pagedReferenceOptions, managedReferenceOptions, exactStateReferenceRevisionIds,
        selectedManagedReference, selectedReferenceIsExactStateMember,
        molbioSequences, molbioRevisions, selectedMolbioSequence, selectedMolbioRevision,
        expectedReferenceLength, managedReferenceBlocker,
    };
}
