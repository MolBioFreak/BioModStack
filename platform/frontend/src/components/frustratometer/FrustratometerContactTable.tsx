import { useEffect, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
    fetchFrustratometerContacts,
    formatFrustrationStateLabel,
    formatResidueIdentityLabel,
    formatThresholdNote,
    type FrustratometerResultAddress,
    type FrustratometerContactMode,
    type FrustratometerContactRow,
    type FrustratometerResidueRow,
} from '../../lib/frustratometerApi';

const PAGE_SIZE = 100;

export function contactRowKey(contact: Pick<FrustratometerContactRow, 'mode' | 'chain1' | 'res1' | 'chain2' | 'res2'>): string {
    return `${contact.mode}:${contact.chain1}:${contact.res1}-${contact.chain2}:${contact.res2}`;
}

function stateBadgeClass(state: string): string {
    switch (state) {
        case 'highly': return 'border-rose-500/40 bg-rose-500/15 text-rose-200';
        case 'minimally': return 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200';
        case 'neutral': return 'border-amber-500/40 bg-amber-500/15 text-amber-200';
        default: return 'border-slate-700 bg-slate-800/80 text-slate-400';
    }
}

export interface FrustratometerContactTableProps {
    jobId: FrustratometerResultAddress;
    availableContactModes: readonly FrustratometerContactMode[];
    chains: readonly string[];
    activeResidue?: FrustratometerResidueRow | null;
    selectedContact: FrustratometerContactRow | null;
    onSelectContact: (contact: FrustratometerContactRow) => void;
}

