import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from 'react';
import type { AlignmentStudioDraft } from '../types';
import type { SdmDesignResponse, SdmEditSpec, SdmHostOrganism, SdmStrategy } from '../../../lib/api/molbioSdm';

export interface SdmStudioDraft {
    strategy: SdmStrategy;
    hostOrganism: SdmHostOrganism;
    targetTmC: number;
    edits: SdmEditSpec[];
    mutantName: string;
    description: string;
    savePrimers: boolean;
    designResult: SdmDesignResponse | null;
}

export interface StudioTabDraft {
    alignDraft?: AlignmentStudioDraft | null;
    sdmDraft?: SdmStudioDraft | null;
    cloningSubTab?: string;
    primerSubTab?: 'primers' | 'pcr' | 'sdm';
    digestExcludedKeys?: string[];
    cloningBasketDraft?: unknown;
    rnaResult?: unknown;
}

interface StudioSessionContextValue {
    getDraft: (workspaceId: string) => StudioTabDraft;
    updateDraft: (workspaceId: string, patch: Partial<StudioTabDraft>) => void;
    clearDraft: (workspaceId: string) => void;
}

const EMPTY_DRAFT: StudioTabDraft = {};

const StudioSessionContext = createContext<StudioSessionContextValue | null>(null);

export function StudioSessionProvider({ children }: { children: ReactNode }) {
    const [drafts, setDrafts] = useState<Map<string, StudioTabDraft>>(() => new Map());

    const getDraft = useCallback((workspaceId: string): StudioTabDraft => {
        return drafts.get(workspaceId) ?? EMPTY_DRAFT;
    }, [drafts]);

    const updateDraft = useCallback((workspaceId: string, patch: Partial<StudioTabDraft>) => {
        setDrafts((current) => {
            const next = new Map(current);
            const existing = next.get(workspaceId) ?? {};
            next.set(workspaceId, { ...existing, ...patch });
            return next;
        });
    }, []);

    const clearDraft = useCallback((workspaceId: string) => {
        setDrafts((current) => {
            if (!current.has(workspaceId)) return current;
            const next = new Map(current);
            next.delete(workspaceId);
            return next;
        });
    }, []);

    const value = useMemo<StudioSessionContextValue>(() => ({
        getDraft,
        updateDraft,
        clearDraft,
    }), [clearDraft, getDraft, updateDraft]);

    return (
        <StudioSessionContext.Provider value={value}>
            {children}
        </StudioSessionContext.Provider>
    );
}

const NOOP_STUDIO_SESSION: StudioSessionContextValue = {
    getDraft: () => EMPTY_DRAFT,
    updateDraft: () => undefined,
    clearDraft: () => undefined,
};

export function useStudioSession(): StudioSessionContextValue {
    return useContext(StudioSessionContext) ?? NOOP_STUDIO_SESSION;
}
