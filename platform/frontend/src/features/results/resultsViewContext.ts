import { createContext, useContext } from 'react';
import type { ResultsViewModel } from './hooks/useResultsViewModel';

export const ResultsViewContext = createContext<ResultsViewModel | null>(null);

export function useResultsView(): ResultsViewModel {
    const value = useContext(ResultsViewContext);
    if (!value) {
        throw new Error('useResultsView must be used within ResultsViewContext.Provider');
    }
    return value;
}