export function FrustratometerContactTable({
    jobId,
    availableContactModes,
    chains,
    activeResidue,
    selectedContact,
    onSelectContact,
}: FrustratometerContactTableProps) {
    const [mode, setMode] = useState<FrustratometerContactMode>(() => availableContactModes[0] ?? 'mutational');
    const [chainFilter, setChainFilter] = useState('');
    const [stateFilter, setStateFilter] = useState('');
    const [welltypeFilter, setWelltypeFilter] = useState('');
    const [filterBySelectedResidue, setFilterBySelectedResidue] = useState(false);
    const [offset, setOffset] = useState(0);

    useEffect(() => {
        if (availableContactModes.length > 0 && !availableContactModes.includes(mode)) {
            setMode(availableContactModes[0]);
            setOffset(0);
        }
    }, [availableContactModes, mode]);

    const resIdxFilter = filterBySelectedResidue && activeResidue ? activeResidue.res_idx : undefined;
    const effectiveChain = filterBySelectedResidue && activeResidue
        ? activeResidue.auth_chain
        : (chainFilter || undefined);

    const contactsQuery = useQuery({
        queryKey: ['frustratometer-contacts', jobId, mode, effectiveChain ?? '', resIdxFilter ?? '', stateFilter, welltypeFilter, offset],
        queryFn: ({ signal }) => fetchFrustratometerContacts(
            jobId,
            {
                mode,
                chain: effectiveChain,
                res_idx: resIdxFilter,
                state: stateFilter || undefined,
                welltype: welltypeFilter || undefined,
                offset,
                limit: PAGE_SIZE,
            },
            signal,
        ),
        enabled: availableContactModes.includes(mode),
    });

    if (availableContactModes.length === 0) {
        return (
            <div className="rounded-xl border border-slate-800 bg-slate-900/50 p-4 text-xs text-slate-400">
                No pairwise contact modes (mutational, configurational, or smooth) were computed for this job.
            </div>
        );
    }

    const data = contactsQuery.data;
    const total = data?.total ?? 0;
    const contacts = data?.contacts ?? [];
    const selectedKey = selectedContact ? contactRowKey(selectedContact) : null;

    return (
        <section className="rounded-xl border border-slate-800 bg-slate-900/60 p-4 space-y-3" data-frustratometer-contact-table>
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h3 className="text-sm font-semibold text-slate-100">Pairwise contact frustration</h3>
                    <p className="text-xs text-slate-400">{formatThresholdNote(mode)}</p>
                </div>
                <div className="flex flex-wrap items-center gap-1.5">
                    {availableContactModes.map((m) => (
                        <button
                            key={m}
                            type="button"
                            aria-pressed={mode === m}
                            onClick={() => {
                                setMode(m);
                                setOffset(0);
                            }}
                            className={`rounded-md border px-2.5 py-1 text-xs font-medium capitalize ${
                                mode === m
                                    ? 'border-cyan-500/60 bg-cyan-500/15 text-cyan-100'
                                    : 'border-slate-700 bg-slate-950/60 text-slate-400 hover:text-slate-200'
                            }`}
                        >
                            {m}
                        </button>
                    ))}
                </div>
            </div>

            <div className="flex flex-wrap items-end gap-2 text-xs">
                <label className="text-slate-400">
                    Class
                    <select
                        aria-label="Filter contacts by frustration class"
                        value={stateFilter}
                        onChange={(e) => { setStateFilter(e.target.value); setOffset(0); }}
                        className="mt-1 block rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200"
                    >
                        <option value="">All classes</option>
                        <option value="highly">Highly frustrated</option>
                        <option value="neutral">Neutral</option>
                        <option value="minimally">Minimally frustrated</option>
                        <option value="unavailable">Unavailable / rebuilt</option>
                    </select>
                </label>

                <label className="text-slate-400">
                    Welltype
                    <select
                        aria-label="Filter contacts by welltype"
                        value={welltypeFilter}
                        onChange={(e) => { setWelltypeFilter(e.target.value); setOffset(0); }}
                        className="mt-1 block rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200"
                    >
                        <option value="">All welltypes</option>
                        <option value="direct">Direct (short + long)</option>
                        <option value="water_mediated">Water-mediated</option>
                        <option value="short">short</option>
                        <option value="long">long</option>
                        <option value="water-mediated">water-mediated</option>
                    </select>
                </label>

                {chains.length > 1 && (
                    <label className="text-slate-400">
                        Chain
                        <select
                            aria-label="Filter contacts by chain"
                            value={chainFilter}
                            disabled={filterBySelectedResidue}
                            onChange={(e) => { setChainFilter(e.target.value); setOffset(0); }}
                            className="mt-1 block rounded border border-slate-700 bg-slate-950 px-2 py-1 text-slate-200 disabled:opacity-50"
                        >
                            <option value="">All chains</option>
                            {chains.map((ch) => (
                                <option key={ch} value={ch}>Chain {ch}</option>
                            ))}
                        </select>
                    </label>
                )}

                {activeResidue && (
                    <label className="flex items-center gap-1.5 rounded border border-slate-700 bg-slate-950/70 px-2.5 py-1.5 text-slate-200">
                        <input
                            type="checkbox"
                            checked={filterBySelectedResidue}
                            onChange={(e) => { setFilterBySelectedResidue(e.target.checked); setOffset(0); }}
                            className="accent-cyan-400"
                        />
                        <span>Only contacts involving {formatResidueIdentityLabel(activeResidue)}</span>
                    </label>
                )}

                {(chainFilter || stateFilter || welltypeFilter || filterBySelectedResidue) && (
                    <button
                        type="button"
                        onClick={() => {
                            setChainFilter('');
                            setStateFilter('');
                            setWelltypeFilter('');
                            setFilterBySelectedResidue(false);
                            setOffset(0);
                        }}
                        className="rounded border border-slate-700 px-2.5 py-1 text-slate-300 hover:border-cyan-500/60 hover:text-cyan-200"
                    >
                        Reset filters
                    </button>
                )}

                <div className="ml-auto text-slate-400">
                    {total.toLocaleString()} contacts
                    {data?.has_mutational_contact_scan && (
                        <span className="ml-2 rounded border border-amber-500/40 bg-amber-500/10 px-1.5 py-0.5 text-[11px] text-amber-200">
                            20x20 contact scan available
                        </span>
                    )}
                </div>
            </div>

            {contactsQuery.isLoading && (
                <div className="py-6 text-center text-xs text-slate-400">Loading contacts…</div>
            )}
            {contactsQuery.isError && (
                <div role="alert" className="rounded border border-rose-500/40 bg-rose-950/30 p-3 text-xs text-rose-200">
                    Failed to load contacts: {contactsQuery.error instanceof Error ? contactsQuery.error.message : 'Unknown error'}
                </div>
            )}

            {!contactsQuery.isLoading && !contactsQuery.isError && (
                <div className="overflow-x-auto">
                    <table className="w-full border-collapse text-left text-xs" aria-label="Pairwise frustration contacts">
                        <thead>
                            <tr className="border-b border-slate-800 text-[11px] text-slate-400">
                                <th className="px-2 py-1.5">Residue 1</th>
                                <th className="px-2 py-1.5">Residue 2</th>
                                <th className="px-2 py-1.5 text-right">Calculated frustration index</th>
                                <th className="px-2 py-1.5">Class</th>
                                <th className="px-2 py-1.5">Welltype</th>
                                <th className="px-2 py-1.5 text-right">Native energy</th>
                                <th className="px-2 py-1.5 text-right">Decoy energy</th>
                                <th className="px-2 py-1.5 text-right">SD energy</th>
                            </tr>
                        </thead>
                        <tbody>
                            {contacts.length === 0 ? (
                                <tr>
                                    <td colSpan={8} className="px-2 py-6 text-center text-slate-500">
                                        No contacts match the current filters.
                                    </td>
                                </tr>
                            ) : contacts.map((contact) => {
                                const key = contactRowKey(contact);
                                const isSelected = key === selectedKey;
                                const label1 = formatResidueIdentityLabel(contact.residue1);
                                const label2 = formatResidueIdentityLabel(contact.residue2);
                                return (
                                    <tr
                                        key={key}
                                        onClick={() => onSelectContact(contact)}
                                        className={`cursor-pointer border-b border-slate-800/70 transition-colors ${
                                            isSelected
                                                ? 'bg-cyan-950/50 text-cyan-100'
                                                : 'hover:bg-slate-800/40 text-slate-200'
                                        }`}
                                    >
                                        <td className="px-2 py-1.5 font-mono">
                                            {label1} <span className="text-slate-400">{contact.aa1}</span>
                                            {!contact.residue1.is_observed && (
                                                <span className="ml-1 text-[10px] text-amber-300">({contact.residue1.status})</span>
                                            )}
                                        </td>
                                        <td className="px-2 py-1.5 font-mono">
                                            {label2} <span className="text-slate-400">{contact.aa2}</span>
                                            {!contact.residue2.is_observed && (
                                                <span className="ml-1 text-[10px] text-amber-300">({contact.residue2.status})</span>
                                            )}
                                        </td>
                                        <td className="px-2 py-1.5 text-right font-mono font-semibold">
                                            {contact.frst_index != null ? contact.frst_index.toFixed(3) : 'Unavailable'}
                                        </td>
                                        <td className="px-2 py-1.5">
                                            <span className={`inline-block rounded border px-1.5 py-0.5 text-[11px] ${stateBadgeClass(contact.frst_state)}`}>
                                                {formatFrustrationStateLabel(contact.frst_state)}
                                            </span>
                                        </td>
                                        <td className="px-2 py-1.5 font-mono text-slate-300">{contact.welltype}</td>
                                        <td className="px-2 py-1.5 text-right font-mono text-slate-400">
                                            {contact.native_energy != null ? contact.native_energy.toFixed(3) : '—'}
                                        </td>
                                        <td className="px-2 py-1.5 text-right font-mono text-slate-400">
                                            {contact.decoy_energy != null ? contact.decoy_energy.toFixed(3) : '—'}
                                        </td>
                                        <td className="px-2 py-1.5 text-right font-mono text-slate-400">
                                            {contact.sd_energy != null ? contact.sd_energy.toFixed(3) : '—'}
                                        </td>
                                    </tr>
                                );
                            })}
                        </tbody>
                    </table>
                </div>
            )}

            {total > PAGE_SIZE && (
                <div className="flex items-center justify-between pt-2 text-xs text-slate-400">
                    <span>
                        Showing {offset + 1}–{Math.min(offset + contacts.length, total)} of {total.toLocaleString()}
                    </span>
                    <div className="flex items-center gap-2">
                        <button
                            type="button"
                            disabled={offset === 0}
                            onClick={() => setOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                            className="rounded border border-slate-700 px-2.5 py-1 text-slate-200 disabled:opacity-40"
                        >
                            Previous
                        </button>
                        <button
                            type="button"
                            disabled={offset + PAGE_SIZE >= total}
                            onClick={() => setOffset((prev) => prev + PAGE_SIZE)}
                            className="rounded border border-slate-700 px-2.5 py-1 text-slate-200 disabled:opacity-40"
                        >
                            Next
                        </button>
                    </div>
                </div>
            )}
        </section>
    );
}

export default FrustratometerContactTable;
