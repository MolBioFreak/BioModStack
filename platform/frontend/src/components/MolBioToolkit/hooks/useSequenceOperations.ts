/**
 * useSequenceOperations - API hooks for MolBio operations
 * 
 * Wraps calls to /api/sequences and /api/molbio endpoints.
 */

import { useState, useCallback, useEffect, useRef } from 'react';
import { isAxiosError } from 'axios';
import type {
    NucleotideSequenceResponse,
    NucleotideSequenceListItem,
    StaleSequenceConflict,
} from '../types';
import {
    fetchNucleotideSequences,
    fetchNucleotideSequence,
    createNucleotideSequence,
    updateNucleotideSequence,
    deleteNucleotideSequence,
    type FetchNucleotideSequencesParams,
    type NucleotideSequenceCreate,
    type NucleotideSequenceUpdate,
} from '../../../lib/api';
import { createLatestAsyncResourceController } from '../../../lib/latestAsyncResource';

export type { StaleSequenceConflict };

export type UpdateSequenceCheckedResult =
    | { ok: true; record: NucleotideSequenceResponse }
    | { ok: false; conflict?: StaleSequenceConflict; error: string };

function parseStaleSequenceConflict(
    err: unknown,
    sequenceId: string,
    workspaceId: string,
    data: NucleotideSequenceUpdate,
): StaleSequenceConflict | null {
    if (!isAxiosError(err) || err.response?.status !== 409) return null;
    const detail = err.response?.data?.detail;
    if (!detail || typeof detail !== 'object' || detail.code !== 'stale_sequence_revision') return null;
    return {
        workspaceId,
        sequenceId,
        message: typeof detail.message === 'string' && detail.message
            ? detail.message
            : 'This construct was modified elsewhere since you loaded it.',
        expectedVersion: typeof detail.expected_version === 'number' ? detail.expected_version : (data.expected_version ?? null),
        expectedRevisionId: typeof detail.expected_revision_id === 'string' ? detail.expected_revision_id : (data.expected_revision_id ?? null),
        currentVersion: typeof detail.current_version === 'number' ? detail.current_version : 0,
        currentRevisionId: typeof detail.current_revision_id === 'string' ? detail.current_revision_id : null,
        currentName: typeof detail.current_name === 'string' ? detail.current_name : null,
        currentUpdatedAt: typeof detail.current_updated_at === 'string' ? detail.current_updated_at : null,
    };
}

// ═══════════════════════════════════════════════════════════════════════════════
// SEQUENCE CRUD
// ═══════════════════════════════════════════════════════════════════════════════

export function useSequenceOperations() {
    const [loading, setLoading] = useState(false);
    const [error, setError] = useState<string | null>(null);
    const getSequenceControllerRef = useRef(createLatestAsyncResourceController());
    const listControllerRef = useRef(createLatestAsyncResourceController());
    useEffect(() => () => listControllerRef.current.dispose(), []);

    useEffect(() => () => getSequenceControllerRef.current.dispose(), []);

    const getErrorMessage = (value: unknown): string => {
        if (isAxiosError(value)) {
            const detail = value.response?.data?.detail;
            if (typeof detail === 'string' && detail) return detail;
            if (detail && typeof detail === 'object' && typeof detail.message === 'string' && detail.message) {
                return detail.message;
            }
            return value.message;
        }
        if (value instanceof Error) {
            return value.message;
        }
        return 'Unknown error';
    };

    // List all sequences
    const listSequences = useCallback(async (
        params: FetchNucleotideSequencesParams = {}
    ): Promise<NucleotideSequenceListItem[]> => {
        const token = listControllerRef.current.begin();
        setLoading(true);
        setError(null);
        try {
            const res = await fetchNucleotideSequences(params);
            return res.data;
        } catch (e) {
            if (listControllerRef.current.isCurrent(token)) setError(getErrorMessage(e));
            return [];
        } finally {
            if (listControllerRef.current.isCurrent(token)) setLoading(false);
        }
    }, []);

    const invalidateGetSequence = useCallback(() => {
        getSequenceControllerRef.current.dispose();
        setLoading(false);
        setError(null);
    }, []);

    // Get single sequence
    const getSequence = useCallback(async (
        id: string
    ): Promise<NucleotideSequenceResponse | null> => {
        const requestToken = getSequenceControllerRef.current.begin();
        setLoading(true);
        setError(null);
        try {
            const res = await fetchNucleotideSequence(id);
            if (!getSequenceControllerRef.current.isCurrent(requestToken)) return null;
            return res.data as NucleotideSequenceResponse;
        } catch (e) {
            if (getSequenceControllerRef.current.isCurrent(requestToken)) {
                setError(getErrorMessage(e));
            }
            return null;
        } finally {
            if (getSequenceControllerRef.current.isCurrent(requestToken)) {
                setLoading(false);
            }
        }
    }, []);

    // Create new sequence
    const createSequence = useCallback(async (data: NucleotideSequenceCreate): Promise<NucleotideSequenceResponse | null> => {
        setLoading(true);
        setError(null);
        try {
            const res = await createNucleotideSequence(data);
            return res.data as NucleotideSequenceResponse;
        } catch (e) {
            setError(getErrorMessage(e));
            return null;
        } finally {
            setLoading(false);
        }
    }, []);

    // Update sequence (structured result with stale-revision 409 conflict detection)
    const updateSequenceChecked = useCallback(async (
        id: string,
        data: NucleotideSequenceUpdate,
        workspaceId = '',
    ): Promise<UpdateSequenceCheckedResult> => {
        setLoading(true);
        setError(null);
        try {
            const res = await updateNucleotideSequence(id, data);
            return { ok: true, record: res.data as NucleotideSequenceResponse };
        } catch (e) {
            const conflict = parseStaleSequenceConflict(e, id, workspaceId, data);
            const message = conflict ? conflict.message : getErrorMessage(e);
            setError(message);
            return conflict ? { ok: false, conflict, error: message } : { ok: false, error: message };
        } finally {
            setLoading(false);
        }
    }, []);

    // Update sequence
    const updateSequence = useCallback(async (
        id: string,
        data: NucleotideSequenceUpdate
    ): Promise<NucleotideSequenceResponse | null> => {
        const result = await updateSequenceChecked(id, data);
        return result.ok ? result.record : null;
    }, [updateSequenceChecked]);

    // Delete sequence
    const deleteSequence = useCallback(async (id: string): Promise<boolean> => {
        setLoading(true);
        setError(null);
        try {
            await deleteNucleotideSequence(id);
            return true;
        } catch (e) {
            setError(getErrorMessage(e));
            return false;
        } finally {
            setLoading(false);
        }
    }, []);

    return {
        loading,
        error,
        listSequences,
        getSequence,
        invalidateGetSequence,
        createSequence,
        updateSequence,
        updateSequenceChecked,
        deleteSequence
    };
}
